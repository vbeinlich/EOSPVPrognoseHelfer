# EMS v1.2: passive prospektive Erfassung

Für den ab 28.11.2026 beauftragten dauerhaften Betrieb siehe
[kontinuierlicher Shadow-Dienst](EMS_CONTINUOUS_SHADOW.md). Die folgenden manuellen
Kommandos bleiben Diagnose-/Exportwerkzeuge und sind kein täglicher Betriebsablauf.

Die historische Kandidatensuche ist vorläufig abgeschlossen. Ihre privaten
Originale und Berichte werden nicht verändert. Dieses Modul ergänzt die
Datenerfassung vor dem vorhandenen PR30-Adapter und der nativen PR31-Abnahme;
es enthält keine Simulationsengine, Geräteansteuerung oder Optimierungssuche.

## Vorhandene Messpunkte zuerst prüfen

| Quelle | Erfassung | Verbleibender Nachweis |
|---|---|---|
| evcc 0.318.1, ungecachete E3/DC-RSCP-Getter | Vorhandenes `evcc_soc_sample`, alle 30 s, auch identische Werte; erfolgreiche SoC-/Leistungsantwort und Lesezeitfenster | Authentifizierter GET-Zugang, exakte Batterie-ID und unveränderte geprüfte Treiberkonfiguration |
| HA-Zustände | `last_reported`, `last_updated`, `last_changed` und Abrufzeiten separat, ohne Umstempelung | HA-Abruf oder Zustandsänderung beweisen keinen neuen Geräte-Poll; veraltete Berichte bleiben veraltet |
| PV-/Netz-Gerätestatus | Originalwerte und Lesezeitfenster, Konfigurations-Whitelist | Register, externe PV-Quellen und physische AC-/DC-Grenze müssen unabhängig bestätigt sein |
| Batterie-/PV-/Netz-/Haus-/Ladepunkt-Energie | Originale abgeschlossene evcc-15-Minuten-Slots, überlappender Nachabruf nach Neustart | Softwareintegrale und berechnete Restlast sind keine unabhängigen Hardwarezähler |
| Betriebsmodus, Ladefreigaben, Prioritäts-/Reservewerte und Grenzen | Vorhandene HA-/evcc-Felder und sichere Gerätekonfigurationsfelder | Steuerwunsch, Konfigurationswert und tatsächlicher E3/DC-Readback bleiben verschiedene Größen; fehlende Readbacks sperren die Abnahme |
| LUOX | Persistierte finale evcc-Viertelstundenpreise | Keine neue Tarifquelle, kein erneuter Aufschlag/Steuer, kein importgewichteter Ersatzpreis |
| EOS | Vorhandene Originalantwort und originale Auflösung | Stundenpläne werden nicht auf Viertelstunden aufgeteilt; fehlende originale 900-s-Strategieflüsse bleiben gesperrt |
| EOS-Request/Response/Claim | Bereits vom bestehenden Producer geschriebene `genetic-evidence`-ZIPs sowie originale State-/Report-/Solution-Dateien unverändert kopieren | Bestehender `historical.validate`/`replay_worker.snapshot` muss das vollständige Paket offline zulassen |

Ein unzugänglicher Gerätestatus, ein fehlender DC-Messpunkt oder ein Modus
`unknown` ist ein konkreter Blocker. Das Modul aktiviert keine fehlenden
Sensoren, ändert keine Rechte und ergänzt keine Werte durch Wirkungsgradannahmen.
Die Bezeichnung „E3DC“ oder eine ausgeglichene berechnete Hausbilanz genügt
nicht als physikalischer Messstellenbeleg.

## Zeit- und Originalvertrag

Der Sammler läuft in einem explizit gestarteten Prozess alle 30 Sekunden. Das
lässt Spielraum zur unveränderten Frischegrenze von 60 Sekunden. Fehler,
Suspendierung und verpasste Abfragen werden als Lücken sichtbar; es gibt keine
nachgeholten Messwerte oder Abfragestürme. Bei Prozessstillstand zeigt ein
erneuter Offline-Statusaufruf den veralteten Heartbeat.

Der vorhandene ungecachete SoC-Leser liefert Anfang und Ende eines erfolgreichen
Lesevorgangs, keinen Gerätezeitstempel. Beide tatsächlichen Zeiten werden
gespeichert. Für eine Randprüfung muss das Lesen **vor der Grenze abgeschlossen**
sein. Das Alter wird konservativ vom Leseanfang gerechnet. Ein über die Grenze
reichendes Lesen darf nur für spätere Grenzen verwendet werden. `Actuals` und
PR30 erhalten dazu optional `observed_by_utc`; alte punktgenaue Originale bleiben
unverändert. Es wird kein später beobachteter Wert zurückdatiert.

