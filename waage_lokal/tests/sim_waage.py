"""Nachgebaute Body+ für Tests: ein zweites Bluetooth-Gerät auf einer simulierten Funkstrecke.

Sie verhält sich so, wie es die Protokollnotizen von openwithings beschreiben:
 - Schreibzugriffe erst nach Kopplung/Verschlüsselung
 - Einrichtungsmodus (Knopf) antwortet ohne Challenge und nimmt Einstellungen an
 - sonst Challenge mit SHA1(challenge + mac + kl), Gegenprobe inklusive
 - gespeicherte Messungen, WLAN-Schalter, SYNC_OK-Pflicht
"""
from __future__ import annotations

import asyncio
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from bumble.controller import Controller
from bumble.core import UUID, AdvertisingData
from bumble.device import Device
from bumble.gatt import Characteristic, CharacteristicValue, Service
from bumble.hci import Address, OwnAddressType
from bumble.host import Host
from bumble.keys import MemoryKeyStore
from bumble.pairing import PairingConfig, PairingDelegate
from bumble.transport.common import AsyncPipeSink

import wpp

# Die simulierte Funkstrecke von Bumble kann nur „zufällige“ Adressen zustellen; die echte Waage hat eine feste.
MAC = "F4:24:E4:AA:BB:33"
MAC_TEXT = "f4:24:e4:aa:bb:33"


def messung(uid, benutzer, zeit, werte, algo):
    """werte: Liste (typ, rohwert, exponent)"""
    ids = benutzer + [0] * (3 - len(benutzer))
    meta = struct.pack(">IB", uid, len(benutzer)) + bytes([3]) + b"".join(struct.pack(">I", i) for i in ids) \
        + struct.pack(">BI", 0, zeit)
    out = [wpp.tlv(wpp.T_STORED_META, meta), wpp.tlv(wpp.T_STORED_META_EXTEND, bytes([algo]))]
    for typ, roh, exp in werte:
        out.append(wpp.tlv(wpp.T_STORED_DATA, struct.pack(">iHh", roh, typ, exp)))
    return out


