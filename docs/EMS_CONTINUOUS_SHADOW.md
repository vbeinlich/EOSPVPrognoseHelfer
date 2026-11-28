# EMS v1.2 – kontinuierlicher, isolierter Shadow-Betrieb

Implementierung in PR #31, ausgehend von PR #30 und `afa7bf0`. Keine zweite
Simulationsengine. **Kein Deployment und keine produktive Steuerfreigabe.**
Die Freigabe für eigene lokale Optimierungen gilt für den separaten Netzwerk-freien
Worker. Die produktive EOS-Konfiguration und deren 3600-s-Betrieb bleiben unangetastet.
Prüfergebnisse und konkrete Startvoraussetzungen:
[EMS_CONTINUOUS_SHADOW_REVIEW.md](EMS_CONTINUOUS_SHADOW_REVIEW.md).

## Vorhandener Bestand und Ergänzungen

| Aufgabe | Wiederverwendet / ergänzt |
|---|---|
| Physik | Unveränderte native EOS-Revision `8a8cd43a1915668927eda5504b7de039c2e762b4`, vorhandenes `economics_native.simulate` mit Quellhashprüfung |
| Optimierung | Vorhandenes natives `GeneticOptimization.optimize_ems`, feste Seeds, Originalresponse plus überprüfter Vorwärts-Replay; keine Optimierungs-HTTP-API |
| Daten | Bestehender passiver `Collector`, SHA-adressierter `Store`, PR30-`observations_from_evcc` und `prepare`; keine neue Messdatenpipeline |
| Wirtschaftlichkeit | Ursprüngliche finale evcc/LUOX-Viertelstundenpreise, vorhandene native Flüsse/Verluste; neue rollierende Konten und Tarifvergleiche |
| Originale | Unveränderliche Objekte; zusätzliche dauerhafte Job-, Claim-, Response- und Diagnose-Ereignisse mit Hashbezug |
| Dauerbetrieb | Neu: `shadow_service`, `shadow_state`, `shadow_native`; virtueller Cursor, transaktionales Ledger, Queue-Leases und Wiederholungsversuche |
| Anzeige | Vorhandener Dashboard-Renderer, ergänzt um `shadow_view` und `shadow_report` |
| Container | Bestehendes natives Worker-Dockerfile, separater Target `shadow`, neue opt-in Compose-Datei; kein Docker-Socket und keine Produktionsmounts |

## Laufender Ablauf und Zeitbasis

Der Capture-Prozess liest alle 30 Sekunden ausschließlich feste GET-Routen.
Er archiviert Preise, Prognosen und tatsächliche Abrufzeiten. Originale SoC-
Änderungs-, Report- und Geräte-Lesefenster bleiben getrennt. Ein unveränderter
HA-/evcc-Cachewert wird nicht zur neuen physikalischen Beobachtung erklärt.
Die Prognose-Altersprüfung bezieht sich auf den belegten Empfang. Ein vom
Quellsystem nicht gelieferter ursprünglicher Veröffentlichungszeitpunkt ist
damit nicht nachgewiesen; diese Unsicherheit bleibt Teil der Prognosebewertung.

Eine separate Queue übergibt vollständige numerische Requests an den Worker.
Dieser hat `network_mode: none`, keine Zugangsdaten, keine produktiven Dateien
und keinen Docker-Socket. Er startet pro Job einen begrenzten nativen Unterprozess
mit eigener temporärer EOS-Konfiguration, CPU-/Walltime-Limit und zusätzlicher
Laufzeitsperre für Socket-/Prozessaktionen während der Rechnung. Die vertrauenswürdige
native Versionsbestimmung erfolgt davor; die Netzsperre gilt auch während Imports.

Optimiert wird für eine **zukünftige** UTC-Viertelstunde. Preisänderungen, relevante
PV-/Lastprognoseänderungen (konfigurierbare relative Schwelle, mindestens 50 Wh)
und ein neuer Planungshorizont lösen neue lokale Jobs aus. Stabile Publikationen
erzeugen nicht alle 30 Sekunden eine erneute Suche. Die Queue dedupliziert gleiche
Requests, wiederholt Fehler mit exponentiellem Abstand bis höchstens einer Stunde
und übernimmt verwaiste Leases nach Ablauf. Abgelaufene Optimierungsjobs werden
als `expired` archiviert; ihre Steuerfolgen werden nicht rückwirkend benutzt.

