"""Weitere Betriebsarten gegen die nachgebaute Waage: Withings-Schlüssel, aufgehobene Benutzerliste, MQTT."""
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

from bumble.link import LocalLink

import funk
from sim_waage import MAC, SimWaage, messung
from test_ablauf import T0, neuer_dienst, warte

funk.ZEITFAKTOR = 0.15


async def ablauf():
    gesendet = []

    class Info:
        def wait_for_publish(self, timeout=None): pass

    class Stub:
        def __init__(self, *a, **k): self.ok = False
        def username_pw_set(self, u, p): pass
        def connect(self, host, port, keepalive=60): self.ok = True
        def loop_start(self): pass
        def loop_stop(self): pass
        def disconnect(self): pass
        def is_connected(self): return self.ok
        def publish(self, topic, payload, qos=0, retain=False):
            gesendet.append((topic, json.loads(payload))); return Info()

    import paho.mqtt.client as mqtt
    mqtt.Client = Stub

    tmp = tempfile.mkdtemp()
    daten, ablage = os.path.join(tmp, "data"), os.path.join(tmp, "share")
    os.makedirs(daten)
    liste = {"sessionid": "alt", "sp": {"users": [{"id": 12345678, "sn": "MAX", "wt": 80.1, "ht": 1.8, "agt": 35.1,
             "sx": 0, "fm": 3}]}, "syp": {"utc": 1, "fwupd": "false"}, "ctp": {"goff": 3600, "dst": 0, "ngoff": 0}}
    json.dump(liste, open(os.path.join(daten, "benutzerliste.json"), "w"))

    link = LocalLink()
    waage = SimWaage(link)
    await waage.start()
    waage.kl = "a" * 32          # von der Withings-App vergeben
    waage.wlan = 0               # Waage ist schon im Bluetooth-Betrieb
    waage.gespeichert = [
        messung(1, [12345678], T0, [(1, 80123, -3), (8, 1600, -2)], 3),
        messung(2, [87654321], T0 + 60, [(1, 61000, -3), (8, 1500, -2)], 3),   # Person ohne Namen
        messung(3, [12345678], T0 - 86400, [(1, 81000, -3)], 0),               # ältere Messung, nur Gewicht
    ]
    opt = {"schluessel": "withings", "withings_kl": "a" * 32, "benutzerliste": "gespeichert", "mqtt": True,
           "mqtt_host": "127.0.0.1", "personen": [{"id": 12345678, "name": "Max"}]}
    dienst = neuer_dienst(link, opt, daten, ablage)
    stop = asyncio.Event()
    lauf = asyncio.create_task(dienst.lauf(stop))
    await asyncio.sleep(0.5)
    await waage.melden(einrichtungsmodus=False)
    await warte(lambda: dienst.sitzungen == 1, sek=60, was="Sitzung mit Withings-Schlüssel")
    await waage.schweigen()

    assert waage.kl == "a" * 32, "der Withings-Schlüssel darf nicht überschrieben werden"
    assert waage.benutzerliste.startswith('{"status":0,"body":{"sessionid":"alt"') and waage.benutzerliste.endswith("}\\0")
    assert '"sn":"MAX"' in waage.benutzerliste and '"utc":1,' not in waage.benutzerliste, "Uhrzeit muss aufgefrischt sein"
    assert dienst.zustand.get("adresse") == MAC and "kl" not in dienst.zustand.d
    assert len(open(os.path.join(ablage, "messungen.jsonl")).readlines()) == 3
    status = [p for t, p in gesendet if t == "waage_lokal/max/status"]
    assert status, "Sensorwerte für Max fehlen"
    # die ältere Nur-Gewicht-Messung darf die neuere nicht überschreiben
    assert status[-1]["gewicht_kg"] == 80.12 and status[-1]["fett_prozent"] == 20.0, status[-1]
    assert not any("person_87654321" in t for t, _ in gesendet), "ohne Namen keine Sensoren"
    assert any(t == "waage_lokal/geraet/status" for t, _ in gesendet)
    print("F ok: Withings-Schlüssel, aufgehobene Benutzerliste übertragen, MQTT nur für benannte Personen")

    stop.set()
    await asyncio.gather(lauf, return_exceptions=True)
    await dienst.ende()
    shutil.rmtree(tmp)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO if "-v" in sys.argv else logging.WARNING, format="%(name)s %(message)s")
    logging.getLogger("bumble").setLevel(logging.ERROR)
    asyncio.run(asyncio.wait_for(ablauf(), 200))
    print("ALLE TESTS BESTANDEN")