class SimWaage:
    def __init__(self, link):
        self.controller = Controller("Waage", link=link, public_address=MAC)
        self.device = Device(name="Body+ 33", address=Address(MAC),
                             host=Host(self.controller, AsyncPipeSink(self.controller)))
        self.device.keystore = MemoryKeyStore()
        self.device.pairing_config_factory = lambda c: PairingConfig(
            sc=False, mitm=False, bonding=True, delegate=PairingDelegate(io_capability=PairingDelegate.NO_OUTPUT_NO_INPUT))
        # Zustand der „Firmware“
        self.beschaeftigt_bis = 0.0
        self.abgewiesen = 0
        self.einrichtungsmodus = False
        self.kl: str | None = None
        self.adv_key: str | None = None
        self.konto: int | None = None
        self.wlan = 1
        self.gespeichert: list[list[bytes]] = []
        self.uhr: int | None = None
        self.benutzerliste = ""
        self.angemeldet = False
        self.protokoll: list[str] = []       # empfangene Befehle der letzten Sitzung
        self.sitzungen: list[list[str]] = []
        self.connection = None
        self.puffer = wpp.Reassembler()
        self.eigene_challenge = b""
        self.merkmal = Characteristic(
            UUID(wpp.TXRX_UUID),
            Characteristic.Properties.WRITE | Characteristic.Properties.WRITE_WITHOUT_RESPONSE | Characteristic.Properties.NOTIFY,
            Characteristic.WRITEABLE | Characteristic.WRITE_REQUIRES_ENCRYPTION,
            CharacteristicValue(write=self._on_write))
        self.device.add_service(Service(UUID(wpp.SERVICE_UUID), [self.merkmal]))
        self.device.on("connection", self._on_connection)
        self.device.advertising_data = bytes(AdvertisingData([
            (AdvertisingData.FLAGS, bytes([0x02])),  # ohne „BR/EDR nicht unterstützt“ – wie das Original
            (AdvertisingData.COMPLETE_LIST_OF_128_BIT_SERVICE_CLASS_UUIDS, bytes(UUID(wpp.SERVICE_UUID))),
        ]))
        self.device.scan_response_data = bytes(AdvertisingData([(AdvertisingData.COMPLETE_LOCAL_NAME, b"Body+ 33")]))

    async def start(self):
        await self.device.power_on()

    async def melden(self, einrichtungsmodus: bool):
        """Knopf gedrückt (True) oder gerade gewogen (False): Die Waage wirbt eine Weile."""
        self.einrichtungsmodus = einrichtungsmodus
        self.angemeldet = False
        self.protokoll = []
        await self.device.start_advertising(auto_restart=False, own_address_type=OwnAddressType.RANDOM,
                                            advertising_interval_min=20, advertising_interval_max=20)

    async def schweigen(self):
        try:
            await self.device.stop_advertising()
        except Exception:  # noqa: BLE001
            pass

    async def batteriewechsel(self):
        """Die Waage vergisst Kopplung, Schlüssel und Benutzer."""
        self.device.keystore = MemoryKeyStore()
        self.kl = self.adv_key = None
        self.benutzerliste = ""

    def _on_connection(self, connection):
        import time as _t
        if _t.monotonic() < self.beschaeftigt_bis:  # misst noch: Verbindung abweisen wie das Original
            self.abgewiesen += 1
            async def abweisen():
                await connection.disconnect(0x0D)
                await asyncio.sleep(0.1)
                await self.device.start_advertising(auto_restart=False, own_address_type=OwnAddressType.RANDOM,
                                                    advertising_interval_min=20, advertising_interval_max=20)
            asyncio.get_running_loop().create_task(abweisen())
            return
        self.connection = connection
        self.puffer = wpp.Reassembler()
        self.protokoll = []
        connection.on("disconnection", self._on_getrennt)

    def _on_getrennt(self, *_):
        self.connection = None
        self.sitzungen.append(self.protokoll)

    def _on_write(self, connection, value):
        for fr in self.puffer.feed(bytes(value)):
            asyncio.get_running_loop().create_task(self._antworten(connection, fr))

    async def _senden(self, connection, raw: bytes):
        stueck = connection.att_mtu - 3
        for i in range(0, len(raw), stueck):
            await self.device.notify_subscriber(connection, self.merkmal, raw[i:i + stueck])

    def _probe_reply(self) -> bytes:
        return wpp.tlv(wpp.T_PROBE_REPLY, struct.pack(">HH", 1, 5) + wpp.wstr("Body+ 33") + wpp.wstr(MAC_TEXT)
                       + wpp.wstr("0123456789abcdef") + struct.pack(">I", 3) + wpp.wstr("000EC025")
                       + struct.pack(">III", 100, 1651, 0))

    async def _antworten(self, connection, fr: bytes):
        cmd, _ = wpp.frame_cmd(fr)
        tl = dict(wpp.parse_tlvs(fr[5:]))
        self.protokoll.append(str(cmd))
        fehler = lambda code: wpp.frame(wpp.CMD_ERROR, wpp.tlv(wpp.T_CMDERROR, struct.pack(">Hi", cmd, code)))  # noqa: E731

        if cmd == wpp.CMD_PROBE:
            if self.einrichtungsmodus or not self.kl:
                self.angemeldet = True
                return await self._senden(connection, wpp.frame(wpp.CMD_PROBE, self._probe_reply(),
                                                                wpp.tlv(wpp.T_FACTORY_STATE, b"\x00")))
            self.eigene_challenge = os.urandom(16)
            return await self._senden(connection, wpp.frame(
                wpp.CMD_PROBE_CHALLENGE, wpp.tlv(wpp.T_PROBE_CHALLENGE, wpp.wstr(MAC_TEXT) + wpp.wbytes(self.eigene_challenge))))
        if cmd == wpp.CMD_PROBE_CHALLENGE:
            antwort = wpp.Reader(tl[wpp.T_PROBE_CHALLENGE_RESPONSE]).by()
            _, ihre = wpp.decode_challenge(tl[wpp.T_PROBE_CHALLENGE])
            if antwort != wpp.challenge_answer(self.eigene_challenge, MAC_TEXT, self.kl):
                return  # falscher Schlüssel: die echte Waage schweigt einfach
            self.angemeldet = True
            return await self._senden(connection, wpp.frame(
                wpp.CMD_PROBE,
                wpp.tlv(wpp.T_PROBE_CHALLENGE_RESPONSE, wpp.wbytes(wpp.challenge_answer(ihre, MAC_TEXT, self.kl))),
                self._probe_reply()))
        if not self.angemeldet:
            return await self._senden(connection, fehler(-1))

        if cmd == wpp.CMD_FEATURE_MASK_GET:
            return await self._senden(connection, wpp.frame(cmd, wpp.tlv(wpp.T_FEATURE_MASK, struct.pack(">I", 3))))
        if cmd == wpp.CMD_SCALE_SESSION:
            for t, v in wpp.parse_tlvs(fr[5:]):
                if t == wpp.T_SCALE_SESSION:
                    self.benutzerliste += wpp.Reader(v).s()
                elif t == wpp.T_NULL:
                    return await self._senden(connection, wpp.frame(cmd))
            return
        if cmd == wpp.CMD_TIME_SET:
            self.uhr = struct.unpack(">I", tl[wpp.T_TIME_SET][:4])[0]
            return await self._senden(connection, wpp.frame(cmd, wpp.tlv(1282, struct.pack(">i", 0))))
        if cmd == wpp.CMD_ASSOCIATION_KEYS_SET:
            if not self.einrichtungsmodus and self.kl:
                return await self._senden(connection, fehler(-3))
            r = wpp.Reader(tl[wpp.T_ACCOUNT_KEY])
            self.konto, self.kl = r.u32(), r.s()
            self.adv_key = wpp.Reader(tl[wpp.T_ADV_KEY]).s()
            return await self._senden(connection, wpp.frame(cmd))
        if cmd == wpp.CMD_CONNECT_REASON:
            return await self._senden(connection, wpp.frame(
                cmd, wpp.tlv(wpp.T_CONNECT_REASON, struct.pack(">H", 1 if self.einrichtungsmodus else 2))))
        if cmd == wpp.CMD_STORED_MEASURE:
            aktion = tl[wpp.T_STORED_ACTION][0]
            if aktion == wpp.STORED_GETSTATE:
                return await self._senden(connection, wpp.frame(cmd, wpp.tlv(
                    wpp.T_STORED_STATUS, struct.pack(">hib", len(self.gespeichert), 0, self.wlan))))
            if aktion == wpp.STORED_GETALL:
                # je Messung ein Rahmen, am Ende einer mit Null-TLV; zusammen länger als eine Benachrichtigung
                for g in self.gespeichert:
                    await self._senden(connection, wpp.frame(cmd, *g))
                return await self._senden(connection, wpp.frame(cmd, wpp.tlv(wpp.T_NULL)))
            if aktion == wpp.STORED_DELALL:
                self.gespeichert = []
                return await self._senden(connection, wpp.frame(cmd, wpp.tlv(wpp.T_STORED_ACTION, struct.pack(">Bb", 2, 0))))
        if cmd == wpp.CMD_WIFI_GET_SETTINGS:
            return await self._senden(connection, wpp.frame(cmd, wpp.tlv(260, wpp.wstr("MeinWLAN"))))
        if cmd == wpp.CMD_WIFI_SETTINGS:
            self.wlan = tl[wpp.T_WIFI_ENABLE][0]
            return await self._senden(connection, wpp.frame(cmd))
        if cmd in (wpp.CMD_SYNC_OK, wpp.CMD_SETUP_OK):
            return await self._senden(connection, wpp.frame(cmd))
        if cmd == wpp.CMD_DISCONNECT:
            await self._senden(connection, wpp.frame(cmd))
            await asyncio.sleep(0.05)
            self.einrichtungsmodus = False
            await connection.disconnect()
            return
        await self._senden(connection, fehler(-3))