Das Raster bleibt 900 Sekunden. Der Horizont umfasst bis zur konfigurierten Grenze
die ursprünglich vollständig vorhandenen ganzen Prognosestunden (mindestens eine).
Preise benötigen originale Viertelstunden. Originale stündliche **Leistungsprognosen**
werden mit dem vorhandenen begrenzten Intervalladapter auf Viertelstunden gemittelt:
400 W für eine belegte Stunde ergeben viermal 100 Wh. Das ist eine ausdrücklich
archivierte Prognoseraster-Umrechnung, keine Interpolation realer SoC-/Energiewerte.
Fehlende Prognosestunden werden nicht verlängert oder mit Null gefüllt. Die native API erwartet
Eingaben ab UTC-Tagesmitternacht und schneidet den vergangenen Präfix selbst ab.
Auch dieser Präfix muss original vorhanden sein; sonst wartet die Optimierung.
Die Uhr wird dafür nicht künstlich verschoben.
Bei gleitenden Quellprognosen wird ausschließlich der vergangene native Präfix
aus bereits vor der Entscheidung empfangenen Original-Snapshots ergänzt und
mit deren SHA-Bezügen archiviert. Zukunftseingaben kommen aus dem aktuellen
Snapshot. Ein erstmaliger Start mitten am Tag kann bis zur ersten vollständig
erfassten UTC-Tagesgrenze warten; fehlende Vergangenheit wird nicht erfunden.

Eine vorab festgelegte **rein virtuelle** Eigenverbrauchsstrategie gilt bei
fehlenden/rechtzeitig nicht fertiggestellten Plänen. Sie heißt sichtbar Fallback,
ist keine Optimierung und sperrt eine GO-Entscheidung. Es werden keinerlei
Steuerbefehle an Geräte oder die produktive EOS-Instanz weitergeleitet.

## Virtuelle Batterie und Ist-Fortschreibung

Die Initialisierung verwendet einmalig einen belegten frischen SoC. Optional kann
der Betreiber ausdrücklich `allow_cached_initial_soc=true` wählen: Dann wird der
beobachtete Cachewert als **vorläufiger virtueller Anfangswert** gespeichert,
nicht als frische zukünftige Ist-Messung. Dieser Status bleibt sichtbar.

Modelldaten werden einmal aus der bereits gespeicherten ursprünglichen EOS-Lösung
über die vorhandene numerische Projektion gelesen. Es werden daraus keine alten
Prognosen oder alten Strategien für neue Entscheidungen übernommen. Nutzbare
Kapazität, Messpunkte, Wirkungsgrade und Betriebsmodus bleiben ohne unabhängigen
Nachweis Modellannahmen. Für die Basisrechnung beträgt der modellierte Verschleiß
null; zusätzliche Kostensätze werden separat als Sensitivität ausgewertet.

Nach Abschluss jedes tatsächlichen Viertelstundenintervalls berechnet **dieselbe
native Engine** die vorher festgelegten virtuellen Aktionen mit den eingetretenen
PV-/Verbrauchsenergien. Der resultierende virtuelle SoC und die Intervallbuchung
werden in einer SQLite-Transaktion gespeichert. Startzeit und Eingangshash sind
eindeutig; ein Neustart oder doppeltes Ereignis kann das Intervall nicht ein zweites
Mal buchen. Reale SoC-Werte setzen die virtuelle Batterie danach niemals zurück.

Für einen noch nicht abgeschlossenen Abschnitt kann eine **separate Projektion**
des virtuellen Startzustands für den nächsten Plan nötig sein. Sie verwendet nur
vor dem jeweiligen Intervall empfangene Prognosen und die vorher bekannten
Steuerfolgen. Die Projektion ändert weder Ist-Ledger noch dauerhaften virtuellen
SoC. Abweichungen zwischen prognostiziertem und später tatsächlich fortgeschriebenem
Startzustand werden nicht durch einen Reset versteckt.

