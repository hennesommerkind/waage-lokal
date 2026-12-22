# Waage lokal

Holt die Messungen einer **Withings/Nokia Body+ (WBS05)** per Bluetooth direkt auf diesen Rechner.
Kein Withings-Konto, keine Withings-App, kein WLAN an der Waage.

Die Werte landen

- als Dateien in `/share/waage/` (`messungen.jsonl` für Programme, `messungen.csv` für Excel),
- als Sensoren in Home Assistant (über MQTT),
- auf Wunsch zusätzlich in einem WebDAV-Ordner, z. B. im HiDrive.

## Stand

Version 0.1 – **auf einer echten Waage noch nicht erprobt.** Das Protokoll stammt aus dem Projekt
[openwithings](https://github.com/totruok/openwithings), das auf einer Body+ mit Firmware 1651 läuft.
Dieses Add-on führt dieselbe Sitzung, bringt aber einen eigenen Bluetooth-Teil mit und ist bisher nur
gegen eine nachgebaute Waage getestet. Der erste Versuch an der echten Waage zeigt, wo es noch hakt –
dafür „Protokoll: ausfuehrlich“ einschalten und das Protokoll mitschicken.

Zwei Dinge sind bewusst anders als beim Vorbild und deshalb am ehesten Fehlerquellen:

1. **Eigener Schlüssel.** Das Vorbild holt den Schlüssel der Waage einmal aus dem Withings-Konto. Dieses
   Add-on schreibt stattdessen bei der Einrichtung einen selbst gewürfelten Schlüssel in die Waage. Falls
   die Waage das nicht annimmt, steht das im Protokoll; dann hilft „schluessel: withings“ (siehe unten).
2. **Eigener Bluetooth-Teil** statt BlueZ, weil sich die nötigen BlueZ-Einstellungen in Home Assistant OS
   nicht setzen lassen.

## Voraussetzungen

- Bluetooth-Adapter am Home-Assistant-Rechner, höchstens ein paar Meter von der Waage entfernt.
  **Das Add-on übernimmt den Adapter allein.** Nutzt Home Assistant ihn für andere Bluetooth-Geräte,
  braucht es einen zweiten USB-Stick (dann „adapter“ passend setzen). **Die Bluetooth-Integration von
  Home Assistant muss für diesen Adapter deaktiviert sein** (Geräte & Dienste → Bluetooth → ⋮ → Deaktivieren).
  Sonst versucht sie, den „verschwundenen“ Adapter zurückzuholen, und setzt ihn dabei mitten in einer
  Sitzung zurück.
- Für die Sensoren: Mosquitto-Add-on und MQTT-Integration (bei Zigbee2MQTT ohnehin vorhanden).

## Einrichten

1. Add-on starten und das Protokoll öffnen. Dort steht: „Noch keine Waage eingetragen …“
2. Waage umdrehen, den **Knopf an der Unterseite etwa 3 Sekunden drücken**, bis „Start app“ erscheint.
3. Im Protokoll läuft jetzt die Einrichtung durch: koppeln, Schlüssel hinterlegen, vorhandene Messungen
   abholen, **WLAN der Waage abschalten**. Am Ende steht „Einrichtung durchlaufen …“.
4. Barfuß wiegen und stehen bleiben, bis die Körperwerte durchgelaufen sind. Nach etwa 20 Sekunden
   erscheint „Neue Messung: …“ im Protokoll.
5. Im Protokoll steht bei der ersten Messung die **Benutzer-ID**. Diese unter „Personen“ einem Namen
   zuordnen (Größe für den BMI) und das Add-on neu starten. Sensoren in Home Assistant entstehen nur für Personen mit Namen.

Ab dann genügt Wiegen. Das Add-on startet mit Home Assistant.

Hinweis: Nach der Einrichtung zeigt die Withings-App für diese Waage nichts Neues mehr an – genau das
ist der Zweck.

## Einstellungen

| Einstellung | Bedeutung |
|---|---|
| `adapter` | Nummer des Bluetooth-Adapters (0 = hci0). Welche es gibt, steht beim Start im Protokoll. |
| `schluessel` | `eigen` (Standard) oder `withings`. |
| `wlan_abschalten` | Schaltet bei der Einrichtung das WLAN der Waage ab. Nur dann meldet sie sich per Bluetooth. |
| `messungen_loeschen` | Löscht abgeholte Messungen von der Waage (sie fasst nur 16). |
| `benutzerliste` | `aus`, `withings` oder `gespeichert` – siehe „Nach einem Batteriewechsel“. |
| `personen` | Liste aus `id`, `name`, optional `groesse_cm`. |
| `mqtt` | Sensoren anlegen. Die Felder `mqtt_host` usw. nur für einen fremden Broker. |
| `webdav_url`, `webdav_benutzer`, `webdav_passwort` | Zielordner für die beiden Dateien, nur https. |
| `protokoll` | `ausfuehrlich` zeigt jeden Rahmen (für die Fehlersuche). |

### HiDrive

Als `webdav_url` den Zielordner angeben, z. B.
`https://webdav.hidrive.strato.com/users/BENUTZERNAME/Waage` (STRATO) oder
`https://webdav.hidrive.ionos.com/Waage` (IONOS). Der übergeordnete Ordner muss existieren; „Waage“
wird angelegt. WebDAV muss im HiDrive-Tarif freigeschaltet sein. Scheitert das Hochladen, bleiben die
Dateien lokal vollständig und es wird alle 10 Minuten erneut versucht.

## Dateien

`/share/waage/messungen.jsonl` – eine Zeile je Wiegung:

```json
{"zeit": "2026-12-17T07:12:03+01:00", "epoch": 1797487923, "person": "Max", "benutzer_id": [12345678],
 "koerperanalyse": true, "gewicht_kg": 80.12, "fettmasse_kg": 16.0, "fett_prozent": 20.0,
 "muskelmasse_kg": 60.0, "muskel_prozent": 74.9, "wasser_kg": 45.0, "wasser_prozent": 56.2,
 "knochenmasse_kg": 3.1, "fettfreie_masse_kg": 64.12, "bmi": 24.7, "roh": {"1": 80.123, "8": 16.0},
 "zeit_unsicher": false, "waage": "00:24:e4:xx:xx:xx"}
```

- Gewicht und Massen liefert die Waage in kg; die Prozentwerte und der BMI sind daraus gerechnet.
- `koerperanalyse: false` heißt: nur Gewicht (Socken, zu kurz gestanden oder niemand erkannt).
- `roh` enthält alle Werte der Waage nach Withings-Messart (1 Gewicht, 8 Fett, 76 Muskeln, 77 Wasser,
  88 Knochen; 16/78/79/80/86 sind Zwischenwerte der Impedanzmessung).
- `zeit_unsicher: true`: Die Uhr der Waage stand falsch (Batteriewechsel); eingetragen ist die Abholzeit.

`/share/waage/messungen.csv` wird aus der JSONL-Datei jedes Mal neu geschrieben (Semikolon, Dezimalkomma).

## Nach einem Batteriewechsel

Die Waage vergisst dabei Kopplung, Schlüssel und ihre Benutzer.

- **Kopplung und Schlüssel:** Knopf wieder 3 Sekunden drücken – das Add-on hinterlegt denselben
  Schlüssel erneut.
- **Benutzer:** Ohne Benutzer misst die Waage nur das Gewicht. Sie bekommt die Liste (Kürzel, Größe,
  Alter, Geschlecht) ausschließlich als „Waagen-Sitzung“ im Withings-Format:
  - `benutzerliste: withings` holt sie einmal bei Withings ab. Dafür ist **keine Anmeldung am Konto**
    nötig – die Waage weist sich mit ihrer eigenen Kennung aus –, aber es ist ein Kontakt zu
    `scalews.withings.net`. Die Liste wird dabei aufgehoben.
  - `benutzerliste: gespeichert` überträgt die aufgehobene Liste erneut, ganz ohne Internet.

  Empfehlung: Solange die Waage ihre Benutzer noch kennt, einmal für eine Wiegung auf `withings`
  stellen, danach auf `aus`. Dann liegt die Liste für den Notfall bereit. Wer das nicht möchte, lässt
  es auf `aus` – solange die Batterien drin bleiben, ändert sich nichts.

## Wenn der eigene Schlüssel nicht angenommen wird

Dann `schluessel: withings` wählen und den Schlüssel der Waage (`kl`, 32 Zeichen) einmalig aus dem
Withings-Konto holen: mit `tools/withings_klsecret.py` aus dem openwithings-Projekt auf einem
beliebigen Rechner. Das Skript fragt E-Mail und Passwort ab und schickt sie nur an Withings.

## Fehlersuche

| Meldung im Protokoll | Was tun |
|---|---|
| Der Bluetooth-Adapter ist belegt | Home Assistant nutzt ihn selbst: unter Geräte & Dienste → Bluetooth deaktivieren oder zweiten Stick nehmen. |
| Kein nutzbarer Bluetooth-Adapter | `adapter` prüfen; Stick eingesteckt? |
| Die Waage verlangt einen Schlüssel … | Knopf 3 Sekunden drücken (Einrichtung). |
| Die Waage hat den Schlüssel abgelehnt | Knopf 3 Sekunden drücken; der Schlüssel wird neu hinterlegt. |
| Versuch 1–3 fehlgeschlagen | Abstand verringern; sonst `protokoll: ausfuehrlich` und Protokoll aufheben. |
| Es kommt gar nichts | Steht die Waage noch im WLAN-Betrieb, meldet sie sich nicht per Bluetooth: Knopf drücken. |

## Zurück zu Withings

Add-on stoppen und die Waage in der Withings-App neu einrichten. Die App schreibt dabei wieder ihren
eigenen Schlüssel und richtet das WLAN ein.

## Technik und Dank

- Protokoll (WPP), Sitzungsablauf und Zeitwerte: [openwithings](https://github.com/totruok/openwithings)
  von Nikita Bogdanov (MIT-Lizenz) und die dort genannten Vorarbeiten (withouthings, scanwatch_ble,
  Gadgetbridge).
- Bluetooth-Stapel: [Bumble](https://github.com/google/bumble) von Google (Apache-2.0).
- Nicht mit Withings verbunden. Für die Nutzung mit eigener Hardware.
