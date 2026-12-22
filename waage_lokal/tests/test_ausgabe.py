"""Tests für die Weitergabe: WebDAV gegen einen kleinen lokalen Server, MQTT gegen einen Mitschreiber."""
import http.server
import json
import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import ausgabe


def test_webdav():
    ablage = {}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _auth(self):
            import base64
            return self.headers.get("Authorization") == "Basic " + base64.b64encode(b"max:geheim").decode()
        def do_MKCOL(self):
            self.send_response(201 if self._auth() else 401); self.end_headers()
        def do_PUT(self):
            n = int(self.headers.get("Content-Length", 0)); body = self.rfile.read(n)
            if not self._auth():
                self.send_response(401); self.end_headers(); return
            ablage[self.path] = body
            self.send_response(201); self.end_headers()

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tmp = tempfile.mkdtemp()
    a, b = os.path.join(tmp, "messungen.jsonl"), os.path.join(tmp, "messungen.csv")
    open(a, "w").write('{"x":1}\n'); open(b, "w").write("Zeit;Person\r\n")
    url = f"http://127.0.0.1:{srv.server_port}/users/max/Waage"

    w = ausgabe.WebDav(url, "max", "geheim")
    assert w.hochladen([a, b]) is False, "http darf ohne ausdrückliche Freigabe nicht benutzt werden"
    w.nur_https = False
    assert w.hochladen([a, b]) is True
    assert ablage["/users/max/Waage/messungen.jsonl"] == b'{"x":1}\n' and "/users/max/Waage/messungen.csv" in ablage
    falsch = ausgabe.WebDav(url, "max", "falsch"); falsch.nur_https = False
    assert falsch.hochladen([a]) is False
    weg = ausgabe.WebDav("http://127.0.0.1:1/x", "a", "b"); weg.nur_https = False
    assert weg.hochladen([a]) is False
    srv.shutdown()
    print("WebDAV ok")


def test_mqtt():
    gesendet = []

    class Info:
        def wait_for_publish(self, timeout=None): pass

    class Stub:
        def __init__(self, *a, **k): self.verbunden = False
        def username_pw_set(self, u, p): self.zugang = (u, p)
        def connect(self, host, port, keepalive=60): self.verbunden = True
        def loop_start(self): pass
        def loop_stop(self): pass
        def disconnect(self): pass
        def is_connected(self): return self.verbunden
        def publish(self, topic, payload, qos=0, retain=False):
            gesendet.append((topic, json.loads(payload), retain)); return Info()

    import paho.mqtt.client as mqtt
    mqtt.Client = Stub
    m = ausgabe.Mqtt({"mqtt_host": "127.0.0.1", "mqtt_port": 1883, "mqtt_benutzer": "u", "mqtt_passwort": "p"})
    werte = {"gewicht_kg": 80.12, "fett_prozent": 20.0, "zeit": "2026-12-16T21:30:00+01:00", "epoch": 1}
    assert m.person("Max Müller", werte) is True
    themen = [t for t, _, _ in gesendet]
    assert "homeassistant/sensor/waage_lokal_max_mueller/gewicht_kg/config" in themen
    cfg = dict((t, p) for t, p, _ in gesendet)["homeassistant/sensor/waage_lokal_max_mueller/gewicht_kg/config"]
    assert cfg["device_class"] == "weight" and cfg["unit_of_measurement"] == "kg" and cfg["unique_id"] == "waage_lokal_max_mueller_gewicht_kg"
    assert cfg["state_topic"] == "waage_lokal/max_mueller/status" and all(r for _, _, r in gesendet)
    assert gesendet[-1] == ("waage_lokal/max_mueller/status", werte, True)
    n = len(gesendet)
    m.person("Max Müller", werte)
    assert len(gesendet) == n + 1, "Sensoren nur einmal ankündigen"
    m.waage({"zeit": "2026-12-16T20:30:00+00:00", "firmware": 1651})
    assert gesendet[-1][0] == "waage_lokal/geraet/status"
    print("MQTT ok")


if __name__ == "__main__":
    test_webdav()
    test_mqtt()
    print("ALLE TESTS BESTANDEN")
