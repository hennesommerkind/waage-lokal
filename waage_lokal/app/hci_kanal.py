"""Exklusiver Zugriff auf einen Bluetooth-Adapter unter Linux („HCI user channel“).

Solange der Kanal offen ist, gehört der Adapter allein diesem Programm; BlueZ (und damit die
Bluetooth-Integration von Home Assistant) sieht ihn in dieser Zeit nicht. Beim Schließen gibt der
Kernel ihn von selbst zurück.

Alle Zahlenwerte stehen hier fest drin, damit es nicht davon abhängt, ob das Python des Containers
mit Bluetooth-Unterstützung gebaut wurde.
"""
from __future__ import annotations

import asyncio
import collections
import ctypes
import ctypes.util
import fcntl
import logging
import os
import socket
import struct

from bumble.transport.common import ParserSource, Transport

log = logging.getLogger("waage.hci")

AF_BLUETOOTH = 31
BTPROTO_HCI = 1
HCI_CHANNEL_USER = 1
HCIDEVDOWN = 0x400448CA
HCIGETDEVLIST = 0x800448D2
HCIGETDEVINFO = 0x800448D3


def _roh_socket() -> socket.socket:
    return socket.socket(AF_BLUETOOTH, socket.SOCK_RAW, BTPROTO_HCI)


def adapter_liste() -> list[dict]:
    """Bluetooth-Adapter des Rechners (für das Protokoll und die Fehlersuche)."""
    out: list[dict] = []
    try:
        s = _roh_socket()
    except OSError:
        return out
    try:
        buf = bytearray(struct.pack("<H", 16) + b"\0" * (2 + 16 * 8))
        fcntl.ioctl(s.fileno(), HCIGETDEVLIST, buf)
        anzahl = struct.unpack_from("<H", buf, 0)[0]
        for i in range(min(anzahl, 16)):
            dev_id = struct.unpack_from("<H", buf, 4 + i * 8)[0]
            info = bytearray(struct.pack("<H", dev_id) + b"\0" * 126)
            try:
                fcntl.ioctl(s.fileno(), HCIGETDEVINFO, info)
            except OSError:
                continue
            adresse = ":".join(f"{b:02X}" for b in reversed(info[10:16]))
            flags = struct.unpack_from("<I", info, 16)[0]
            out.append({"index": dev_id, "adresse": adresse, "aktiv": bool(flags & 1)})
    except OSError as e:
        log.debug("Adapterliste: %r", e)
    finally:
        s.close()
    return out


def adapter_abschalten(index: int) -> None:
    """Adapter „herunterfahren“ – Voraussetzung dafür, ihn exklusiv zu öffnen."""
    s = _roh_socket()
    try:
        fcntl.ioctl(s.fileno(), HCIDEVDOWN, index)
    finally:
        s.close()


class _Quelle(ParserSource):
    def __init__(self, sock: socket.socket):
        super().__init__()
        self.sock = sock
        self.verloren: asyncio.Future = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().add_reader(sock.fileno(), self._lesen)

    def _lesen(self) -> None:
        while True:
            try:
                paket = self.sock.recv(4096)
            except BlockingIOError:
                return
            except OSError as e:  # Adapter abgezogen o. Ä.
                self.close()
                if not self.verloren.done():
                    self.verloren.set_exception(e)
                return
            if not paket:
                return
            self.parser.feed_data(paket)

    def close(self) -> None:
        try:
            asyncio.get_running_loop().remove_reader(self.sock.fileno())
        except Exception:  # noqa: BLE001
            pass


class _Senke:
    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.pakete: collections.deque[bytes] = collections.deque()
        self.wartet = False

    def _senden(self) -> None:
        loop = asyncio.get_running_loop()
        while self.pakete:
            try:
                self.sock.send(self.pakete[0])
            except BlockingIOError:
                if not self.wartet:
                    loop.add_writer(self.sock.fileno(), self._senden)
                    self.wartet = True
                return
            except OSError as e:
                log.debug("HCI senden: %r", e)
                self.pakete.clear()
                break
            self.pakete.popleft()
        if self.wartet:
            loop.remove_writer(self.sock.fileno())
            self.wartet = False

    def on_packet(self, paket: bytes) -> None:
        self.pakete.append(bytes(paket))
        self._senden()

    def close(self) -> None:
        if self.wartet:
            try:
                asyncio.get_running_loop().remove_writer(self.sock.fileno())
            except Exception:  # noqa: BLE001
                pass
            self.wartet = False


class HciKanal(Transport):
    def __init__(self, sock: socket.socket):
        super().__init__(_Quelle(sock), _Senke(sock))
        self.sock = sock

    async def close(self) -> None:
        self.source.close()
        self.sink.close()
        self.sock.close()


async def oeffnen(index: int) -> HciKanal:
    """Adapter exklusiv öffnen. Wirft OSError (z. B. EBUSY, wenn er noch aktiv ist; ENODEV, wenn es ihn nicht gibt)."""
    libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
    libc.bind.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int)
    libc.bind.restype = ctypes.c_int
    adresse = struct.pack("<HHH", AF_BLUETOOTH, index, HCI_CHANNEL_USER)
    letzter: OSError | None = None
    for versuch in range(5):
        try:
            adapter_abschalten(index)
        except OSError as e:
            log.debug("Adapter abschalten: %r", e)
        sock = socket.socket(AF_BLUETOOTH, socket.SOCK_RAW | socket.SOCK_NONBLOCK, BTPROTO_HCI)
        if libc.bind(sock.fileno(), adresse, len(adresse)) == 0:
            return HciKanal(sock)
        nr = ctypes.get_errno()
        sock.close()
        letzter = OSError(nr, os.strerror(nr))
        if nr != 16:  # nur „belegt“ lohnt einen neuen Anlauf (BlueZ hat ihn gerade wieder eingeschaltet)
            break
        await asyncio.sleep(0.3 * (versuch + 1))
    raise letzter  # type: ignore[misc]
