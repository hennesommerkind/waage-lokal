"""Bluetooth-Seite: eigener kleiner Bluetooth-Stapel (Bumble) direkt auf dem Adapter.

Warum nicht BlueZ, das Home Assistant mitbringt? Die Body+ ist eigenwillig: Sie meldet sich zusätzlich als
klassisches Bluetooth-Gerät, antwortet langsam (250–500 ms) und koppelt nur, wenn der Rechner auf einen
ganz bestimmten Fehler hin die Verschlüsselung anfordert. Unter BlueZ braucht es dafür Änderungen an der
Systemdatei /etc/bluetooth/main.conf – die es in Home Assistant OS nicht gibt. Deshalb übernimmt das
Add-on den Adapter exklusiv („HCI user channel“) und stellt alles selbst passend ein.
"""
from __future__ import annotations

import asyncio
import logging
import time

from bumble import att, hci
from bumble.core import UUID
from bumble.device import ConnectionParametersPreferences, Device, Peer
from bumble.keys import JsonKeyStore
from bumble.pairing import PairingConfig, PairingDelegate

import hci_kanal
import wpp

log = logging.getLogger("waage.funk")

SICHERHEITSFEHLER = (0x05, 0x08, 0x0F)  # Authentifizierung/Autorisierung/Verschlüsselung unzureichend
MITSCHNITT = False  # während einer Verbindung True: dann darf der Funkverkehr ins ausführliche Protokoll
ZEITFAKTOR = 1.0  # Wartezeiten strecken/stauchen (Tests gegen die simulierte Waage laufen schneller)


# ------------------------------------------------------------------------------ Werbung
def werbung_lesen(daten: bytes) -> tuple[str, list[str]]:
    """Name und 128-Bit-Dienstkennungen aus den Werbedaten ziehen."""
    name, dienste, i = "", [], 0
    while i + 1 < len(daten):
        ln = daten[i]
        if ln == 0 or i + 1 + ln > len(daten):
            break
        typ, wert = daten[i + 1], daten[i + 2:i + 1 + ln]
        if typ in (0x08, 0x09):
            name = wert.decode(errors="replace")
        elif typ in (0x06, 0x07):
            for k in range(0, len(wert) - 15, 16):
                h = wert[k:k + 16][::-1].hex()
                dienste.append(f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}")
        i += 1 + ln
    return name, dienste


def ist_body_plus(name: str, dienste: list[str]) -> bool:
    return wpp.SERVICE_UUID in dienste or name.startswith("Body+")


# ------------------------------------------------------------------------------ WPP über GATT
class Getrennt(ConnectionError):
    pass


class Link:
    """WPP-Rahmen über das eine Merkmal (Characteristic) der Waage senden und empfangen."""

    def __init__(self, connection, merkmal, absichern=None):
        self.connection = connection
        self.merkmal = merkmal
        self.absichern = absichern  # wird gerufen, wenn die Waage erst beim Schreiben Sicherheit verlangt
        self.puffer = wpp.Reassembler()
        self.q: asyncio.Queue = asyncio.Queue()
        self.getrennt = False
        connection.on("disconnection", self._on_getrennt)

    def _on_getrennt(self, *_):
        self.getrennt = True
        self.q.put_nowait(None)

    def on_notify(self, daten: bytes) -> None:
        for fr in self.puffer.feed(bytes(daten)):
            log.debug("<-- %s", fr.hex())
            self.q.put_nowait(fr)

    async def send(self, raw: bytes) -> None:
        if self.getrennt:
            raise Getrennt("Verbindung zur Waage getrennt")
        log.debug("--> %s", raw.hex())
        stueck = max(20, self.connection.att_mtu - 3)
        for i in range(0, len(raw), stueck):
            try:
                await self.merkmal.write_value(raw[i:i + stueck], with_response=True)
            except att.ATT_Error as e:
                if e.error_code not in SICHERHEITSFEHLER or self.absichern is None:
                    raise
                absichern, self.absichern = self.absichern, None  # nur ein Versuch
                await absichern()
                await self.merkmal.write_value(raw[i:i + stueck], with_response=True)

    async def transact(self, raw: bytes, first: float = 8.0, idle: float = 2.0) -> list[bytes]:
        """Senden und alle Antwortrahmen einsammeln: bis zum Null-TLV, einem Fehler oder bis Ruhe ist."""
        await self.send(raw)
        frames: list[bytes] = []
        first, idle = first * ZEITFAKTOR, idle * ZEITFAKTOR
        timeout = first
        while True:
            try:
                fr = await asyncio.wait_for(self.q.get(), timeout)
            except asyncio.TimeoutError:
                break
            if fr is None:
                if frames:
                    break
                raise Getrennt("Verbindung zur Waage getrennt")
            cmd, von_waage = wpp.frame_cmd(fr)
            if von_waage:
                continue
            frames.append(fr)
            if cmd == wpp.CMD_ERROR or any(t == wpp.T_NULL for t, _ in wpp.parse_tlvs(fr[5:])):
                break
            timeout = idle
        return frames


