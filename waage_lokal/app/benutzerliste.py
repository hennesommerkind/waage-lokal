"""Benutzerliste der Waage („Waagen-Sitzung“).

Die Body+ weiß nur aus einer solchen Sitzung, wer sie benutzt (Kürzel im Display, Größe, Alter, Geschlecht –
ohne diese Angaben misst sie nur das Gewicht). Solange die Waage ihre Benutzer kennt, braucht es das nicht.
Nach einem Batteriewechsel oder Zurücksetzen sind sie weg. Dann gibt es zwei Wege:

  withings     einmal bei Withings abholen (ohne Anmeldung am Konto: die Waage weist sich mit ihrer eigenen
               Kennung aus) und dabei für später aufheben
  gespeichert  die zuletzt aufgehobene Liste erneut in die Waage schieben – ganz ohne Internet
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
import urllib.parse
import urllib.request

log = logging.getLogger("waage.benutzer")
BASIS = "https://scalews.withings.net/cgi-bin"


def _post(pfad: str, **daten) -> dict:
    daten = {k: v for k, v in daten.items() if v is not None}
    req = urllib.request.Request(f"{BASIS}/{pfad}", data=urllib.parse.urlencode(daten).encode(),
                                 headers={"User-Agent": "Withings UserAgent",
                                          "Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


def von_withings(probe: dict, maske: int | None) -> dict:
    once = _post("once", action="get")["body"]["once"]
    mac, geheim = probe["mac"], probe["secret"]
    h = hashlib.md5(f"{mac}:{geheim}:{once}".encode()).hexdigest()
    js = _post("session", action="new", auth=mac, hash=h, duration="600", currentfw=str(int(probe["softVersion"])),
               mfgid=str(int(probe["mfgId"], 16)), battery_state="-1",
               feature_mask=None if maske is None else str(maske), enrich="t", last_used_network="2", httpslink="3")
    if js.get("status") != 0 or "sessionid" not in js.get("body", {}):
        raise RuntimeError(f"Withings antwortet mit Status {js.get('status')}")
    return js["body"]


def beschreibung(body: dict) -> str:
    leute = [f"{u.get('sn')} (ID {u.get('id')})" for u in body.get("sp", {}).get("users", [])]
    return ", ".join(leute) or "niemand"


def gewichte_eintragen(body: dict, gewichte: dict | None) -> list[str]:
    """Bekannte aktuelle Gewichte in die Liste schreiben (die Waage ordnet Wiegungen darüber zu)."""
    geaendert = []
    for u in body.get("sp", {}).get("users", []):
        g = (gewichte or {}).get(u.get("id"))
        if g and abs(float(u.get("wt") or 0) - g) >= 0.05:
            u["wt"] = round(g, 2)
            geaendert.append(f"{u.get('sn')} {u['wt']} kg")
    return geaendert


def quelle(modus: str, datei: str, gewichte: dict | None = None):
    """Liefert die Funktion, die `fuehre_sitzung` nach der Benutzerliste fragt – oder None."""
    if modus == "withings":
        async def holen(probe: dict, maske):
            body = await asyncio.wait_for(asyncio.to_thread(von_withings, probe, maske), 25)
            tmp = datei + ".neu"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(body, f, ensure_ascii=False)
            os.replace(tmp, datei)
            log.info("Benutzerliste von Withings geholt und aufgehoben: %s", beschreibung(body))
            return body
        return holen
    if modus == "gespeichert":
        async def laden(probe: dict, maske):
            try:
                with open(datei, encoding="utf-8") as f:
                    body = json.load(f)
            except FileNotFoundError:
                log.warning("Es ist noch keine Benutzerliste aufgehoben – einmal „benutzerliste: withings“ wählen")
                return None
            if isinstance(body.get("syp"), dict) and "utc" in body["syp"]:
                body["syp"]["utc"] = int(time.time())
            neu = gewichte_eintragen(body, gewichte)
            log.info("Aufgehobene Benutzerliste wird übertragen: %s%s", beschreibung(body),
                     f" – Gewicht aktualisiert: {', '.join(neu)}" if neu else "")
            return body
        return laden
    return None