Die Kalibrierreferenz ist getrennt: Bei frischen realen SoC-Randwerten wird ein
nativer Eigenverbrauchs-Referenzschritt mit **realem** Start-SoC berechnet und sein
Endfehler ausgewiesen. Das ist bei unbestätigten DC-/Modusgrenzen eine vorläufige
Modellprüfung, kein bestandener strenger Abnahmetest. Prognosefehler stammen
separat aus den damals gespeicherten Prognosen gegen spätere Ist-Energie.

Späte Daten können ein noch nicht gebuchtes Intervall vervollständigen. Bei einer
Änderung nach der Buchung bleiben Originale und Ledger erhalten; ein separates
Revisionsereignis sperrt GO. Eine korrigierte vollständige Neuberechnung benötigt
einen getrennten, ausdrücklich geprüften Auswertungslauf; keine stille Umschreibung.
Die bestehende Historienabfrage holt nach Neustart begrenzte Abschnitte nach.
Sehr alte nachträgliche Quellenkorrekturen außerhalb dieses Nachabrufs werden
nicht als automatisch entdeckt behauptet.

## Kosten, Endwert und Unsicherheit

- A: tatsächlicher Netzbezug mit 0,32 EUR/kWh, tatsächliche Einspeisung zum
  bestätigten Einspeisetarif. Das ist eine tarifliche Neubewertung realer Flüsse.
- B: dieselben realen Flüsse mit den ursprünglichen finalen LUOX-Viertelstundenpreisen.
  Diese werden nicht erneut mit 3 % oder Umsatzsteuer beaufschlagt. Die Quelle muss
  bereits vollständige Endkundenpreise liefern; Nettobörsenpreise sind kein Ersatz.
- C: fortlaufende virtuelle Flüsse mit denselben dynamischen Endkundenpreisen.
  C ist hypothetisch, keine tatsächlich realisierte Ersparnis.
- D: optionales Perfect-Foresight-Benchmark ist hier ausdrücklich deaktiviert.
  Zukünftige Messwerte gelangen nicht in Optimierungsentscheidungen.

Native Verluste beeinflussen bereits den Netzbezug und werden nicht noch einmal
als Stromkosten addiert. Verschleißkosten pro abgegebener DC-kWh werden als
Sensitivität dargestellt. Eine aus realen AC-Flüssen und Modellwirkungsgrad
abgeleitete DC-Verschleißbasis ist ausdrücklich ein Proxy, keine gemessene Alterung.

Fixkosten werden für A und B getrennt konfiguriert; C verwendet den LUOX-Vertrag
von B. Ein unbekannter Betrag ist `null`, kein angenommener Nullbetrag. Tagesgebühren
werden nach tatsächlicher Länge des Berliner Kalendertags anteilig verteilt,
einschließlich 23-/25-Stunden-Tagen. Verglichen werden immer gemeinsame Intervalle;
fehlende C-Intervalle erzeugen keine scheinbare Ersparnis gegenüber einem längeren
A-/B-Zeitraum.

Der wirtschaftliche Endwert verwendet für beide verglichenen Batterien dieselbe
deklarierte lineare Bewertung nutzbarer AC-Energie. Verglichen werden Änderungen
von Anfang zu Ende, einschließlich verschiedener Anfangsstände und Reservegrenzen.
Fehlen frische reale Randwerte, bleibt die Endwert-bereinigte Ersparnis unbekannt.
Der Netzbezugsfehler der separaten Referenz wird in kWh und Prozent ausgewiesen,
getrennt von der hypothetischen C-Strategieabweichung und von Prognosefehlern.
Die native Optimierung selbst verwendet ihren bestehenden AUTO-Endwertvertrag;
die abschließende gemeinsame Bewertungsannahme wird separat dokumentiert.
Die lokale Response-Prüfung verwendet die gepinnte native Endwertfunktion auch bei
gesättigten kurzen AUTO-Kurven. Bei einem nativen AUTO-Fallback ohne bepreiste
Restlast wird der ausdrücklich konfigurierte skalare Endwert geprüft und der
originale FIXED-Response erhalten. Historische Archivprüfungen bleiben unverändert.

Fehlt direktes PV-DC, kann `pv_proxy_efficiency` ausdrücklich eine **vorläufige
AC-zu-DC-Modellhypothese** aktivieren. Es wird damit kein DC-Messwert erzeugt und
kein strenger Actuals-Export freigegeben. Unsicherheit ist ohne Kalibrierbelege
unquantifiziert; `decision.uncertainty_budget_eur=null` sperrt deshalb GO.