Normierte Zeitachsen und Abrufprotokolle sind UTC. Originalantworten behalten
ihre ursprünglichen Zeitstempelfelder einschließlich Zeitzonen. Der evcc-
Tarifvertrag bezeichnet 15-Minuten-Slots mit `start`; das abgeleitete Intervallende
wird als Quellvertrag markiert, niemals als neuer Beobachtungszeitpunkt.

Die lokale SQLite-Datei enthält unveränderliche, SHA-256-adressierte Objekte und
appendierte vollständige Erfassungszyklen. Neustarts verwenden dieselbe
gebundene Session. Geänderte Geräte-/Quellenkonfiguration erfordert ein neues
Ausgabeverzeichnis. Der Referenzvorschlag beginnt an der nächsten UTC-Viertelstunde;
ein erfolgreicher Referenztag braucht zusätzlich einen dazu passenden Originalplan.
Unvollständige Diagnoseaufzeichnungen sind kein freigegebener Referenzzeitraum.

Token-Dateien werden nur vom vorhandenen HTTP-Reader benutzt. Tokenwerte,
Authorization-Header, eingebettetes Geräte-YAML und MQTT-/Gerätepasswörter werden
nicht gespeichert. Erfassung und Originale gehören ausschließlich in private
lokale Verzeichnisse. Es erfolgt kein GitHub-/Cloud-Upload und keine automatische
Löschung alter Nachweise.

## Manuelle Inbetriebnahme ohne produktiven Eingriff

`config/passive-capture.example.json` privat kopieren. Lokale Ursprünge und
vorhandene Geräte-IDs prüfen. Optional ausschließlich Dateipfade ergänzen:
`ha_token_file`, `evcc_token_file`, `archive_source`, `energy_mapping_file`.
`reference_start_utc` kann die zukünftige UTC-Viertelstundengrenze eines
regulär entstehenden Originalplans festlegen; die Session verschiebt sie nicht.
Keine Inline-Zugangsdaten. Die evcc-Anmeldung wird nicht per Login-POST erzeugt;
ein bereits freigegebener lesbarer Zugang ist Voraussetzung.

```sh
python -m eos_pv_helper.passive --config private/capture.local.json \
  --output private/reference-new --once
python -m eos_pv_helper.passive --config private/capture.local.json \
  --output private/reference-new --capture-seconds 120
python -m eos_pv_helper.passive --config private/capture.local.json \
  --output private/reference-new --status
```

Erst nach behobenen Schnittstellen-/Messpunktproblemen einen neuen privaten
Referenzlauf starten. Ein manuell gestarteter Lauf von 90.000 Sekunden enthält
Vorlauf bis zur nächsten Viertelstunde und den folgenden Tag. Dies installiert
keinen Dienst oder Scheduler. Rechner, Netzwerk und bestehende Quellen müssen
währenddessen verfügbar bleiben. Vor einer sieben Tage langen Erfassung muss
die erste reale Tagesabnahme erfolgreich sein.

## Gemeinsame Aufbereitung und automatische Qualität

`energy_data.observations_from_evcc` projiziert originale Intervalle in den
bereits vorhandenen Adapter. Keine zweite Berechnungsstrecke. Mapping-Quellen
heißen beispielsweise `evcc:grid:grid:energy`, `evcc:grid:grid:returnEnergy`,
`evcc:pv:<Titel>:energy`, `evcc:battery:<Titel>:energy` und
`evcc:loadpoint:<Titel>:energy`; Quelle und Titel müssen zur Installation passen.
Der SoC-Kanal heißt `capture:verified_soc`.

Das vorhandene Mapping muss getrennte Verbrauchergruppen, bestätigte Einheiten
und AC-/DC-Grenzen enthalten. Originale evcc-Energieslots tragen
`derivation="derived_evcc_interval_integral"`; sie werden nicht in direkte
Hardwaremessungen oder ursprüngliche 5-Minuten-Leistungsmittel umbenannt.
Für Prospektivdaten gilt `interval_seconds=900` und maximal **12,5 Wh pro
Viertelstunde**, entsprechend unverändert 50 Wh pro Stunde.