# ------------------------------------------------------------------------------ Funkteil
class Funk:
    def __init__(self, transport: str, bond_datei: str, hci_paar=None):
        self.transport_name = transport
        self.hci_paar = hci_paar  # (Quelle, Senke) eines schon offenen Controllers – nur für Tests
        self.bond_datei = bond_datei
        self.transport = None
        self.device: Device | None = None
        self.eigene_adresse = hci.OwnAddressType.PUBLIC
        self.gesehen: asyncio.Queue = asyncio.Queue()
        self.ziel: str | None = None       # feste Adresse der Waage (ohne Typkennung), None = suchen
        self._letzte_meldung: dict[str, float] = {}
        self._zuletzt_gehoert: dict[str, float] = {}
        self.serie_beginn = 0.0   # Beginn der laufenden Werbe-Serie der Waage
        self.serie_ende = 0.0
        self.serie_anzahl = 0
        self._werbung_text: str | None = None
        self.werbung_gesamt = 0   # empfangene Werbepakete aller Geräte (zeigt, ob die Suche läuft)
        self.werbung_waage = 0    # davon von der Waage

    async def start(self) -> None:
        if self.hci_paar is not None:
            quelle, senke = self.hci_paar
        else:
            self.transport = await hci_kanal.oeffnen(int(self.transport_name))
            quelle, senke = self.transport.source, self.transport.sink
        self.device = Device.with_hci("Waage lokal", hci.Address("F0:F1:F2:F3:F4:F5"), quelle, senke)
        self.device.keystore = JsonKeyStore("waage_lokal", self.bond_datei)
        # Kopplung wie die Waage sie will: Legacy, „Just Works“, mit Bindung
        self.device.pairing_config_factory = lambda connection: PairingConfig(
            sc=False, mitm=False, bonding=True,
            delegate=PairingDelegate(io_capability=PairingDelegate.NO_OUTPUT_NO_INPUT))
        self.device.on("advertisement", self._on_werbung)
        await self.device.power_on()
        if self.device.public_address in (hci.Address.ANY, None) or str(self.device.public_address).startswith("00:00:00:00:00:00"):
            self.eigene_adresse = hci.OwnAddressType.RANDOM  # Adapter ohne feste Adresse
        log.info("Bluetooth-Adapter bereit (Adresse %s)", self.device.public_address)

    async def lebenszeichen(self) -> None:
        """Harmlose Anfrage an den Adapter. Wirft, wenn er weg ist (z. B. vom System zurückgesetzt)."""
        try:
            await asyncio.wait_for(self.device.host.send_command(hci.HCI_Read_BD_ADDR_Command()), 6)
        except Exception as e:  # noqa: BLE001
            raise OSError(19, f"Adapter antwortet nicht mehr ({e!r})") from e

    async def stop(self) -> None:
        try:
            if self.device is not None:
                await asyncio.wait_for(self.device.power_off(), 3)
        except Exception:  # noqa: BLE001
            pass
        try:
            if self.transport is not None:
                await self.transport.close()
        except Exception:  # noqa: BLE001
            pass

    # -------------------------------------------------------------- Suchen
    def _on_werbung(self, adv) -> None:
        self.werbung_gesamt += 1
        adresse = adv.address.to_string(False).upper()
        if self.ziel:
            if adresse != self.ziel:
                return
        else:
            name, dienste = werbung_lesen(adv.data_bytes)
            if not ist_body_plus(name, dienste):
                return
        now = time.monotonic()
        self.werbung_waage += 1
        if now - self._zuletzt_gehoert.get(adresse, -1e9) > 10.0:
            self.serie_beginn = now  # die Waage hat sich gerade neu gemeldet
            self.serie_anzahl = 0
            self._werbung_text = None
            log.debug("Waage beginnt zu werben (Empfang %s dBm)", adv.rssi)
        self._zuletzt_gehoert[adresse] = now
        self.serie_ende = now
        self.serie_anzahl += 1
        text = bytes(adv.data_bytes).hex()
        if text != self._werbung_text:  # Inhalt der Werbung nur zeigen, wenn er sich ändert
            self._werbung_text = text
            log.debug("Werbung %.1f s nach Beginn: %s", now - self.serie_beginn, text)
        # Höchstens eine Meldung je Sekunde – aber fortlaufend: Die Waage wirbt teils minutenlang ohne Pause,
        # und nach der Ruhezeit muss die nächste Meldung trotzdem ankommen.
        if now - self._letzte_meldung.get(adresse, 0) >= 1.0:
            self._letzte_meldung[adresse] = now
            self.gesehen.put_nowait((adv.address, adv.rssi, now))

    def serie_pruefen(self) -> None:
        """Ist eine Werbe-Serie zu Ende, ihre Dauer festhalten (zeigt, wie lange die Waage erreichbar war)."""
        if self.serie_anzahl and time.monotonic() - self.serie_ende > 10.0:
            log.debug("Waage hat aufgehört zu werben: %d Pakete in %.1f s", self.serie_anzahl,
                      self.serie_ende - self.serie_beginn)
            self.serie_anzahl = 0

    async def suche_starten(self) -> None:
        await self.device.start_scanning(active=True, own_address_type=self.eigene_adresse, filter_duplicates=False)

    async def suche_stoppen(self) -> None:
        try:
            await self.device.stop_scanning()
        except Exception as e:  # noqa: BLE001
            log.debug("Suche stoppen: %r", e)

    def warteschlange_leeren(self) -> None:
        while not self.gesehen.empty():
            self.gesehen.get_nowait()

    # -------------------------------------------------------------- Verbinden
    async def gekoppelt(self, adresse) -> bool:
        return await self.device.keystore.get(str(adresse)) is not None

    async def kopplung_vergessen(self, adresse) -> None:
        try:
            await self.device.keystore.delete(str(adresse))
        except Exception:  # noqa: BLE001
            pass

    async def verbinden(self, adresse):
        """Verbindung aufbauen, absichern und das WPP-Merkmal öffnen. Gibt (connection, link) zurück."""
        # Geduldige Verbindungswerte: 30–50 ms Takt, 5 s Geduld (die Waage braucht bis zu 0,5 s pro Antwort)
        werte = ConnectionParametersPreferences(connection_interval_min=30, connection_interval_max=50,
                                                max_latency=0, supervision_timeout=5000)
        connection = await self.device.connect(adresse, own_address_type=self.eigene_adresse, timeout=20,
                                               connection_parameters_preferences={hci.HCI_LE_1M_PHY: werte})
        def beendet(grund=None, *_):
            try:
                log.debug("Verbindung beendet (Grund 0x%02X)", int(grund))
            except (TypeError, ValueError):
                log.debug("Verbindung beendet (%r)", grund)
            tot.set()
        tot = asyncio.Event()
        connection.on("disconnection", beendet)

        async def lebend(coro, frist: float = 15.0):
            """Eine Anfrage ausführen, aber sofort aufgeben, wenn die Verbindung inzwischen weg ist."""
            arbeit = asyncio.ensure_future(coro)
            wache = asyncio.ensure_future(tot.wait())
            try:
                fertig, _ = await asyncio.wait({arbeit, wache}, timeout=frist, return_when=asyncio.FIRST_COMPLETED)
                if arbeit in fertig:
                    return arbeit.result()
                raise Getrennt("Die Waage hat die Verbindung beendet" if tot.is_set() else "Die Waage antwortet nicht")
            finally:
                for t in (arbeit, wache):
                    if not t.done():
                        t.cancel()
        try:
            # Bei bestehender Kopplung SOFORT verschlüsseln (so machen es Telefon und BlueZ). Nach einer
            # normalen Wiegung trennt die Waage sonst binnen zwei Sekunden wieder.
            if await self.gekoppelt(connection.peer_address):
                try:
                    await asyncio.wait_for(connection.encrypt(), 15)
                    log.debug("Verschlüsselung mit gespeicherter Kopplung aktiv")
                except Exception as e:  # noqa: BLE001
                    # Nur wenn die Waage den Schlüssel ausdrücklich nicht (mehr) kennt, ist die Kopplung hinfällig
                    # (typisch nach Batteriewechsel). Ein Verbindungsabriss ist KEIN Grund, sie zu verwerfen.
                    if getattr(e, "error_code", None) == hci.HCI_PIN_OR_KEY_MISSING_ERROR:
                        log.info("Die Waage kennt die gespeicherte Kopplung nicht mehr – koppele neu")
                        await self.kopplung_vergessen(connection.peer_address)
                        raise Getrennt("Kopplung verworfen, neuer Versuch bei der nächsten Meldung der Waage") from e
                    raise Getrennt(f"Verbindung beim Verschlüsseln abgerissen ({e!r})") from e

            await asyncio.sleep(2.0 * ZEITFAKTOR)  # der Waage Zeit zum „Setzen“ geben, bevor die erste Anfrage kommt
            peer = Peer(connection)
            try:
                await lebend(peer.request_mtu(185), 8)
            except Getrennt:
                raise
            except Exception as e:  # noqa: BLE001
                log.debug("MTU-Aushandlung: %r", e)
            if tot.is_set():
                raise Getrennt("Die Waage hat die Verbindung beendet")
            dienste = await lebend(peer.discover_service(UUID(wpp.SERVICE_UUID)))
            if not dienste:
                dienste = [d for d in await lebend(peer.discover_services()) if wpp.WITH_MARK in str(d.uuid).lower()]
            if not dienste:
                raise ConnectionError("Das Gerät bietet den Withings-Dienst nicht an")
            merkmale = await lebend(dienste[0].discover_characteristics())
            passend = [m for m in merkmale if str(m.uuid).lower() == wpp.TXRX_UUID] or \
                      [m for m in merkmale if (m.properties & 0x10) and (m.properties & 0x0C)]  # notify + write
            if not passend:
                raise ConnectionError("Kein passendes Merkmal im Withings-Dienst gefunden")

            async def koppeln():
                log.info("Waage verlangt Kopplung – koppele („Just Works“)")
                await asyncio.wait_for(connection.pair(), 30)
                log.info("Kopplung abgeschlossen und gespeichert")

            link = Link(connection, passend[0], None if connection.is_encrypted else koppeln)

            # Die erste Schreibanfrage lehnt die Waage mit „Authentifizierung unzureichend“ ab – genau darauf
            # hin (und nicht vorher) muss gekoppelt werden.
            try:
                await passend[0].subscribe(link.on_notify)
            except att.ATT_Error as e:
                if e.error_code not in SICHERHEITSFEHLER or link.absichern is None:
                    raise
                link.absichern = None
                await koppeln()
                await passend[0].subscribe(link.on_notify)
            return connection, link
        except BaseException:
            await self.trennen(connection)
            raise

    async def trennen(self, connection) -> None:
        try:
            await asyncio.wait_for(connection.disconnect(), 5)
        except Exception:  # noqa: BLE001 - meist hat die Waage schon selbst getrennt
            pass