## Datenzugänge: was blockiert welchen Teil?

| Fehlender Nachweis | Auswirkung |
|---|---|
| Geschützter evcc-Key / frischer SoC | A/B-Erfassung weiterhin möglich. C kann nach expliziter Wahl mit vorläufigem Cache-Anfangswert starten. Keine bestätigte minütliche Messfrische. |
| DC-Messpunkte / tatsächlicher E3/DC-Modus | Vorläufige Simulation mit ausdrücklich gewähltem Proxy möglich; strenge Kalibrierung und GO bleiben gesperrt. |
| Verbraucher-/Messstellenmapping | Originaler Netzbezug und A/B-Neubewertung möglich; native C-Ist-Fortschreibung wartet auf vollständige PV-/Standortlast. |
| Einspeisevertrag | Importkosten weiter beobachtbar; keine vollständige Netto-Kostenbewertung oder Optimierung mit erfundener Vergütung. |
| Ursprüngliche Prognosen/Preise oder Mitternachtspräfix | Keine erfundenen Werte; ausstehende Optimierung/Fallback sichtbar. |
| Modellvorlage / Initialwert | C wartet, vorhandene passive Daten und A/B werden weiter gesammelt. |

## Dashboard und GO-/NO-GO

Das vorhandene Dashboard erhält einen zusätzlichen Bereich für heute, gestern,
rollierende sieben/30 Tage und den gesamten Zeitraum. Es zeigt A/B/C-Energiekosten,
Fixkosten, gemeinsame Vergleichsintervalle, Einsparungen, reale/virtuelle SoC-
Verläufe, Netzflüsse, C-Verluste, Referenzfehler, Prognosefehler, Fallbacks,
Job-/Fehlerstatus und letzte erfolgreiche lokale Optimierung. Rohdaten und
Zugangsdaten werden nicht veröffentlicht. Die Beispielveröffentlichung bindet
nur an Host-Loopback; Nginx hört im Container auf `0.0.0.0:3000`.
Energiekosten sind bei Lücken ausdrücklich bekannte Teilsummen mit Zähler je
Szenario. Fehlende Intervalle werden nicht als kostenlos behandelt; eine vollständige
Summe einschließlich Fixkosten bleibt bei unvollständiger Abdeckung unbekannt.
Bezugskosten sind unabhängig von unbekannter Einspeisevergütung sichtbar;
Netto-Kosten und Ersparnisse werden ohne den erforderlichen Tarif nicht erfunden.
Rollierende Sieben-/30-Tage-Fenster enden an der letzten abgeschlossenen UTC-
Viertelstunde, damit vollständige Fenster auch zwischen Rastergrenzen prüfbar sind.

`NO_GO` bleibt aktiv, solange unter anderem sieben vollständige optimierte Tage,
100 % gemeinsame Daten-/SoC-Abdeckung, minütliche belegte Beobachtungen, bestätigte
Fixkosten, positive Endwert-/Verschleiß-/Unsicherheitsbewertung oder strenge reale
Kalibrierbelege fehlen. Unbekannte Beobachtungslücken sind **nicht null**.
Eine positive Anzeige heißt `GO_REVIEW_REQUIRED`, niemals automatische Steuerfreigabe.

Optional beobachtet `strict_calibration_directory` bereits vorhandene PR31-
Abnahmepakete (direkt oder in bis zu 32 Tagesunterverzeichnissen):
`original.zip`, `actuals.json`, `conditions.json`, `physical-evidence.json`.
Der Evidenzhash muss stimmen. Der isolierte Worker führt den bestehenden
Snapshot-Prüfer und `ems_shadow.evaluate` erneut aus. Nur reale `COMPARABLE`-
Ergebnisse mit passendem Modell-/Mappinghash und Abdeckung des ganzen Prüfzeitraums
können berücksichtigt werden; synthetische Flags oder selbst gesetzte PASS-Texte
genügen nicht. Die unveränderten 60 s, 50 Wh/h bzw. 12,5 Wh/15 min und strengen
Start-/Endnachweise bleiben Voraussetzung. Die Beispielgrenzen 5 % Netzabweichung
und 2 pp SoC-MAE sind zusätzliche transparente Modellgütefilter, keine Lockerung
dieser Abnahmekriterien.

