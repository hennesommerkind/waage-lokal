"""Weitergabe der Messungen: MQTT (Sensoren in Home Assistant) und WebDAV (z. B. HiDrive).

Beides ist freiwillig und darf scheitern, ohne dass eine Messung verloren geht – die Dateien
im Ablageordner sind immer zuerst geschrieben.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("waage.ausgabe")

SENSOREN = [
    # Schlüssel im Datensatz, Name, Einheit, device_class, Symbol
    ("gewicht_kg", "Gewicht", "kg", "weight", None),
    ("fett_prozent", "Körperfett", "%", None, "mdi:percent"),
    ("fettmasse_kg", "Fettmasse", "kg", "weight", None),
    ("muskelmasse_kg", "Muskelmasse", "kg", "weight", None),
    ("muskel_prozent", "Muskelanteil", "%", None, "mdi:arm-flex"),
    ("wasser_prozent", "Wasseranteil", "%", None, "mdi:water-percent"),
    ("knochenmasse_kg", "Knochenmasse", "kg", "weight", None),
    ("fettfreie_masse_kg", "Fettfreie Masse", "kg", "weight", None),
    ("bmi", "BMI", None, None, "mdi:human"),
]


def slug(name: str) -> str:
    s = name.lower().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}))
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_") or "person"


# ------------------------------------------------------------------------------ MQTT
def mqtt_zugang(opt: dict) -> dict | None:
    """Zugangsdaten: aus den Add-on-Einstellungen oder – wenn dort leer – vom Supervisor (Mosquitto-Add-on)."""
    if opt.get("mqtt_host"):
        return {"host": opt["mqtt_host"], "port": int(opt.get("mqtt_port") or 1883),
                "username": opt.get("mqtt_benutzer") or None, "password": opt.get("mqtt_passwort") or None}
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return None
    for basis in ("http://supervisor", "http://172.30.32.2"):
        try:
            req = urllib.request.Request(basis + "/services/mqtt", headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(req, timeout=8) as r:
                d = json.loads(r.read().decode()).get("data") or {}
            if d.get("host"):
                return {"host": d["host"], "port": int(d.get("port") or 1883),
                        "username": d.get("username"), "password": d.get("password")}
        except Exception as e:  # noqa: BLE001
            log.debug("Supervisor-Abfrage %s: %r", basis, e)
    return None


class Mqtt:
    def __init__(self, opt: dict):
        self.opt = opt
        self.client = None
        self.angekuendigt: set[str] = set()

    def _verbinden(self) -> bool:
        if self.client is not None and self.client.is_connected():
            return True
        zugang = mqtt_zugang(self.opt)
        if not zugang:
            log.warning("MQTT: keine Zugangsdaten gefunden (Mosquitto-Add-on installiert? sonst mqtt_host eintragen)")
            return False
        import paho.mqtt.client as mqtt
        # Mit Host-Netzwerk ist der Name des Mosquitto-Add-ons nicht immer auflösbar -> dann über den Host selbst
        hosts = [zugang["host"]]
        try:
            socket.getaddrinfo(zugang["host"], zugang["port"])
        except OSError:
            hosts = []
        if "127.0.0.1" not in hosts:
            hosts.append("127.0.0.1")
        for host in hosts:
            try:
                c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="waage_lokal")
                if zugang.get("username"):
                    c.username_pw_set(zugang["username"], zugang.get("password"))
                c.connect(host, zugang["port"], keepalive=60)
                c.loop_start()
                for _ in range(50):
                    if c.is_connected():
                        break
                    import time
                    time.sleep(0.1)
                if c.is_connected():
                    self.client = c
                    self.angekuendigt.clear()
                    log.info("MQTT verbunden (%s:%s)", host, zugang["port"])
                    return True
                c.loop_stop()
            except Exception as e:  # noqa: BLE001
                log.debug("MQTT %s: %r", host, e)
        log.warning("MQTT: Verbindung zum Broker nicht möglich")
        return False

    def _pub(self, topic: str, payload, retain=True) -> None:
        if not isinstance(payload, str):
            payload = json.dumps(payload, ensure_ascii=False)
        info = self.client.publish(topic, payload, qos=1, retain=retain)
        info.wait_for_publish(timeout=5)

    def person(self, name: str, werte: dict) -> bool:
        """Letzte bekannte Werte einer Person veröffentlichen (Sensoren entstehen von selbst)."""
        if not self._verbinden():
            return False
        s = slug(name)
        geraet = {"identifiers": [f"waage_lokal_{s}"], "name": f"Waage {name}", "manufacturer": "Withings/Nokia",
                  "model": "Body+ (lokal)"}
        status = f"waage_lokal/{s}/status"
        try:
            if s not in self.angekuendigt:
                for key, titel, einheit, klasse, symbol in SENSOREN:
                    cfg = {"name": titel, "unique_id": f"waage_lokal_{s}_{key}", "state_topic": status,
                           "value_template": "{{ value_json.%s | default(none) }}" % key,
                           "state_class": "measurement", "device": geraet}
                    if einheit:
                        cfg["unit_of_measurement"] = einheit
                    if klasse:
                        cfg["device_class"] = klasse
                    if symbol:
                        cfg["icon"] = symbol
                    self._pub(f"homeassistant/sensor/waage_lokal_{s}/{key}/config", cfg)
                self._pub(f"homeassistant/sensor/waage_lokal_{s}/zeit/config",
                          {"name": "Letzte Messung", "unique_id": f"waage_lokal_{s}_zeit", "state_topic": status,
                           "value_template": "{{ value_json.zeit }}", "device_class": "timestamp", "device": geraet})
                self.angekuendigt.add(s)
            self._pub(status, werte)
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("MQTT: Veröffentlichen fehlgeschlagen: %r", e)
            return False

    def waage(self, info: dict) -> None:
        if not self._verbinden():
            return
        geraet = {"identifiers": ["waage_lokal_geraet"], "name": "Waage", "manufacturer": "Withings/Nokia",
                  "model": "Body+ (lokal)", "sw_version": str(info.get("firmware", ""))}
        try:
            if "_geraet" not in self.angekuendigt:
                self._pub("homeassistant/sensor/waage_lokal_geraet/verbindung/config",
                          {"name": "Letzte Verbindung", "unique_id": "waage_lokal_geraet_verbindung",
                           "state_topic": "waage_lokal/geraet/status", "value_template": "{{ value_json.zeit }}",
                           "device_class": "timestamp", "entity_category": "diagnostic", "device": geraet})
                self.angekuendigt.add("_geraet")
            self._pub("waage_lokal/geraet/status", info)
        except Exception as e:  # noqa: BLE001
            log.warning("MQTT: Veröffentlichen fehlgeschlagen: %r", e)

    def stop(self) -> None:
        if self.client is not None:
            try:
                self.client.loop_stop()
                self.client.disconnect()
            except Exception:  # noqa: BLE001
                pass


# ------------------------------------------------------------------------------ WebDAV
class WebDav:
    def __init__(self, url: str, benutzer: str, passwort: str):
        self.url = url.rstrip("/")
        self.nur_https = True
        self.kopf = {"Authorization": "Basic " + base64.b64encode(f"{benutzer}:{passwort}".encode()).decode()}

    def _anfrage(self, methode: str, ziel: str, daten: bytes | None = None, typ: str | None = None) -> int:
        kopf = dict(self.kopf)
        if typ:
            kopf["Content-Type"] = typ
        req = urllib.request.Request(ziel, data=daten, method=methode, headers=kopf)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def hochladen(self, dateien: list[str]) -> bool:
        """Lädt die Dateien in den Zielordner. Legt den Ordner an, falls er fehlt."""
        if self.nur_https and not self.url.lower().startswith("https://"):
            log.error("WebDAV: nur https-Adressen werden verwendet (Zugangsdaten gingen sonst unverschlüsselt raus)")
            return False
        try:
            code = self._anfrage("MKCOL", self.url + "/")
            if code not in (201, 301, 405):  # 405 = gibt es schon
                log.debug("WebDAV MKCOL: %s", code)
            ok = True
            for pfad in dateien:
                if not os.path.exists(pfad):
                    continue
                with open(pfad, "rb") as f:
                    daten = f.read()
                ziel = self.url + "/" + urllib.parse.quote(os.path.basename(pfad))
                code = self._anfrage("PUT", ziel, daten, "application/octet-stream")
                if code not in (200, 201, 204):
                    log.warning("WebDAV: %s nicht hochgeladen (HTTP %s)", os.path.basename(pfad), code)
                    ok = False
            if ok:
                log.info("WebDAV: Ablage aktualisiert")
            return ok
        except Exception as e:  # noqa: BLE001
            log.warning("WebDAV: nicht erreichbar (%r) – wird später erneut versucht", e)
            return False
