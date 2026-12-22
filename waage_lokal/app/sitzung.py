"""Eine Sitzung mit der Waage – in derselben Reihenfolge, in der die Health-Mate-App sie führt.

PROBE → (Challenge) → [Benutzerliste] → Uhr stellen → [Schlüssel setzen] → Anlass → Messungen holen
→ [Messungen löschen] → [WLAN abschalten] → SYNC_OK → SETUP_OK → DISCONNECT

Die Reihenfolge und die Zeitwerte entsprechen dem auf einer Body+ erprobten Ablauf aus „openwithings“.
Dieses Modul kennt kein Bluetooth: Es spricht nur mit einem `link`, der `send()` und `transact()` anbietet.
"""
from __future__ import annotations

import logging
import secrets
import struct
import time
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

import wpp

log = logging.getLogger("waage.sitzung")


class SetupNoetig(Exception):
    """Die Waage verlangt einen Schlüssel, wir haben (noch) keinen."""


class SchluesselFalsch(Exception):
    """Die Waage hat unsere Antwort auf ihre Challenge nicht angenommen."""


@dataclass
class Ergebnis:
    probe: dict = field(default_factory=dict)
    einrichtungsmodus: bool = False       # Knopf gedrückt, Waage zeigt „Start app“
    anlass: int | None = None
    status: dict = field(default_factory=dict)
    messungen: list[dict] = field(default_factory=list)
    geloescht: bool = False
    schluessel_gesetzt: bool = False
    wlan_abgeschaltet: bool = False
    benutzerliste_gesendet: bool = False
    gegenprobe_ok: bool | None = None     # hat die Waage ihrerseits unseren Schlüssel bewiesen?


def gmt_offset(zone: str, now: float | None = None) -> int:
    try:
        off = datetime.fromtimestamp(now or time.time(), ZoneInfo(zone)).utcoffset()
        return int(off.total_seconds()) if off else 0
    except Exception:  # noqa: BLE001 - unbekannte Zone: lieber UTC als Abbruch
        return 0


def neuer_schluessel() -> str:
    """32 Zeichen, wie die Schlüssel, die die Withings-App vergibt."""
    return secrets.token_hex(16)


async def probe_und_anmelden(link, kl: str | None, erg: Ergebnis) -> None:
    probe = wpp.frame(wpp.CMD_PROBE,
                      wpp.tlv(wpp.T_APP_PROBE, struct.pack(">BBI", 1, 1, 7050201)),  # Android, Health Mate
                      wpp.tlv(wpp.T_APP_PROBE_OS_VERSION, struct.pack(">H", 35)))
    frames = await link.transact(probe, first=8.0, idle=2.0)
    if not frames:
        raise ConnectionError("keine Antwort auf PROBE")
    cmd, _ = wpp.frame_cmd(frames[0])
    tl = dict(wpp.tlvs_of(frames))

    if cmd == wpp.CMD_PROBE and wpp.T_PROBE_REPLY in tl:
        erg.probe = wpp.decode_probe_reply(tl[wpp.T_PROBE_REPLY])
        erg.einrichtungsmodus = True
        return

    if cmd == wpp.CMD_PROBE_CHALLENGE and wpp.T_PROBE_CHALLENGE in tl:
        mac, challenge = wpp.decode_challenge(tl[wpp.T_PROBE_CHALLENGE])
        if not kl:
            raise SetupNoetig(mac)
        ours = secrets.token_bytes(16)
        reply = wpp.frame(wpp.CMD_PROBE_CHALLENGE,
                          wpp.tlv(wpp.T_PROBE_CHALLENGE_RESPONSE, wpp.wbytes(wpp.challenge_answer(challenge, mac, kl))),
                          wpp.tlv(wpp.T_PROBE_CHALLENGE, wpp.wstr(mac) + wpp.wbytes(ours)))
        frames = await link.transact(reply, first=8.0, idle=2.0)
        tl = dict(wpp.tlvs_of(frames))
        if wpp.T_PROBE_REPLY not in tl:
            raise SchluesselFalsch(mac)
        if wpp.T_PROBE_CHALLENGE_RESPONSE in tl:
            theirs = wpp.Reader(tl[wpp.T_PROBE_CHALLENGE_RESPONSE]).by()
            erg.gegenprobe_ok = theirs == wpp.challenge_answer(ours, mac, kl)
        erg.probe = wpp.decode_probe_reply(tl[wpp.T_PROBE_REPLY])
        erg.einrichtungsmodus = False
        return

    err = wpp.error_of(frames)
    raise ConnectionError(f"unerwartete Antwort auf PROBE (Befehl {cmd}, Fehler {err})")