## Unraid vorbereiten – noch nicht ausführen ohne Deployment-Freigabe

1. Den geprüften Commit in einem **separaten** Checkout bereitstellen. Keine
   produktiven Containerdefinitionen, Ports, Mounts oder Zeitpläne ersetzen.
2. Ein privates Konfigurationsverzeichnis außerhalb Git anlegen. `config.example.json`
   als `config.json` verwenden. Lokale LAN-URLs und reale Meter-IDs einsetzen;
   die Beispiel-DNS-Namen sind nicht automatisch im produktiven Netzwerk verfügbar.
   Keine Produktionscontainer dafür in neue Netzwerke verschieben.
3. Für C die vorhandene PR30-Zuordnung als `energy-mapping.json` übernehmen und
   auf 900 s / 12,5 Wh einstellen. Das generische Beispiel ist **keine bestätigte
   Anlagenzuordnung**: Verbrauchergruppen, Meter-Titel, Vorzeichen und AC-/DC-Grenzen
   prüfen. Die Batteriehistorie `energy` ist Entladung, `returnEnergy` Ladung im
   geprüften evcc-Vertrag. Keine zusätzliche Fahrzeugzählung der Wärmepumpe.
4. Im privaten `config.json` `energy_mapping_file` auf
   `/run/shadow/energy-mapping.json` setzen. Bestehende Token-Dateien nur lesend
   im privaten Verzeichnis bereitstellen und Dateipfade unter `capture` eintragen.
   UID 10001 muss sie lesen können; keine Werte in Terminal/GitHub ausgeben und
   keine pauschale Änderung bestehender Geheimnisrechte durchführen.
5. Einspeisetarif und A-/B-Tagesgebühren nach Vertrag eintragen. Bei ausdrücklich
   gewünschter vorläufiger C-Variante Cache-Anfangswert/Proxyannahme separat
   aktivieren. Die Annahmen bleiben sichtbar und sind keine Kalibrierfreigabe.
6. `SHADOW_CONFIG_DIRECTORY` auf dieses private Verzeichnis setzen. Konfiguration
   zunächst mit `docker compose ... config` prüfen, ohne Dienste zu starten.

Nach **gesonderter** Freigabe auf Unraid:

```bash
set -e
export SHADOW_CONFIG_DIRECTORY=/PFAD/ZUR/PRIVATEN/SHADOW-KONFIGURATION
docker compose -p ems-shadow -f deploy/shadow/compose.yaml config --quiet
docker compose -p ems-shadow -f deploy/shadow/compose.yaml build capture
export SHADOW_IMAGE=$(docker image inspect ems-shadow:review --format '{{.Id}}')
# Image-ID/Commit, private Config-Hash und Volume-Namen für das Review notieren.
# Neue private Datei; eine vorhandene Konfiguration nicht überschreiben.
(umask 077; set -o noclobber; printf 'SHADOW_CONFIG_DIRECTORY=%s\nSHADOW_IMAGE=%s\n' \
  "$SHADOW_CONFIG_DIRECTORY" "$SHADOW_IMAGE" > "$SHADOW_CONFIG_DIRECTORY/compose.env")
docker compose --env-file "$SHADOW_CONFIG_DIRECTORY/compose.env" -p ems-shadow -f deploy/shadow/compose.yaml pull dashboard
docker compose --env-file "$SHADOW_CONFIG_DIRECTORY/compose.env" -p ems-shadow -f deploy/shadow/compose.yaml up -d --no-build --pull never
docker compose --env-file "$SHADOW_CONFIG_DIRECTORY/compose.env" -p ems-shadow -f deploy/shadow/compose.yaml ps
```

Es entstehen nur die neuen Dienste `capture`, `compute`, `dashboard` und die neuen
Volumes `ems-shadow_shadow-data`, `ems-shadow_shadow-queue`. Worker und Gateway
teilen ausschließlich die Jobqueue; Zugangsdaten und passive Ist-Daten sind nicht
im Worker gemountet. Gateway und Worker werden mit derselben notierten Image-ID
gestartet; das Beispiel zieht beim Start kein anderes Image nach.

