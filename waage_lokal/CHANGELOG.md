## 0.1.8

- Verbunden wird jetzt 20 Sekunden nach der ersten Meldung der Waage (vorher 6). Damit klappt das Abholen
  nach einer normalen Wiegung: Die Waage wirbt rund 45 Sekunden, misst aber in den ersten etwa 13 noch.
- Der Funkmitschnitt zeigt den Kopplungsschlüssel nicht mehr.

## 0.1.7

- Diagnose: Das ausführliche Protokoll zeichnet während einer Verbindung den Funkverkehr mit der Waage auf,
  zeigt den Inhalt ihrer Werbepakete und wie lange sie wirbt.
- Die Anlaufzeit vor dem Verbinden ist einstellbar (`anlauf_sekunden`).

## 0.1.6

- Behoben: Trennte die Waage mitten im Verbindungsaufbau, beendete sich das Add-on.
- Verbunden wird erst sechs Sekunden nach der ersten Meldung der Waage. Direkt nach dem Aufsteigen misst sie
  noch und weist Verbindungen ab (Grund 0x0D).

## 0.1.5

- Bei bestehender Kopplung wird sofort nach dem Verbinden verschlüsselt, nicht erst nach zwei Sekunden.
  Nach einer normalen Wiegung hatte die Waage die Verbindung sonst vorher wieder getrennt.
- Ausführliches Protokoll nennt den Grund, wenn eine Verbindung endet.

## 0.1.4

- Der Adapter wird an seiner Adresse wiedergefunden, auch wenn seine Nummer wechselt (hci0 ↔ hci1).
- Personen können ein ungefähres aktuelles Gewicht bekommen; mit „Benutzerliste: gespeichert“ erkennt
  die Waage sie dann wieder. Später wird automatisch das zuletzt gemessene Gewicht verwendet.
- Zweiter Lauf an der echten Waage: Kopplung, Schlüssel und Abholen von Messungen klappen.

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
