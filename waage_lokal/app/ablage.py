"""Ablage der Messungen: eine Zeile je Wiegung in messungen.jsonl, dazu eine CSV für Excel.

Die JSONL-Datei ist die maßgebliche Quelle (auch für die Auswertungs-App). Die CSV wird daraus
jedes Mal vollständig neu geschrieben.
"""
from __future__ import annotations

import csv
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

FRUEHESTE_PLAUSIBLE_ZEIT = 1_420_070_400  # 1.1.2015 – davor lief die Uhr der Waage noch nicht richtig

CSV_SPALTEN = [
    ("zeit", "Zeit"), ("person", "Person"), ("gewicht_kg", "Gewicht (kg)"), ("fett_prozent", "Fett (%)"),
    ("fettmasse_kg", "Fettmasse (kg)"), ("muskelmasse_kg", "Muskelmasse (kg)"), ("muskel_prozent", "Muskeln (%)"),
    ("wasser_kg", "Wasser (kg)"), ("wasser_prozent", "Wasser (%)"), ("knochenmasse_kg", "Knochenmasse (kg)"),
    ("fettfreie_masse_kg", "Fettfreie Masse (kg)"), ("bmi", "BMI"), ("koerperanalyse", "Körperanalyse"),
    ("benutzer_id", "Benutzer-ID"),
]


def atomar_schreiben(pfad: str, text: str) -> None:
    ordner = os.path.dirname(pfad) or "."
    fd, tmp = tempfile.mkstemp(dir=ordner, prefix=".tmp_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, pfad)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Zustand:
    """Kleiner dauerhafter Merkzettel des Add-ons (Adresse der Waage, Schlüssel, letzte Werte je Person)."""

    def __init__(self, pfad: str):
        self.pfad = pfad
        self.d: dict = {}
        try:
            with open(pfad, encoding="utf-8") as f:
                self.d = json.load(f)
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            # beschädigte Datei nicht stillschweigend überschreiben
            os.replace(pfad, pfad + f".defekt-{int(time.time())}")

    def get(self, k, default=None):
        return self.d.get(k, default)

    def set(self, **kw) -> None:
        self.d.update(kw)
        atomar_schreiben(self.pfad, json.dumps(self.d, ensure_ascii=False, indent=1))


def _rund(x: float | None, n: int = 2) -> float | None:
    return None if x is None else round(x, n)


class Ablage:
    def __init__(self, ordner: str, zeitzone: str, personen: list[dict]):
        self.ordner = ordner
        os.makedirs(ordner, exist_ok=True)
        self.jsonl = os.path.join(ordner, "messungen.jsonl")
        self.csv = os.path.join(ordner, "messungen.csv")
        try:
            self.tz = ZoneInfo(zeitzone)
        except Exception:  # noqa: BLE001
            self.tz = timezone.utc
        self.personen = {int(p["id"]): p for p in personen if p.get("id")}
        self.bekannt: set[str] = set()
        for r in self.alle():
            self.bekannt.add(r.get("schluessel", ""))

    # ------------------------------------------------------------------ lesen
    def alle(self) -> list[dict]:
        out = []
        try:
            with open(self.jsonl, encoding="utf-8") as f:
                for zeile in f:
                    zeile = zeile.strip()
                    if zeile:
                        try:
                            out.append(json.loads(zeile))
                        except ValueError:
                            continue
        except FileNotFoundError:
            pass
        return out

    # ------------------------------------------------------------------ umwandeln
    def datensatz(self, m: dict, probe: dict, empfangen: float | None = None) -> dict:
        """Rohmessung der Waage -> lesbarer Datensatz."""
        empfangen = empfangen or time.time()
        meta = m["meta"]
        werte = {d["name"]: d["value"] for d in m["data"]}
        ids = [i for i in meta.get("userId", []) if i]
        epoch = int(meta.get("time", 0))
        zeit_unsicher = epoch < FRUEHESTE_PLAUSIBLE_ZEIT or epoch > empfangen + 86400
        t = empfangen if zeit_unsicher else epoch

        person = None
        groesse = None
        if len(ids) == 1:
            p = self.personen.get(ids[0])
            person = p.get("name") if p else f"Person {ids[0]}"
            groesse = (p or {}).get("groesse_cm")
        elif len(ids) > 1:
            person = "unklar"

        g = werte.get("weight")
        fett = werte.get("fat_mass")
        muskel = werte.get("muscle_mass")
        wasser = werte.get("hydration")
        knochen = werte.get("bone_mass")

        def anteil(x):
            return _rund(x / g * 100, 1) if (x is not None and g) else None

        r = {
            "schluessel": f"{epoch}-{'_'.join(map(str, ids)) or '0'}-{next((d['raw'] for d in m['data'] if d['type'] == 1), 0)}",
            "zeit": datetime.fromtimestamp(t, self.tz).isoformat(timespec="seconds"),
            "epoch": int(t),
            "zeit_unsicher": zeit_unsicher,
            "person": person,
            "benutzer_id": ids,
            "koerperanalyse": bool(m.get("algo")) and fett is not None,
            "gewicht_kg": _rund(g, 2),
            "fettmasse_kg": _rund(fett, 2),
            "fett_prozent": anteil(fett),
            "muskelmasse_kg": _rund(muskel, 2),
            "muskel_prozent": anteil(muskel),
            "wasser_kg": _rund(wasser, 2),
            "wasser_prozent": anteil(wasser),
            "knochenmasse_kg": _rund(knochen, 2),
            "fettfreie_masse_kg": _rund(g - fett, 2) if (g is not None and fett is not None) else None,
            "bmi": _rund(g / ((groesse / 100) ** 2), 1) if (g and groesse) else None,
            "roh": {str(d["type"]): d["value"] for d in m["data"]},
            "algo": m.get("algo"),
            "empfangen": datetime.fromtimestamp(empfangen, self.tz).isoformat(timespec="seconds"),
            "waage": probe.get("mac"),
        }
        return r

    # ------------------------------------------------------------------ schreiben
    def speichern(self, messungen: list[dict], probe: dict) -> list[dict]:
        """Neue Messungen anhängen (doppelte werden erkannt). Gibt die wirklich neuen Datensätze zurück."""
        neu = []
        for m in messungen:
            r = self.datensatz(m, probe)
            if r["schluessel"] in self.bekannt:
                continue
            neu.append(r)
        if neu:
            with open(self.jsonl, "a", encoding="utf-8") as f:
                for r in neu:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            for r in neu:
                self.bekannt.add(r["schluessel"])
            self.csv_schreiben()
        return neu

    def csv_schreiben(self) -> None:
        import io
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
        w.writerow([titel for _, titel in CSV_SPALTEN])
        for r in sorted(self.alle(), key=lambda x: x.get("epoch", 0)):
            zeile = []
            for k, _ in CSV_SPALTEN:
                v = r.get(k)
                if k == "zeit" and v:
                    v = v[:19].replace("T", " ")
                elif k == "koerperanalyse":
                    v = "ja" if v else "nein"
                elif k == "benutzer_id":
                    v = " ".join(map(str, v or []))
                elif isinstance(v, float):
                    v = f"{v:.2f}".rstrip("0").rstrip(".").replace(".", ",")
                elif v is None:
                    v = ""
                zeile.append(v)
            w.writerow(zeile)
        atomar_schreiben(self.csv, "﻿" + buf.getvalue())  # BOM: Excel erkennt so die Umlaute
