# EMS v1.2 – Review des kontinuierlichen Shadow-Dienstes

Stand: 28.11.2026, PR #31 auf Basis von PR #30 und `afa7bf0`.
Dieser Bericht enthält ausschließlich Software- und Abnahmeinformationen,
keine privaten Messreihen oder Zugangsdaten. Deployment ist nicht freigegeben.

| Prüfung | Ergebnis | Bedeutung |
|---|---|---|
| Bestehende native EOS-Engine und GENETIC wiederverwendet | PASS | Keine neue Batteriephysik, keine Optimierungs-HTTP-API |
| Dauerhafter virtueller SoC, Ledger, Wiederaufnahme, Idempotenz | PASS, synthetisch | Zwei Tage mit Neustart geprüft; keine regelmäßigen realen SoC-Resets |
| Lokale Optimierung und nativer 900-s-Replay | PASS, synthetisch | Echte GENETIC-Läufe für 1/24 h, zusätzlich AUTO/FIXED-Randfall |
| Fertiges Container-Paket und Queue-Worker | PASS, synthetisch | Installierte Quellhashes, Originalresponse, Replay und Neustart geprüft; Worker ohne Netzwerk |
| A/B/C-Konten, Endwert, Gebühren, Verschleiß, Lücken | PASS, synthetisch | Gemeinsame Intervalle; unbekannte Daten bleiben unbekannt |
| Dashboard einschließlich mobiler Ansicht und veraltetem Heartbeat | PASS, synthetisch | Fünf Zeiträume, CSP, keine externen Anfragen oder Browserfehler |
| Erreichbare vorhandene GET-Quellen | PASS, lesender Kurztest | Originale bleiben ausschließlich lokal; kein Worker mit echten Daten gestartet |
| Reale frische SoC-/Messgrenzen-Nachweise | BLOCKED | Unveränderte strenge Prüfer; kein Ersatz durch Cachewerte oder AC/DC-Annahmen |
| Reale 15-min-/24-h-/7-Tage-Abnahme | BLOCKED, nicht durchgeführt | Ein einzelner GET-Zyklus ist kein Preflight und keine Abnahme |
| Unraid-Dauerbetrieb | BLOCKED, vorbereitet | Privates Mapping/Verträge und gesonderte Deployment-Freigabe fehlen |
| Produktive Aktivierung/GO | BLOCKED | Keine wirtschaftliche Freigabe aus Softwaretests oder vorläufigen Daten |

Es bestehen nach den unten genannten Tests keine bekannten offenen Software-
Testfehler. Ein vorhandener veralteter SoC ist ein Messfrischefehler (**FAIL**
dieses Nachweises), kein Beleg gegen das native Batteriemodell. Die Genauigkeit
des realen E3/DC-Modells ist weiterhin nicht vollständig quantifiziert.

Bereits vorhanden waren native Vorwärtssimulation, GENETIC, GET-Recorder,
Originalspeicher, PR30-Aufbereitung, strenge Archiv-/Ist-Abnahme und Dashboard.
Neu sind die dauerhafte Orchestrierung mit Queue und Ledger, getrennte virtuelle
Fortschreibung/Referenzrechnung, rollierende Konten, Dashboard-Erweiterung und
ein eigenständiger, optionaler Compose-Stack. Die historische Suche und ihre
Ergebnisse bleiben unverändert. MaxxiCharge und produktive Steuerung werden
nicht erweitert.

## Reproduzierbare Softwareprüfung

- Native Gesamtregression: **1017 bestanden, 1 privater historischer Test
  übersprungen, 6 ausdrücklich markierte Optimierungstests separat ausgeschlossen**.
- Neue fokussierte Gruppe: **26 bestanden**, einschließlich drei echter lokaler
  GENETIC-Fälle. Diese läuft separat mit gesperrtem Netzwerk, schreibgeschützten
  Quellen, UID 10001 und Ressourcenlimits.
- `scripts/shadow_container_smoke.py`: fertiges Paket einschließlich Queue-CLI,
  installiertem Code, Originalarchivierung und Wiederanlauf; synthetische Daten.
