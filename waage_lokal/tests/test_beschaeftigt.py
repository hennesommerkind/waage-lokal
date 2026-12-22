"""Die Waage weist Verbindungen ab, solange sie noch misst – das Add-on muss das überleben und später abholen."""
import asyncio
import logging
import os
import sys
import tempfile
import time

HIER = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HIER, "..", "app"))
sys.path.insert(0, HIER)

from bumble.link import LocalLink

import funk
import main
from sim_waage import SimWaage, messung
from test_ablauf import T0, neuer_dienst, warte

funk.ZEITFAKTOR = 0.15


async def ablauf():
    tmp = tempfile.mkdtemp()
    daten = os.path.join(tmp, "d")
    os.makedirs(daten)
    link = LocalLink()
    waage = SimWaage(link)
    await waage.start()
    dienst = neuer_dienst(link, {"mqtt": False}, daten, os.path.join(tmp, "s"))
    stop = asyncio.Event()
    lauf = asyncio.create_task(dienst.lauf(stop))
    await asyncio.sleep(0.5)
    await waage.melden(True)
    await warte(lambda: dienst.sitzungen == 1, was="Einrichtung")
    await waage.schweigen()
    await asyncio.sleep(15.2)

    # 1) Anlaufzeit: die Waage ist kürzer beschäftigt als das Add-on wartet -> keine Abweisung
    waage.gespeichert = [messung(7, [], T0, [(1, 90000, -3)], 0)]
    waage.beschaeftigt_bis = time.monotonic() + 0.5 * main.ANLAUF * funk.ZEITFAKTOR
    await waage.melden(False)
    await warte(lambda: dienst.sitzungen == 2, sek=40, was="Abholen nach Anlaufzeit")
    assert waage.abgewiesen == 0 and waage.gespeichert == []
    await waage.schweigen()
    await asyncio.sleep(15.2)

    # 2) Die Waage ist länger beschäftigt: Abweisung mitten im Aufbau, danach neuer Versuch – kein Absturz
    waage.gespeichert = [messung(8, [], T0 + 60, [(1, 91000, -3)], 0)]
    waage.beschaeftigt_bis = time.monotonic() + 1.6 * main.ANLAUF * funk.ZEITFAKTOR
    await waage.melden(False)
    await warte(lambda: dienst.sitzungen == 3, sek=60, was="Abholen nach Abweisung")
    assert waage.abgewiesen >= 1 and waage.gespeichert == [] and not lauf.done()
    print("Abweisung ok:", waage.abgewiesen, "mal abgewiesen, danach abgeholt")
    stop.set()
    await asyncio.gather(lauf, return_exceptions=True)
    await dienst.ende()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO if "-v" in sys.argv else logging.ERROR, format="%(name)s %(message)s")
    logging.getLogger("bumble").setLevel(logging.CRITICAL)
    asyncio.run(asyncio.wait_for(ablauf(), 200))
    print("ALLE TESTS BESTANDEN")