Nur eine tatsächlich gemessene PV-DC-Quelle darf zusätzlich
`measurement_point="pv_inverter_input_dc"` und `basis="dc_bus"` deklarieren.
Der gemeinsame Adapter bewahrt ihre ursprüngliche DC-Energie zusätzlich zur
explizit umgerechneten AC-Bilanz. Aus einer AC-PV-Reihe entsteht niemals ein
nativer DC-Eingang. Wirkungsgrade benötigen den bestehenden unabhängigen,
SHA-gebundenen Kalibrierbeleg. Nicht bestätigte Quellen werden nicht konfiguriert.

`quality.json` wird automatisch nach jedem Zyklus aktualisiert:

- Frische erfolgreicher Geräte-Lesevorgänge und Heartbeat;
- Beobachtungslücken über 60 Sekunden, auch bei zufällig frischen Stundengrenzen;
- 25 Stunden- und 97 Viertelstundengrenzen für 24 h, 169 bzw. 673 für sieben Tage;
- vorhandene abgeschlossene Originalintervalle pro Quelle und Preise;
- bei vorhandenem bestätigtem Mapping sofortige gemeinsame Aufbereitung der
  abgeschlossenen Intervalle einschließlich stündlichem/viertelstündlichem Bilanzgate;
- fehlende Messgrenzen, Originalarchive, Strategien und physische Modusnachweise.

Leere, zukünftige, veraltete und synthetische Daten ergeben keine reale Abnahme.
Synthetische Tests prüfen Softwarefunktion und müssen als solche markiert bleiben.
Der Capture-Monitor gibt selbst keine physikalische Kalibrierung oder Ersparnis frei.

## Abnahmestufen und bestehender Replay

1. Schnittstellen: erfolgreiche Leser, bestätigte Identitäten/Messgrenzen und
   tatsächlich verfügbare Readbacks. Fehlende Punkte ausdrücklich auflisten.
2. Technik: erfolgreicher unveränderter SoC über mehrere Abfragen, dauerhafte
   Originale, Neustart, Lückenerkennung, ausschließlich GET, keine Zugangsdatenablage.
3. 24 Stunden: vollständige Originale, alle Grenzen und minütliche Beobachtungen;
   danach bestehende strenge native Abnahme. Der Sammler ersetzt deren PASS nicht.
4. Sieben Tage: erst nach Tages-PASS verlängern; genau 168 UTC-Stunden, keine Hochrechnung.
5. A/B/C: vorhandene native Engine, archivierte Steuerfolge, identische Parameter,
   bestätigter realer Betriebsmodus, ursprüngliche 900-s-Preise und derselbe
   Batterie-Endwert. DC-/Wechselrichterverluste nach bestehendem Vertrag.

Offline können originale Producerdateien materialisiert werden. Ihre Bytes
bleiben exakt erhalten; fehlende Request-/Claim-Nachweise werden nicht rekonstruiert.
Das Kopieren allein setzt `historical_binding_verified` ausdrücklich nicht auf wahr.
Status und Exporte sind neben einer laufenden Erfassung möglich. Dadurch muss
die minütliche Beobachtung für die Tagesprüfung nicht unterbrochen werden.

```sh
python -m eos_pv_helper.passive --config private/capture.local.json \
  --output private/reference-new --export-originals
python -m eos_pv_helper.passive --config private/capture.local.json \
  --output private/reference-new --export-days 1
# Später nach erfolgreichem Tagesvergleich: --export-days 7
```

Ein fehlgeschlagener Export hinterlässt ein prüfbares `prepared.json`, niemals
ein um die Qualitätsprüfung herum erzeugtes akzeptiertes `actuals.json`.
Danach in der vorhandenen isolierten nativen Umgebung:

```sh
python -m eos_pv_helper.ems_shadow --source <materialisierte-Originale> \
  --actuals <strenger-Actuals-Export> --conditions <unabhaengiger-Kalibrierbeleg> \
  --as-of <abgeschlossenes-UTC-Ende> --output <separates-privates-0700-Verzeichnis>
```

Ist der reale Modus nicht unabhängig bestätigt, bleibt der normale Export
entsprechend unbestätigt; ein Konfigurationswert oder „normal“ im Cache darf das
nicht ändern. Ein nativer Original-Replay kann trotzdem reproduzierbar sein,
während der reale Vergleich weiterhin `NOT_COMPARABLE` bleibt.

Keine Merges, produktiven Installationen, Containerwechsel oder Steuerbefehle
sind Bestandteil dieses Ablaufs. PR #31 bleibt bis zur realen Abnahme Draft.
