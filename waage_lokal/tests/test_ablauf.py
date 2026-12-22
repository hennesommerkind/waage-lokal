"""Ende-zu-Ende-Test: das Add-on gegen die nachgebaute Waage (Kopplung, Sitzung, Ablage)."""
import asyncio
import json
import logging
import os
import shutil
import sys
import tempfile

HIER = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HIER, "..", "app"))
sys.path.insert(0, HIER)

from bumble import hci
from bumble.controller import Controller
from bumble.link import LocalLink
from bumble.transport.common import AsyncPipeSink

import funk
import main
import wpp
from sim_waage import MAC, SimWaage, messung

funk.ZEITFAKTOR = 0.15
T0 = 1_797_400_000  # Dezember 2026


async def warte(bedingung, sek=40, was=""):
    for _ in range(int(sek / 0.05)):
        if bedingung():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"Zeit abgelaufen: {was}")


def neuer_dienst(link, opt, daten, ablage, name="Rechner"):
    c = Controller(name, link=link, public_address="00:1A:7D:DA:71:13")
    d = main.Dienst({**main.STANDARD, **opt}, daten, ablage, hci_paar=(c, AsyncPipeSink(c)))
    d.funk.eigene_adresse = hci.OwnAddressType.RANDOM  # Eigenheit der simulierten Funkstrecke, siehe sim_waage
    return d