async def fuehre_sitzung(link, *, kl: str | None, schluessel_neu: dict | None, zeitzone: str,
                         loeschen: bool, wlan_abschalten: bool, benutzerliste=None,
                         speichern=None) -> Ergebnis:
    """Führt eine vollständige Sitzung.

    kl              Schlüssel für die Challenge (None, solange noch keiner vereinbart ist)
    schluessel_neu  {"account_id", "kl", "adv_key"}: wird im Einrichtungsmodus in die Waage geschrieben
    benutzerliste   optionale Coroutine-Funktion (probe, maske) -> body oder None („Waagen-Sitzung“)
    speichern       Funktion (messungen, probe) -> None; muss die Werte sicher ablegen, BEVOR gelöscht wird
    """
    erg = Ergebnis()
    await probe_und_anmelden(link, kl, erg)
    log.info("Waage: %s, Firmware %s, MAC %s, %s", erg.probe.get("name"), erg.probe.get("softVersion"),
             erg.probe.get("mac"), "Einrichtungsmodus" if erg.einrichtungsmodus else "angemeldet")
    if erg.gegenprobe_ok is False:
        log.warning("Die Waage konnte unseren Schlüssel nicht bestätigen (Gegenprobe fehlgeschlagen)")

    # 1. Benutzerliste – in der App der erste Schritt jeder Sitzung; bei uns nur auf Wunsch
    if benutzerliste is not None:
        try:
            fr = await link.transact(wpp.frame(wpp.CMD_FEATURE_MASK_GET), first=4.0, idle=0.8)
            tl = dict(wpp.tlvs_of(fr))
            maske = struct.unpack(">I", tl[wpp.T_FEATURE_MASK][:4])[0] if len(tl.get(wpp.T_FEATURE_MASK, b"")) >= 4 else None
            body = await benutzerliste(erg.probe, maske)
            if body:
                msgs = wpp.scale_session_messages(body)
                for m in msgs[:-1]:
                    await link.send(m)
                fr = await link.transact(msgs[-1], first=8.0, idle=1.0)
                err = wpp.error_of(fr)
                if err:
                    log.warning("Benutzerliste: Waage meldet Fehler %s", err)
                else:
                    erg.benutzerliste_gesendet = True
                    log.info("Benutzerliste an die Waage übertragen (%d Nachricht(en))", len(msgs))
        except (ConnectionError, OSError):
            raise
        except Exception as e:  # noqa: BLE001 - die Messungen sind wichtiger als die Benutzerliste
            log.warning("Benutzerliste übersprungen: %r", e)

    # 2. Uhr stellen: nach einem Batteriewechsel zählt die Waage ab null
    now = int(time.time())
    off = gmt_offset(zeitzone, now)
    fr = await link.transact(wpp.frame(wpp.CMD_TIME_SET, wpp.tlv(wpp.T_TIME_SET, struct.pack(">IiIi", now, off, 0, off))),
                             first=6.0, idle=1.0)
    if wpp.error_of(fr):
        log.warning("Uhr stellen: Waage meldet Fehler %s", wpp.error_of(fr))

    # 3. Schlüssel setzen – nur im Einrichtungsmodus nimmt die Waage Einstellungen an
    if schluessel_neu and erg.einrichtungsmodus:
        fr = await link.transact(wpp.frame(
            wpp.CMD_ASSOCIATION_KEYS_SET,
            wpp.tlv(wpp.T_ACCOUNT_KEY, struct.pack(">I", int(schluessel_neu["account_id"])) + wpp.wstr(schluessel_neu["kl"])),
            wpp.tlv(wpp.T_ADV_KEY, wpp.wstr(schluessel_neu["adv_key"]))), first=6.0, idle=1.0)
        err = wpp.error_of(fr)
        if err or not fr:
            log.error("Schlüssel setzen fehlgeschlagen: %s", err or "keine Antwort")
        else:
            erg.schluessel_gesetzt = True
            log.info("Schlüssel in der Waage hinterlegt")

    # 4. Anlass der Verbindung
    fr = await link.transact(wpp.frame(wpp.CMD_CONNECT_REASON), first=6.0, idle=1.0)
    tl = dict(wpp.tlvs_of(fr))
    if len(tl.get(wpp.T_CONNECT_REASON, b"")) >= 2:
        erg.anlass = struct.unpack(">H", tl[wpp.T_CONNECT_REASON][:2])[0]
        log.info("Anlass: %s", wpp.CONNECT_REASONS.get(erg.anlass, erg.anlass))

    # 5. Gespeicherte Messungen holen
    async def stored(action: int) -> list[bytes]:
        return await link.transact(wpp.frame(wpp.CMD_STORED_MEASURE,
                                             wpp.tlv(wpp.T_STORED_ACTION, struct.pack(">Bb", action, 0))),
                                   first=8.0, idle=3.0)

    tl = dict(wpp.tlvs_of(await stored(wpp.STORED_GETSTATE)))
    if wpp.T_STORED_STATUS in tl:
        erg.status = wpp.decode_stored_status(tl[wpp.T_STORED_STATUS])
        log.info("Auf der Waage gespeichert: %s Messung(en), WLAN %s", erg.status.get("cnt"),
                 "eingerichtet" if erg.status.get("wifiConfigured") else "aus")

    if erg.status.get("cnt", 0) > 0:
        erg.messungen = wpp.measurements_of(await stored(wpp.STORED_GETALL))
        if erg.messungen:
            abgelegt = True
            if speichern is not None:
                try:
                    speichern(erg.messungen, erg.probe)
                except Exception as e:  # noqa: BLE001
                    abgelegt = False  # nichts von der Waage löschen, was nicht sicher auf der Platte liegt
                    log.error("Messungen konnten nicht abgelegt werden (%r) – sie bleiben auf der Waage", e)
            if loeschen and abgelegt:
                fr = await stored(wpp.STORED_DELALL)
                erg.geloescht = not wpp.error_of(fr)

    # 6. WLAN abschalten: erst dann meldet sich die Waage nach jeder Wiegung per Bluetooth
    if wlan_abschalten and erg.status.get("wifiConfigured", 0):
        await link.transact(wpp.frame(wpp.CMD_WIFI_GET_SETTINGS), first=6.0, idle=1.5)
        await link.transact(wpp.frame(wpp.CMD_WIFI_SETTINGS, wpp.tlv(wpp.T_WIFI_ENABLE, struct.pack(">b", 0))),
                            first=8.0, idle=1.5)
        tl = dict(wpp.tlvs_of(await stored(wpp.STORED_GETSTATE)))
        if wpp.T_STORED_STATUS in tl:
            erg.wlan_abgeschaltet = not wpp.decode_stored_status(tl[wpp.T_STORED_STATUS]).get("wifiConfigured")
        log.info("WLAN der Waage %s", "abgeschaltet" if erg.wlan_abgeschaltet else "NICHT abgeschaltet")

    # 7. Sauber beenden – ohne SYNC_OK ignoriert die Waage die nächste Verbindung
    await link.transact(wpp.frame(wpp.CMD_SYNC_OK), first=6.0, idle=1.0)
    await link.transact(wpp.frame(wpp.CMD_SETUP_OK), first=6.0, idle=1.0)
    await link.transact(wpp.frame(wpp.CMD_DISCONNECT), first=3.0, idle=0.5)
    return erg
