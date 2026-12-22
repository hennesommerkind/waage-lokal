## 0.1.3

- Jede Minute ein Lebenszeichen vom Adapter: Wurde er vom System zurückgesetzt, öffnet das Add-on ihn neu,
  statt stumm weiterzulauschen.

## 0.1.2

- Behoben: Ein Verbindungsabriss beim Verschlüsseln wurde als „Kopplung ungültig“ gewertet und die Kopplung gelöscht.
- Ist der Adapter kurz weg (USB meldet sich neu an), wird nach 8 statt 30 Sekunden neu versucht.

## 0.1.1

- Behoben: Wirbt die Waage nach einer Sitzung ohne Pause weiter, wurde die nächste Wiegung nicht abgeholt.
- Ausführliches Protokoll zeigt jede Minute, wie viele Werbepakete ankommen (gesamt und von der Waage).
- Erster Lauf an einer echten Body+ (Firmware 1651): Einrichtung mit eigenem Schlüssel klappt.

## 0.1.0

- Erste Fassung: Einrichtung per Knopf, eigener Schlüssel, WLAN der Waage aus, Messungen abholen,
  Ablage als JSONL/CSV, Sensoren über MQTT, Ablage per WebDAV.
- Gegen eine nachgebaute Waage getestet, an echter Hardware noch nicht.
