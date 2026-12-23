"""Waage lokal – holt die Messungen einer Withings/Nokia Body+ per Bluetooth ab. Ohne Withings-Cloud.

Ablauf: Adapter übernehmen → auf die Waage lauschen → bei einer Meldung verbinden → Sitzung führen
→ Messungen ablegen (JSONL/CSV) → an Home Assistant (MQTT) und optional an einen WebDAV-Speicher geben.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import sys
import time
from datetime import datetime, timezone

import ablage as ablage_mod
import ausgabe
import benutzerliste as bl
import funk as funk_mod
import hci_kanal
import sitzung

VERSION = "0.1.8"
log = logging.getLogger("waage")

# Sekunden zwischen der ersten Meldung der Waage und dem Verbinden. Gemessen an einer Body+ (Firmware 1651):
# Sie wirbt ab dem Aufsteigen rund 45 s. In den ersten ~13 s misst sie noch – wer da verbindet, bekommt keine
# Antwort und die Waage setzt ihren Funk zurück. Ab 20 s klappt die Sitzung.
ANLAUF = 20.0

STANDARD = {
    "adapter": 0, "waage_adresse": "", "schluessel": "eigen", "withings_kl": "", "withings_adv_key": "",
    "withings_konto_id": 0, "wlan_abschalten": True, "messungen_loeschen": True, "benutzerliste": "aus",
    "personen": [], "mqtt": True, "mqtt_host": "", "mqtt_port": 1883, "mqtt_benutzer": "", "mqtt_passwort": "",
    "webdav_url": "", "webdav_benutzer": "", "webdav_passwort": "", "protokoll": "normal",
    "anlauf_sekunden": ANLAUF,
}


def optionen_laden(pfad: str) -> dict:
    opt = dict(STANDARD)
    try:
        with open(pfad, encoding="utf-8") as f:
            opt.update({k: v for k, v in json.load(f).items() if v is not None})
    except FileNotFoundError:
        pass
    return opt


class Dienst:
    def __init__(self, opt: dict, daten_ordner: str, ablage_ordner: str, hci_paar=None):
        self.opt = opt
        self.zeitzone = os.environ.get("TZ") or "Europe/Berlin"
        self.zustand = ablage_mod.Zustand(os.path.join(daten_ordner, "zustand.json"))
        self.ablage = ablage_mod.Ablage(ablage_ordner, self.zeitzone, opt.get("personen") or [])
        self.daten_ordner = daten_ordner
        self.transport = str(int(opt.get("adapter") or 0))
        self.funk = funk_mod.Funk(self.transport, os.path.join(daten_ordner, "kopplung.json"), hci_paar)
        self.mqtt = ausgabe.Mqtt(opt) if opt.get("mqtt") else None
        self.webdav = (ausgabe.WebDav(opt["webdav_url"], opt.get("webdav_benutzer", ""), opt.get("webdav_passwort", ""))
                       if opt.get("webdav_url") else None)
        self.webdav_offen = bool(self.webdav) and os.path.exists(self.ablage.jsonl)
        self._hinweis: dict[str, float] = {}
        self.sitzungen = 0

    # ------------------------------------------------------------------ Hinweise
    def hinweis(self, kennung: str, text: str, abstand: float = 600) -> None:
        """Wiederkehrende Hinweise nicht bei jeder Werbe-Serie neu ins Protokoll schreiben."""
        now = time.monotonic()
        if now - self._hinweis.get(kennung, -1e9) >= abstand:
            self._hinweis[kennung] = now
            log.warning(text)

    # ------------------------------------------------------------------ Schlüssel
    def schluessel(self) -> tuple[str | None, dict | None]:
        """(Schlüssel für die Challenge, Schlüsselsatz zum Hinterlegen im Einrichtungsmodus)."""
        if self.opt.get("schluessel") == "withings":
            kl = (self.opt.get("withings_kl") or "").strip() or None
            adv = (self.opt.get("withings_adv_key") or "").strip()
            konto = int(self.opt.get("withings_konto_id") or 0)
            neu = {"account_id": konto, "kl": kl, "adv_key": adv} if (kl and adv and konto) else None
            return kl, neu
        kl = self.zustand.get("kl")
        if kl:
            return kl, {"account_id": self.zustand.get("account_id", 123456), "kl": kl, "adv_key": self.zustand.get("adv_key")}
        # noch kein eigener Schlüssel: jetzt einen würfeln, gemerkt wird er erst, wenn die Waage ihn angenommen hat
        return None, {"account_id": 123456, "kl": sitzung.neuer_schluessel(), "adv_key": sitzung.neuer_schluessel()}

    def gewichte(self) -> dict[int, float]:
        """Aktuelles Gewicht je Benutzer-ID: Daran erkennt die Waage, wer auf ihr steht."""
        letzte = self.zustand.get("letzte", {})
        out: dict[int, float] = {}
        for p in self.opt.get("personen") or []:
            g = (letzte.get(p.get("name")) or {}).get("gewicht_kg") or p.get("gewicht_kg")
            if p.get("id") and g:
                out[int(p["id"])] = float(g)
        return out

    # ------------------------------------------------------------------ nach einer Sitzung
    def _speichern(self, messungen: list[dict], probe: dict) -> None:
        neu = self.ablage.speichern(messungen, probe)
        self._neu = neu
        for r in neu:
            wer = r["person"] or "ohne Zuordnung"
            teile = [f"{r['gewicht_kg']} kg" if r["gewicht_kg"] is not None else "kein Gewicht"]
            if r["fett_prozent"] is not None:
                teile.append(f"Fett {r['fett_prozent']} %")
            log.info("Neue Messung: %s, %s, %s%s", r["zeit"][:16].replace("T", " "), wer, ", ".join(teile),
                     "" if r["benutzer_id"] else " (Waage hat niemanden erkannt)")
            if str(r["person"]).startswith("Person "):
                log.info("  Tipp: Benutzer-ID %s in den Einstellungen unter „personen“ einem Namen zuordnen",
                         r["benutzer_id"][0])
        if len(neu) < len(messungen):
            log.info("%d Messung(en) waren schon abgelegt", len(messungen) - len(neu))

    async def weitergeben(self, neu: list[dict], probe: dict) -> None:
        if self.mqtt:
            def mqtt_arbeit():
                letzte = dict(self.zustand.get("letzte", {}))
                for r in sorted(neu, key=lambda x: x["epoch"]):
                    if not r["person"] or r["person"] == "unklar" or r["person"].startswith("Person "):
                        continue  # Sensoren nur für Personen, die in den Einstellungen einen Namen haben
                    alt = dict(letzte.get(r["person"], {}))
                    if alt.get("epoch", 0) > r["epoch"]:
                        continue
                    for k, *_ in ausgabe.SENSOREN:
                        if r.get(k) is not None:
                            alt[k] = r[k]
                    alt["zeit"], alt["epoch"] = r["zeit"], r["epoch"]
                    letzte[r["person"]] = alt
                    self.mqtt.person(r["person"], alt)
                self.zustand.set(letzte=letzte)
                self.mqtt.waage({"zeit": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                 "firmware": probe.get("softVersion"), "name": probe.get("name")})
            try:
                await asyncio.wait_for(asyncio.to_thread(mqtt_arbeit), 40)
            except Exception as e:  # noqa: BLE001
                log.warning("MQTT: %r", e)
        if neu and self.webdav:
            self.webdav_offen = True
        await self.webdav_versuch()

    async def webdav_versuch(self) -> None:
        if self.webdav and self.webdav_offen:
            try:
                ok = await asyncio.wait_for(asyncio.to_thread(
                    self.webdav.hochladen, [self.ablage.jsonl, self.ablage.csv]), 90)
                self.webdav_offen = not ok
            except Exception as e:  # noqa: BLE001
                log.warning("WebDAV: %r", e)

    # ------------------------------------------------------------------ eine Sitzung
    async def sitzung_mit(self, adresse) -> None:
        kl, neu = self.schluessel()
        modus = self.opt.get("benutzerliste", "aus")
        quelle = bl.quelle(modus, os.path.join(self.daten_ordner, "benutzerliste.json"), self.gewichte())
        self._neu = []
        funk_mod.MITSCHNITT = True
        try:
            connection, link = await self.funk.verbinden(adresse)
        except BaseException:
            funk_mod.MITSCHNITT = False
            raise
        try:
            erg = await asyncio.wait_for(sitzung.fuehre_sitzung(
                link, kl=kl, schluessel_neu=neu, zeitzone=self.zeitzone,
                loeschen=bool(self.opt.get("messungen_loeschen", True)),
                wlan_abschalten=bool(self.opt.get("wlan_abschalten", True)),
                benutzerliste=quelle, speichern=self._speichern), 120)
        finally:
            await asyncio.sleep(0.5)  # die Waage trennt nach DISCONNECT von selbst
            await self.funk.trennen(connection)
            funk_mod.MITSCHNITT = False

        self.sitzungen += 1
        adr = adresse.to_string(False).upper()
        if not self.zustand.get("adresse"):  # Einrichtung durchlaufen oder Schlüssel bewiesen: das ist unsere Waage
            self.zustand.set(adresse=adr)
            self.funk.ziel = adr
            log.info("Diese Waage ist ab jetzt fest eingetragen: %s", adr)
        if erg.schluessel_gesetzt and self.opt.get("schluessel") != "withings":
            self.zustand.set(kl=neu["kl"], adv_key=neu["adv_key"], account_id=neu["account_id"], bestaetigt=False)
        if not erg.einrichtungsmodus and not self.zustand.get("bestaetigt"):
            self.zustand.set(bestaetigt=True)
            log.info("Schlüssel von der Waage bestätigt – die Einrichtung ist abgeschlossen")
        if erg.einrichtungsmodus:
            log.info("Einrichtung durchlaufen%s%s. Ab jetzt genügt es, sich auf die Waage zu stellen.",
                     ", Schlüssel hinterlegt" if erg.schluessel_gesetzt else "",
                     ", WLAN aus" if erg.wlan_abgeschaltet else "")
            if not erg.schluessel_gesetzt and neu and self.opt.get("schluessel") != "withings":
                log.error("Der eigene Schlüssel wurde NICHT angenommen. Bitte den Knopf noch einmal 3 s drücken; "
                          "bleibt es dabei, in den Einstellungen „schluessel: withings“ wählen (siehe Dokumentation).")
        await self.weitergeben(self._neu, erg.probe)

    # ------------------------------------------------------------------ Hauptschleife
    async def lauf(self, stop: asyncio.Event) -> None:
        feste = (self.opt.get("waage_adresse") or "").strip().upper() or self.zustand.get("adresse")
        self.funk.ziel = feste or None
        await self.funk.start()
        eigene = str(self.funk.device.public_address).split("/")[0].upper()
        if self.funk.hci_paar is None and not eigene.startswith("00:00:00:00:00:00") \
                and self.zustand.get("adapter_adresse") != eigene:
            self.zustand.set(adapter_adresse=eigene)
        await self.funk.suche_starten()
        if feste:
            log.info("Warte auf die Waage %s – einfach wiegen.", feste)
        else:
            log.info("Noch keine Waage eingetragen. Bitte den Knopf an der Unterseite der Waage etwa 3 Sekunden "
                     "drücken, bis „Start app“ im Display steht.")
        ruhe_bis = 0.0
        naechster_webdav = time.monotonic() + 60
        naechster_puls = time.monotonic() + 60
        while not stop.is_set():
            self.funk.serie_pruefen()
            if time.monotonic() >= naechster_puls:
                log.debug("Lausche: %d Werbepakete in der letzten Minute, davon %d von der Waage",
                          self.funk.werbung_gesamt, self.funk.werbung_waage)
                self.funk.werbung_gesamt = self.funk.werbung_waage = 0
                naechster_puls = time.monotonic() + 60
                await self.funk.lebenszeichen()  # wirft -> Neuanlauf mit frisch geöffnetem Adapter
            try:
                adresse, rssi, gesehen = await asyncio.wait_for(self.funk.gesehen.get(), 30)
            except asyncio.TimeoutError:
                if time.monotonic() >= naechster_webdav:
                    await self.webdav_versuch()
                    naechster_webdav = time.monotonic() + 600
                continue
            if time.monotonic() < ruhe_bis or time.monotonic() - gesehen > 1.5:
                continue
            # Nicht sofort verbinden: Direkt nach dem Aufsteigen misst die Waage noch und weist Verbindungen ab
            # (Grund 0x0D). Sie wirbt lange genug; nach ein paar Sekunden nimmt sie an.
            anlauf = float(self.opt.get("anlauf_sekunden", ANLAUF))
            if time.monotonic() - self.funk.serie_beginn < anlauf * funk_mod.ZEITFAKTOR:
                continue
            log.info("Waage meldet sich (Empfang %s dBm) – verbinde %.1f s nach ihrer ersten Meldung", rssi,
                     time.monotonic() - self.funk.serie_beginn)
            for versuch in range(1, 4):
                await self.funk.suche_stoppen()
                try:
                    await self.sitzung_mit(adresse)
                    break
                except sitzung.SetupNoetig:
                    self.hinweis("setup", "Die Waage verlangt einen Schlüssel, den dieses Add-on noch nicht hat. "
                                 "Bitte den Knopf an der Unterseite etwa 3 Sekunden drücken, bis „Start app“ erscheint.")
                    break
                except sitzung.SchluesselFalsch:
                    self.hinweis("falsch", "Die Waage hat den Schlüssel abgelehnt (z. B. nach Batteriewechsel oder "
                                 "nach erneuter Einrichtung in der Withings-App). Bitte den Knopf an der Unterseite "
                                 "etwa 3 Sekunden drücken, dann wird er neu hinterlegt.")
                    break
                except asyncio.CancelledError:
                    # Bumble meldet einen Verbindungsabriss mitten in einer Anfrage als „abgebrochen“.
                    # Nur wenn wirklich dieses Programm beendet wird, weiterreichen.
                    if asyncio.current_task().cancelling():
                        raise
                    log.warning("Versuch %d: Die Waage hat die Verbindung beendet", versuch)
                except Exception as e:  # noqa: BLE001
                    log.warning("Versuch %d fehlgeschlagen: %s", versuch, e if str(e) else repr(e))
                    log.debug("Einzelheiten", exc_info=True)
                finally:
                    self.funk.warteschlange_leeren()
                    await self.funk.suche_starten()
                await asyncio.sleep(4 * funk_mod.ZEITFAKTOR)  # nach einem Abbruch schläft die Waage kurz
                try:
                    adresse, rssi, gesehen = await asyncio.wait_for(self.funk.gesehen.get(), 30)
                except asyncio.TimeoutError:
                    log.info("Die Waage meldet sich nicht mehr – beim nächsten Wiegen geht es weiter")
                    break
            ruhe_bis = time.monotonic() + 15
            self.funk.warteschlange_leeren()

    async def ende(self) -> None:
        await self.funk.stop()
        if self.mqtt:
            self.mqtt.stop()


def adapter_waehlen(gewuenscht: int, gemerkt: str | None) -> int:
    """Die Nummer eines USB-Adapters kann sich ändern (hci0 -> hci1), wenn er sich neu anmeldet.
    Deshalb: den zuletzt benutzten Adapter an seiner Adresse wiederfinden; gibt es nur einen, diesen nehmen."""
    try:
        liste = hci_kanal.adapter_liste()
    except Exception:  # noqa: BLE001
        return gewuenscht
    if gemerkt:
        for a in liste:
            if a["adresse"] == gemerkt:
                return a["index"]
    if any(a["index"] == gewuenscht for a in liste):
        return gewuenscht
    if len(liste) == 1:
        log.info("Adapter hci%d gibt es gerade nicht – nehme den einzigen vorhandenen: hci%d",
                 gewuenscht, liste[0]["index"])
        return liste[0]["index"]
    return gewuenscht


def adapter_melden(index: int) -> None:
    try:
        liste = hci_kanal.adapter_liste()
    except Exception as e:  # noqa: BLE001
        log.debug("Adapterliste: %r", e)
        return
    if liste:
        log.info("Bluetooth-Adapter: %s", "; ".join(f"hci{a['index']} {a['adresse']}" for a in liste))
        if not any(a["index"] == index for a in liste):
            log.error("Adapter hci%d gibt es nicht – bitte „adapter“ in den Einstellungen anpassen", index)
    else:
        log.warning("Kein Bluetooth-Adapter gefunden")


async def amain() -> int:
    opt = optionen_laden(os.environ.get("WAAGE_OPTIONEN", "/data/options.json"))
    logging.basicConfig(level=logging.DEBUG if opt.get("protokoll") == "ausfuehrlich" else logging.INFO,
                        format="%(asctime)s %(message)s", datefmt="%d.%m. %H:%M:%S", stream=sys.stdout)
    ausfuehrlich = opt.get("protokoll") == "ausfuehrlich"
    logging.getLogger("bumble").setLevel(logging.DEBUG if ausfuehrlich else logging.ERROR)

    def sieb(r: logging.LogRecord) -> bool:
        """Normal: nur eigene Meldungen und echte Fehler. Ausführlich: zusätzlich der Funkverkehr mit der
        Waage, aber nur während einer Verbindung und ohne die Flut der Werbepakete."""
        if r.name.startswith("waage") or r.levelno >= logging.ERROR:
            return True
        if not ausfuehrlich or not funk_mod.MITSCHNITT or r.name not in ("bumble.host", "bumble.l2cap", "bumble.smp"):
            return False
        text = " ".join(re.sub(r"\x1b\[[0-9;]*m", "", str(r.getMessage())).split())
        if "ADVERTISING_REPORT" in text or "Advertising_Report" in text:
            return False
        text = re.sub(r"(long_term_key|random_number|encrypted_diversifier): \S+", r"\1: ***", text)  # Kopplung nicht ins Protokoll
        r.msg, r.args = "HCI " + text[:420], ()
        return True

    for h in logging.getLogger().handlers:
        h.addFilter(sieb)
    log.info("Waage lokal %s startet", VERSION)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    daten = os.environ.get("WAAGE_DATEN", "/data")
    ziel = os.environ.get("WAAGE_ABLAGE", "/share/waage")
    pause = 30
    while not stop.is_set():
        dienst = Dienst(opt, daten, ziel)
        index = adapter_waehlen(int(opt.get("adapter") or 0), dienst.zustand.get("adapter_adresse"))
        dienst.funk.transport_name = str(index)
        adapter_melden(index)
        pause = 30
        arbeit = asyncio.create_task(dienst.lauf(stop))
        warten = asyncio.create_task(stop.wait())
        try:
            await asyncio.wait({arbeit, warten}, return_when=asyncio.FIRST_COMPLETED)
            if arbeit.done() and not arbeit.cancelled() and arbeit.exception():
                e = arbeit.exception()
                nr = getattr(e, "errno", None) if isinstance(e, OSError) else None
                # Adapter kurz weg (USB meldet sich neu an) oder Befehl ohne Antwort: bald wieder versuchen
                pause = 30 if nr in (16, 1, 13) else 8
                if nr == 16:
                    log.error("Der Bluetooth-Adapter ist belegt. Nutzt Home Assistant ihn gerade selbst? Dann unter "
                              "Einstellungen → Geräte & Dienste → Bluetooth diesen Adapter deaktivieren oder einen "
                              "zweiten USB-Stick einstecken. Neuer Versuch in %d s.", pause)
                elif nr in (19, 97, 93):
                    log.error("Kein nutzbarer Bluetooth-Adapter hci%s gefunden (%s). Neuer Versuch in %d s.",
                              opt.get("adapter", 0), e, pause)
                elif nr in (1, 13):
                    log.error("Keine Berechtigung für den Bluetooth-Adapter (%s). Bitte das Add-on einmal neu "
                              "installieren, damit Home Assistant die Rechte aus config.yaml übernimmt.", e)
                else:
                    log.error("Unerwarteter Fehler: %r – Neustart in %d s (Adapter vom System zurückgesetzt?)", e, pause)
                    log.debug("Einzelheiten", exc_info=e)
        finally:
            for t in (arbeit, warten):
                t.cancel()
            await asyncio.gather(arbeit, warten, return_exceptions=True)
            await dienst.ende()
        if not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), pause)
            except asyncio.TimeoutError:
                pass
    log.info("Beendet – der Bluetooth-Adapter ist wieder frei")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(amain()))