async def ablauf():
    tmp = tempfile.mkdtemp()
    daten, ablage = os.path.join(tmp, "data"), os.path.join(tmp, "share")
    os.makedirs(daten)
    link = LocalLink()
    waage = SimWaage(link)
    await waage.start()
    waage.gespeichert = [
        messung(1, [12345678], T0, [(1, 80123, -3), (8, 1600, -2), (76, 6000, -2), (77, 4500, -2), (88, 310, -2), (78, 499, 0)], 3),
        messung(2, [], T0 + 600, [(1, 15200, -3)], 0),
    ]
    opt = {"mqtt": False, "personen": [{"id": 12345678, "name": "Max", "groesse_cm": 180}]}
    dienst = neuer_dienst(link, opt, daten, ablage)
    stop = asyncio.Event()
    lauf = asyncio.create_task(dienst.lauf(stop))

    # --- A: Ersteinrichtung per Knopf ---------------------------------------------------------
    await asyncio.sleep(0.5)
    await waage.melden(einrichtungsmodus=True)
    await warte(lambda: dienst.sitzungen == 1, sek=12, was="Einrichtungssitzung")
    await waage.schweigen()
    z = json.load(open(os.path.join(daten, "zustand.json")))
    assert z["adresse"] == MAC, z
    assert waage.kl == z["kl"] and len(waage.kl) == 32 and waage.adv_key == z["adv_key"]
    assert waage.wlan == 0, "WLAN muss abgeschaltet sein"
    assert waage.gespeichert == [], "Messungen müssen nach dem Ablegen gelöscht sein"
    assert abs(waage.uhr - __import__("time").time()) < 30, (waage.uhr, __import__("time").time())
    assert waage.sitzungen[-1][-3:] == [str(wpp.CMD_SYNC_OK), str(wpp.CMD_SETUP_OK), str(wpp.CMD_DISCONNECT)], waage.sitzungen[-1]
    zeilen = [json.loads(x) for x in open(os.path.join(ablage, "messungen.jsonl"))]
    assert len(zeilen) == 2
    a, b = zeilen
    assert a["person"] == "Max" and a["gewicht_kg"] == 80.12 and a["fett_prozent"] == 20.0 and a["fettmasse_kg"] == 16.0
    assert a["muskelmasse_kg"] == 60.0 and a["wasser_prozent"] == 56.2 and a["knochenmasse_kg"] == 3.1
    assert a["fettfreie_masse_kg"] == 64.12 and a["bmi"] == 24.7 and a["koerperanalyse"] is True and a["roh"]["78"] == 499
    assert b["person"] is None and b["gewicht_kg"] == 15.2 and b["koerperanalyse"] is False and b["fett_prozent"] is None
    assert os.path.exists(os.path.join(daten, "kopplung.json"))
    csv = open(os.path.join(ablage, "messungen.csv"), encoding="utf-8-sig").read().splitlines()
    assert csv[0].startswith("Zeit;Person;Gewicht (kg)") and "Max;80,12;20;16;60" in csv[1], csv
    print("A ok: Kopplung, eigener Schlüssel, WLAN aus, 2 Messungen abgelegt und gelöscht")

    # --- B: normale Wiegung, Challenge mit dem eigenen Schlüssel, gespeicherte Kopplung --------
    # nach jeder Sitzung hört das Add-on 15 s lang nicht auf die Waage (wie das Vorbild) – abwarten
    waage.gespeichert = [messung(3, [12345678], T0 + 86400, [(1, 79800, -3), (8, 1580, -2)], 3)]
    await asyncio.sleep(15.2)
    await waage.melden(einrichtungsmodus=False)
    await warte(lambda: dienst.sitzungen == 2, was="normale Sitzung")
    await waage.schweigen()
    assert str(wpp.CMD_PROBE_CHALLENGE) in waage.sitzungen[-1] and str(wpp.CMD_ASSOCIATION_KEYS_SET) not in waage.sitzungen[-1]
    zeilen = [json.loads(x) for x in open(os.path.join(ablage, "messungen.jsonl"))]
    assert len(zeilen) == 3 and zeilen[-1]["gewicht_kg"] == 79.8 and zeilen[-1]["fett_prozent"] == 19.8
    assert json.load(open(os.path.join(daten, "zustand.json")))["bestaetigt"] is True
    print("B ok: Wiedererkennung über Kopplung, Challenge bestanden, neue Messung abgelegt")

    # --- C: dieselbe Messung noch einmal (Löschen hat nicht geklappt) -> kein Doppel ------------
    waage.gespeichert = [messung(3, [12345678], T0 + 86400, [(1, 79800, -3), (8, 1580, -2)], 3)]
    await asyncio.sleep(15.2)
    await waage.melden(einrichtungsmodus=False)
    await warte(lambda: dienst.sitzungen == 3, was="Wiederholung")
    await waage.schweigen()
    assert len(open(os.path.join(ablage, "messungen.jsonl")).readlines()) == 3
    print("C ok: doppelte Messung erkannt")

    # --- D: Neustart des Add-ons, danach Batteriewechsel ---------------------------------------
    stop.set()
    await asyncio.gather(lauf, return_exceptions=True)
    await dienst.ende()
    dienst = neuer_dienst(link, opt, daten, ablage, "Rechner2")
    assert dienst.zustand.get("adresse") == MAC
    stop = asyncio.Event()
    lauf = asyncio.create_task(dienst.lauf(stop))
    await asyncio.sleep(0.5)
    alter_kl = waage.kl
    await waage.batteriewechsel()
    waage.gespeichert = [messung(4, [], 120, [(1, 80500, -3)], 0)]  # Uhr steht nach Batteriewechsel fast auf null
    await waage.melden(einrichtungsmodus=True)
    await warte(lambda: dienst.sitzungen == 1, sek=60, was="Sitzung nach Batteriewechsel")
    await waage.schweigen()
    assert waage.kl == alter_kl, "derselbe Schlüssel muss wieder hinterlegt werden"
    letzte = json.loads(open(os.path.join(ablage, "messungen.jsonl")).readlines()[-1])
    assert letzte["zeit_unsicher"] is True and letzte["gewicht_kg"] == 80.5
    print("D ok: Neustart übersteht Zustand; nach Batteriewechsel neu gekoppelt und Schlüssel erneut hinterlegt")

    # --- E: fremder Schlüssel in der Waage -> sauberer Hinweis statt Absturz --------------------
    waage.kl = "f" * 32
    waage.gespeichert = [messung(5, [12345678], T0 + 2 * 86400, [(1, 79000, -3)], 0)]
    await asyncio.sleep(15.2)
    await waage.melden(einrichtungsmodus=False)
    await warte(lambda: "falsch" in dienst._hinweis, sek=60, was="Hinweis falscher Schlüssel")
    await waage.schweigen()
    assert len(waage.gespeichert) == 1, "bei falschem Schlüssel darf nichts gelöscht werden"
    assert not lauf.done()
    print("E ok: falscher Schlüssel führt zu Hinweis, nichts gelöscht, Dienst läuft weiter")

    stop.set()
    await asyncio.gather(lauf, return_exceptions=True)
    await dienst.ende()
    shutil.rmtree(tmp)


if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG if "-vv" in sys.argv else logging.INFO if "-v" in sys.argv else logging.WARNING, format="%(name)s %(message)s")
    logging.getLogger("bumble").setLevel(logging.DEBUG if "-vvv" in sys.argv else logging.ERROR)
    asyncio.run(asyncio.wait_for(ablauf(), 400))
    print("ALLE TESTS BESTANDEN")