- `scripts/shadow_dashboard_fixture.py` plus `dashboard_ui_smoke.mjs
  --expect-continuous`: echter Browser, 390-px-Ansicht, fünf Zeiträume,
  fehlende Kosten und veralteter Heartbeat. Keine externen Requests.
- Ruff, Compose-Konfigurationsprüfung und bestehende Codehash-Prüfungen.
  Das eingefrorene bisherige Dashboard-Paket bleibt unverändert.

Ein frischer CI-Build fand eine inzwischen neue transitive lxml-Version. Die
betroffenen Worker-/Kandidaten-Builds fixieren deshalb die bereits in
`licenses/embedded-sources.json` geprüfte Version 6.1.3; die strenge Binär-/Quell-
und Lizenzprüfung bleibt aktiv. Keine Simulation oder produktive Installation
wird dadurch geändert.

Die CI führt diese Prüfungen zusätzlich zu den bisherigen Unit-, EOS- und
Replay-/Writer-Jobs aus. Der neue Job `shadow-continuous` ist die ausdrücklich
freigegebene Ausnahme für lokale netzisolierte Optimierungssuchen.

## Zum Start konkret erforderlich

1. Separates privates Konfigurationsverzeichnis und getrennten Checkout festlegen;
   die vorhandenen produktiven Container bleiben bestehen.
2. `deploy/shadow/config.example.json` mit realen LAN-URLs/Meter-IDs ergänzen.
   Das vorhandene HA-Token nur über einen lesbaren lokalen Dateipfad bereitstellen.
   Für geschützte frische evcc-Beobachtungen den **bestehenden** API-Key verwenden;
   Anleitung und alternative vorhandene RSCP-Zugangsdaten:
   [EMS_REFERENCE_READINESS.md](EMS_REFERENCE_READINESS.md#1-bestehende-lesezugänge-bereitstellen).
3. Vorhandene PR30-Sensorzuordnung für 900 s übernehmen, Gruppenumfang und
   Messpunkte bestätigen. Originale Energie-/Tarifhistorien reichen für A/B;
   C benötigt zusätzlich vollständige PV-/Standortlast und eine Modellvorlage.
   Die tatsächlichen Leistungsprognosen dürfen unterschiedliche Raster besitzen;
   ihre begrenzte Umrechnung ist im Request dokumentiert.
4. Einspeisevergütung und A-/B-Fixkosten bestätigen. Falls eine vorläufige
   C-Auswertung gewünscht wird, Cache-Anfangswert und AC/DC-Proxy ausdrücklich
   konfigurieren. Ohne diese Angaben wartet C, während verfügbare Originale
   weiter erfasst werden. Annahmen ersetzen keine unabhängigen Messnachweise.
5. Image/Commit, privaten Konfigurationshash, freie Speicherkapazität und neue
   Volumes notieren. Vollständige Befehle für Start, Stopp, Neustart, Speicher-
   messung und Rollback stehen in [EMS_CONTINUOUS_SHADOW.md](EMS_CONTINUOUS_SHADOW.md).
6. **Gesonderte Freigabe für das tatsächliche Unraid-Deployment erteilen.**
   Danach mindestens 15 Minuten technischen Preflight durchführen, 24 Stunden
   sammeln und bei bestandener Datenprüfung auf sieben Tage erweitern. Der
   Dienst benötigt dafür keine täglichen manuellen Simulationsstarts.
7. Für eine validierte wirtschaftliche Entscheidung bleiben unabhängige
   SoC-/DC-/Modus-/Grenzwertnachweise, ursprüngliche strenge Kalibrierpakete
   (`original.zip`, `actuals.json`, `conditions.json`, `physical-evidence.json`),
   vollständige gemeinsame Intervalle und eine quantifizierte Unsicherheit nötig.

Ein automatischer 30-Tage-**vorläufiger** Shadow-Betrieb ist technisch vorbereitet.
Die vollständige reale Vergleichbarkeit hängt weiterhin von diesen Daten ab.
Fehlende geschützte Zugänge sperren einzelne Validierungsfunktionen; sie sind
kein Grund, bereits lesbare Originaldaten oder A/B-Teilbewertungen zu verwerfen.
PR #31 bleibt Draft und ungemergt; es fand kein Unraid-Deployment statt.