Status/Logs und Dashboard nur im eigenen privaten Zugriff ansehen. Nach erfolgreichem
technischem Preflight über mindestens 15 Minuten den Dienst weiterlaufen lassen:
kein täglicher manueller Simulationsstart. Reale Tages-/Wochenbewertungen entstehen
automatisch aus abgeschlossenen Intervallen. Ein gesunder Prozess allein bedeutet
keine gute Messdatenqualität oder wirtschaftliche Abnahme.

```bash
# Geordneter Stopp: nur dieser neue Compose-Projektname.
docker compose --env-file "$SHADOW_CONFIG_DIRECTORY/compose.env" -p ems-shadow -f deploy/shadow/compose.yaml stop
# Wiederaufnahme derselben Daten/Queue, kein SoC-Reset.
docker compose --env-file "$SHADOW_CONFIG_DIRECTORY/compose.env" -p ems-shadow -f deploy/shadow/compose.yaml start
# Kontrollierter Prozessneustart nach eigener Freigabe.
docker compose --env-file "$SHADOW_CONFIG_DIRECTORY/compose.env" -p ems-shadow -f deploy/shadow/compose.yaml restart
```

Rollback: ausschließlich diesen neuen Stack stoppen. Die produktiven Container
laufen unabhängig weiter. Volumes/Originale erhalten; niemals `down -v`, eine alte
State-Datei zurückspielen oder Claims löschen. Ein bereits geprüfter kompatibler
Shadow-Image-Stand kann mit denselben Volumes wieder anlaufen. Vor einem späteren
Schemawechsel ist dessen Rückwärtskompatibilität separat zu prüfen; kein blindes
Image-Downgrade behaupten. Ein gestoppter Worker kann einen laufenden Job verlieren;
Lease-Recovery macht ihn erneut verfügbar, Ledger-Eindeutigkeit verhindert Doppelbuchung.

Konfigurations- und Modelländerungen sind absichtlich gebunden: geänderte Annahmen
nicht still mit einer bestehenden Serie vermischen. Für eine neue Konfiguration
eine neue getrennte Auswertungsserie/Volumes verwenden und die alten erhalten.

## Speicher und Aufbewahrung

Originale, Forecast-Snapshots, Requests/Responses, Claims und Ledger bleiben privat
persistiert. Keine automatische Löschung ist implementiert. Es gibt keine belastbare
reale Tagesrate vor dem Preflight; Beispieldaten sind keine Speicherprognose.
Konservative Queue-Objektgrenze 60 MB, Compute-Request 8 MB, Kalibrier-ZIP derzeit
3 MB. Native Jobs sind auf 180 s und Container auf 2 GB RAM / 1 CPU begrenzt;
der Capture-Prozess auf 768 MB / 0,5 CPU. Echte Auslastung muss vor Ort gemessen werden.

Für das Review zunächst mindestens 5 GB freien Platz reservieren, nach 24 Stunden
die tatsächliche Zunahme messen und für 30 Tage plus Reserve hochrechnen. Dies ist
eine Startreservierung, keine garantierte Obergrenze. Disk-Full erzeugt einen
sichtbaren Persistenz-/Healthfehler; es werden keine Intervalle als erfolgreich
erfunden. Aufbewahrung mindestens bis abgeschlossener GO-/NO-GO-Prüfung; spätere
Archivierung/Löschung nur nach ausdrücklicher Betreiberentscheidung.

## Reproduzierbare Tests und verbleibende reale Abnahme

`tests/test_shadow_continuous.py` prüft unter anderem zwei Tage, Neustart,
Idempotenz, verwaiste Worker-Leases, späte Daten, Preis-/Zeitzuordnung, ex-ante
Projektion, fehlende Daten, DST-Gebühren und unveränderten virtuellen Zustand.
`tests/integration/test_shadow_native.py` führt ausdrücklich lokale echte GENETIC-
Läufe und native Referenzschritte ohne Netzwerk aus. Ein eigener CI-Job erlaubt
diese Tests; die bisherigen Vorbereitungsjobs starten weiterhin keine Suche.
Synthetische Tests sind keine reale 24-h-/7-Tage-Abnahme. Bis zu deren Nachweis
bleiben die wirtschaftlichen Ergebnisse vorläufig und PR #31 Draft/unmerged.
