# EMS v1.2: Zugänge, Archivierungsreview und Shadow-Abnahme

Update 28.11.2026: Fortgeschriebene Statusdateien sind ausdrücklich erlaubt;
Originalarchive und historische Messdaten bleiben unveränderlich. Die nachfolgende
ältere Bewertung des wörtlichen Statusdatei-Verbots ist damit historisch überholt.
Eigene isolierte Optimierungen und der dauerhafte Betrieb werden im
[neuen Shadow-Ablauf](EMS_CONTINUOUS_SHADOW.md) behandelt. Produktions-POSTs und
Deployment ohne gesonderte Freigabe bleiben ausgeschlossen.

Dieses Verfahren verwendet den vorhandenen Recorder, den PR30-Datenadapter und
die native EOS-Vorwärtssimulation. Es installiert nichts, aktiviert keinen
Zeitplan und startet keine Optimierung. PR #31 bleibt bis zur realen Abnahme Draft.
Anlagenspezifische Ergebnisse und Originale gehören ausschließlich in `private/`
oder ein anderes lokales, von Git ausgeschlossenes Verzeichnis.

## 1. Bestehende Lesezugänge bereitstellen

### evcc

1. Die bereits verwendete lokale evcc-Weboberfläche öffnen und mit dem bestehenden
   Administratorzugang anmelden. Unter Konfiguration/Sicherheit den API-Key-Status
   prüfen. Die geprüfte Version 0.318.1 verwendet einen Bearer-API-Key oder ein
   `auth`-Sitzungscookie; ein HA-Token ist kein evcc-Zugang.
2. Einen **bereits sicher gespeicherten** API-Key verwenden. Die maskierte Anzeige
   und `GET /api/auth/apikey` liefern keinen vorhandenen Klartext-Key zurück.
   Ist dieser nicht mehr vorhanden, zunächst die bestehenden RSCP-Zugangsdaten
   verwenden. Einen Key nicht beiläufig neu erzeugen: Erzeugen/Rotieren ist eine
   Authentifizierungsänderung und kann vorhandene Integrationen betreffen. Dieser
   Ablauf führt weder Login-POSTs noch eine Schlüsselrotation aus.
3. Den bestehenden Key ausschließlich lokal in einer UTF-8-Datei ohne BOM ablegen,
   zum Beispiel `%USERPROFILE%\.codex-secrets\evcc_api_key`. Keine Anführungszeichen,
   kein `Bearer `-Präfix, kein `Get-Content` im geteilten Terminal und keine Chat-
   oder GitHub-Nachricht mit dem Wert. Die private Capture-Konfiguration erhält
   nur `evcc_token_file` mit dem Dateipfad.
4. Geschützte Meter-Konfigurationen mit dem bestehenden HTTP-Reader per GET lesen,
   danach `evcc_soc_sample` verwenden. Eine erfolgreiche Authentifizierung allein
   bestätigt weder Messfrische noch AC-/DC-Grenzen. Geräte-ID, `e3dc-rscp`, `usage`,
   Cache-Freiheit und erfolgreiche ungecachete SoC-/Leistungs-Getter sind Pflicht.

Ein API-Key ist kein durch evcc technisch auf GET begrenzter Schlüssel. Die
Beschränkung dieses Auftrags wird durch die feste GET-Routenliste des Recorders
durchgesetzt. Rohkonfiguration und Zugangsdaten werden nicht archiviert.

### Direkter RSCP-Zugriff

1. Vorhandene E3/DC-Meter-Konfiguration in evcc ansehen. Benötigt werden der bereits
   konfigurierte Host, Port, `user`, `password` und `key`. Nicht die E3/DC-Steuerung
   oder deren Betriebsmodus ändern. Geschwärzte Werte sind keine Zugangsdaten.
2. `user`/`password` sind der bestehende E3/DC-Portalzugang, `key` das bestehende
   lokale RSCP-Passwort. Laut [evcc-Dokumentation](https://docs.evcc.io/en/meters/e3-dc/)
   ist der Standardport 5033; das RSCP-Passwort gehört zum Benutzerprofil am Gerät.
   Ein fehlendes Passwort in dieser Analyse nicht neu setzen oder zurücksetzen.
3. Die vorhandenen Werte in einem lokalen Editor in einer privaten Datei ablegen,
   beispielsweise `%USERPROFILE%\.codex-secrets\e3dc-rscp.local.json` mit den
   JSON-Feldern `host`, `port`, `user`, `password`, `key`. Der Port ist eine Zahl.
   Alternativ den Pfad einer bereits lesbaren bestehenden Konfiguration nennen.
   Werte dürfen nicht in Chat, Terminalprotokoll oder Repository gelangen.
4. Erst danach mit einer vorhandenen RSCP-Bibliothek authentifizieren und reine
   Lese-Tags abfragen. TCP-Erreichbarkeit ist noch kein Authentifizierungs- oder
   Messpunktnachweis. Keine SET-Tags, keine Moduswechsel, keine Ladebefehle.

Nach erfolgreichem Zugang werden SoC, PV-String-/Wechselrichter-DC-Messungen,
Batterie-/DC-Bus-Flüsse, AC-Netzpunkt und Status-/Grenzwerte einzeln überprüft.
Firmwarefehler, fehlende Tags und unbestätigte Indizes bleiben BLOCKED. Eine
unterstützte Modusliste ist kein aktueller Betriebsmodus; ein evcc-Sollwert ist kein
E3/DC-Readback. Generische `EMS_POWER_PV`-/`EMS_POWER_BAT`-Namen ersetzen keine
bestätigte physikalische Messgrenze oder unabhängige DC-Messung.

## 2. Tatsächlichen Container lesen und aktuelle Originale sichern

Ein NAS-Checkout, Image-Tag, Unraid-Template oder altes Dashboard beweist nicht,
welcher Code tatsächlich läuft. Fehlt ein bereits freigegebener Remote-Zugang,
führt der Betreiber diese **lesenden** Schritte im Unraid-Terminal aus. Keine
Zugriffsrechte ändern, keine Docker-API öffnen und keine SSH-Schlüssel erzeugen.

```bash
# Zuerst den tatsächlichen Helper-Namen aus der Liste bestimmen.
docker ps --format '{{.Names}} {{.Image}}'
c='TATSAECHLICHER_HELPER_CONTAINER'
umask 077
out=$(mktemp -d /tmp/ems-v12-inspection.XXXXXX)
docker inspect --type container --format \
'{"id":{{json .Id}},"name":{{json .Name}},"image_id":{{json .Image}},"image_reference":{{json .Config.Image}},"running":{{json .State.Running}},"started_at":{{json .State.StartedAt}},"revision_label":{{json (index .Config.Labels "org.opencontainers.image.revision")}},"mounts":{{json .Mounts}}}' \
  "$c" > "$out/container.json"
image=$(docker inspect --type container --format '{{.Image}}' "$c")
docker image inspect --format \
'{"id":{{json .Id}},"repo_digests":{{json .RepoDigests}},"revision_label":{{json (index .Config.Labels "org.opencontainers.image.revision")}}}' \
  "$image" > "$out/image.json"
```

Nur die ausgewählten Felder exportieren, keinen vollständigen `docker inspect`-
oder Umgebungsdump. Ein lokal gebautes Image kann keinen Registry-Digest und kein
Commit-Label haben; dann sind diese Nachweise ausdrücklich nicht verfügbar.
Eine Commit-Zuordnung verlangt passende Quellhashes, keine Gleichsetzung mit dem
aktuellen Checkout. Die folgenden Modulhashes werden im tatsächlich laufenden
Container gelesen; der neue Python-Prozess schreibt dort keine Dateien:

```bash
docker exec -i "$c" python -B - > "$out/installed-code.json" <<'PY'
import hashlib, importlib.util, json, re, tomllib
from pathlib import Path
result = {}
for name in ('app', 'sync', 'inputs', 'evidence', 'historical', 'event_context'):
    try:
        spec = importlib.util.find_spec('eos_pv_helper.' + name)
        if spec is None:
            result[name] = {'status': 'missing'}
        else:
            p = Path(spec.origin)
            result[name] = {'path': str(p), 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
    except Exception as exc:
        result[name] = {'status': 'BLOCKED', 'error_type': type(exc).__name__}
try:
    argv = Path('/proc/1/cmdline').read_bytes().decode().split('\0')
    explicit = next((a.split('=', 1)[1] for a in argv if a.startswith('--config=')), None)
    if '--config' in argv:
        explicit = argv[argv.index('--config') + 1]
    selected = explicit or '/app/config.toml'
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+', selected):
        raise ValueError('config_path_not_exportable')
    raw = Path(selected).read_bytes()
    config = tomllib.loads(raw.decode('utf-8'))
    allowed = {'enabled', 'run_enabled', 'write_enabled', 'source', 'freshness',
               'interval_seconds', 'retail_prices_confirmed', 'max_age_seconds'}
    result['configuration'] = {
        'path': selected, 'sha256': hashlib.sha256(raw).hexdigest(),
        'selection': 'pid1_explicit_argument' if explicit else 'unconfirmed_default_candidate',
        'selected': {section: {k: v for k, v in config.get(section, {}).items()
                              if k in allowed}
                     for section in ('source', 'soc', 'prices', 'eos', 'trigger', 'evidence')}}
except Exception as exc:
    result['configuration'] = {'status': 'BLOCKED', 'error_type': type(exc).__name__}
print(json.dumps(result, indent=2))
PY
```

Die aktive Konfiguration anhand des gestarteten Programms/`--config` und der
Mounts bestätigen. `/app/config.toml` ist der Standard des geprüften Helper-CLI,
nicht automatisch ein Beweis für den laufenden Prozess. Nur ausgewählte
Konfigurationswerte und Hash exportieren, keine Tokens/Passwörter. Ein bestehender
Anlagenexport kann dafür privat bereitgestellt werden.

Nach Bestätigung des tatsächlichen Output-Mounts die dort vorhandenen Originale
kopieren. Das Beispiel gilt nur für einen bestätigten `/output`-Pfad:

```bash
docker cp "$c":/output/sync-report.json "$out/sync-report.json"
docker cp "$c":/output/sync-state.json "$out/sync-state.json"
sha256sum "$out/sync-report.json" "$out/sync-state.json" > "$out/originals.sha256"
printf '%s\n' "$out"
```

Die Dateien müssen beim ersten Kopieren in diesem neuen Verzeichnis noch fehlen.
Keine aktive Datenbank öffnen/kopieren. Die zwei Kopien sind zunächst einzelne
Originale, kein atomarer gemeinsamer Snapshot. Report-Ereignis und persistierter
Claim müssen anschließend übereinstimmen; bei einem Zykluswechsel einen weiteren
Export in einem **neuen** Verzeichnis erstellen. Originale nicht korrigieren.

Den Export über einen vorhandenen sicheren Übertragungsweg lokal bereitstellen,
beispielsweise unter `%USERPROFILE%\.codex-secrets\ems-source-readback\`.
Auch Messberichte und Container-Mounts bleiben privat, nicht in PR-Kommentaren.

## 3. Archivierung vor jeder produktiven Integration prüfen

Der vorhandene Hook ist in `sync.py` integriert; Implementierung und Validierung
stehen in `evidence.py`/`historical.py`. Siehe [Archivvertrag](GENETIC_EVIDENCE.md).
Es ist keine weitere Archivierungsengine erforderlich.

| Kriterium | Vorhandener Nachweis und Grenze |
|---|---|
| Keine zusätzlichen API-/Geräteaktionen | `test_no_additional_api_calls_or_changed_dispatch_payload` vergleicht aktivierte und deaktivierte Archivierung einschließlich HTTP-Aufrufliste/Payload. Der Hook selbst hat keinen HTTP-Client. |
| Keine Änderung gespeicherter Steuerfolgen | Archivierung speichert die Originalresponse und den Request-Beleg; keine Optimierung oder neue Steuerfolge. Die gesamte Kandidatenversion muss zusätzlich gegen die **tatsächlich installierte** Version geprüft werden. |
| Originale bleiben unverändert | Exklusive Hardlink-Veröffentlichung, Hashprüfung, keine Ersetzung vorhandener ZIPs; Tests für Konflikte, beschädigte Dateien, Neustart und SIGKILL. |
| Striktes Verbot jeglicher Überschreibung | **Nicht erfüllt:** Die aktuelle Sync-Integration ergänzt nach dem Archivieren `sync-report.json` um Archivstatus und schreibt den laufenden Health-Status. Unveränderliche Mess-/Archivoriginale und fortgeschriebene Statusdateien sind zu unterscheiden. Ohne ausdrückliche Klärung dieser Anforderung keine Deployment-Freigabe ableiten. |
| Kein Einfluss auf Preis-/SoC-Verarbeitung | Nur gegen den verifizierten Runtime-Baseline-Diff nachweisbar. Der Vergleich mit einem älteren Checkout kann zusätzliche Preis-/SoC-Änderungen enthalten und reicht dann nicht als reiner Archivierungs-Patch. |
| Fehler bleiben sichtbar | Fehlendes/ungültiges Archiv wird nicht erfunden; I/O-Fehler lösen keine erneute Optimierung aus. Eingabeerfassung benötigt Zeit; die unveränderte finale SoC-Frischeprüfung kann danach einen abgelaufenen Dispatch sperren. |

**Noch keine produktive Deployment-Freigabe.** Vorzulegen sind:

1. Bestätigte laufende Image-ID/Digest, Commit soweit belegt, Modulhashes, aktive
   private Konfiguration und aktuelle Original-Reports/Claims.
2. Vollständiger Runtime-Diff gegen genau diesen Stand, ohne ungeprüfte Preis-,
   SoC-, Steuerungs- oder Scheduleränderungen. Ein Diff gegen einen NAS-Checkout
   ist bis zum Image-Nachweis lediglich ein Review-Diff.
3. Die ausgeführten Tests mit Code-/Image-Fingerprints; Mock- und synthetische
   Tests dürfen nicht als erfolgreiche reale Referenzmessung bezeichnet werden.
4. Eine Entscheidung zur fortgeschriebenen Statusdatei sowie ein bestätigter
   Speicher-/Aufbewahrungsplan. Diese offenen Punkte nicht stillschweigend als
   erfüllt markieren.

### Speicher und Aufbewahrung

Eine Archivdatei darf maximal 60.000.000 Byte groß sein; jede ursprüngliche Datei
maximal 8.000.000 Byte. Die Veröffentlichung prüft zusätzlichen freien Platz von
1 MiB, ersetzt aber keinen längerfristigen Kapazitätsplan. Kein automatisches
Löschen und keine automatische Retention-Verkürzung sind implementiert.

Für `n` echte Ereignisse pro Tag und `d` Tage beträgt eine konservative ZIP-
Reservierung `(n*d + 1) * 60.000.000 + 1.048.576` Byte einschließlich einer
weiteren Staging-Datei. Bei einem Ereignis pro Tag sind das ungefähr 481 MB für
sieben Tage bzw. 1,861 GB für 30 Tage, zusätzlich zu Messdaten/Logs. Preisrevisionen
können mehr als ein Ereignis täglich erzeugen. Reale ZIP-Größen und Ereignisrate
vor Freigabe messen. Die Referenzoriginale mindestens bis zum abgeschlossenen
Review erhalten; eine spätere Löschung benötigt eine eigene Betreiberentscheidung.

### Rollback ohne Verlust der Originale

- Für eine bereits laufende **identische, geprüfte** Kandidatenversion kann der
  Betreiber nach Freigabe nur `[evidence] enabled=false` setzen. Bereits
  geschriebene Archive und Claims bleiben erhalten; der neue Regressionstest
  `test_disabling_archiver_keeps_originals_and_claim_without_redispatch` prüft das.
  Wie ein Config-Reload tatsächlich erfolgt, hängt vom verifizierten laufenden
  Prozess ab; keinen Neustart als Teil dieser Offline-Prüfung ausführen.
- Ein Image-Rollback ist eine separate produktive Aktion. Vorherige unveränderliche
  Image-ID/Digest und private Config-Revision müssen vorab bekannt sein. Ohne diese
  Angaben ist das Rollback-Verfahren **BLOCKED**, nicht bereits einsatzbereit.
- Niemals alte `sync-state.json` zurückspielen, Claims löschen, alte Events erneut
  dispatchen oder Archive entfernen. Das Abschalten der Archivierung rekonstruiert
  keine zuvor fehlenden Request-Belege.

## 4. Echte 900 Sekunden zunächst ausschließlich offline prüfen

Die native Engine unterstützt bereits `interval_seconds=900`; keine zweite
Simulationsengine und keine Umstellung des produktiven EOS sind erforderlich.
Der bestehende Recorder liest originale Viertelstundenpreise. Stundenpläne dürfen
nicht als originale Viertelstundenstrategien dargestellt werden.

Für einen realen Strategievergleich werden **zwei unabhängig vorhandene,
ursprüngliche** Plan-/Request-Belege benötigt: 3600 s und 900 s mit identischem
24-h-Zeitraum, Start-SoC, Kapazität, Wirkungsgraden, Grenzen und Endwertkurve.
Ein neuer Shadow-Optimierungslauf ist damit nicht automatisch freigegeben; dieser
Ablauf startet keine GENETIC-Suche und sendet keine EOS-Optimierungs-POSTs.
Fehlt der originale 900-s-Plan, bleibt der reale Vergleich BLOCKED.

`tests/integration/test_economics_native.py` prüft weiterhin die vorhandene native
Engine und ergänzt zwei gezielte Nachweise:

- Bei 900 s und 3600 s gelten dieselben 1000-W-Leistungsgrenzen; Energie, Batterie-
  und Wechselrichterverluste sowie Verschleiß skalieren einmal mit der Slotdauer.
- Ein ausdrücklich synthetischer 24-h-Haltefall hat bei beiden Auflösungen 6 kWh
  Netzbezug, keinen Batteriefluss, identischen SoC und Endwert. Wenn die Last
  innerhalb jeder Stunde nur im ersten Viertel anfällt, ergeben ursprüngliche
  Viertelstundenpreise 0,60 EUR, Stundenmittel 1,50 EUR. Die 0,90 EUR Differenz ist
  ein Aggregationseffekt, **keine** EOS-Ersparnis oder reale Wirtschaftlichkeitszahl.

Der reale Bericht muss Energiebilanz, Bezug/Einspeisung, SoC, AC-/DC-Lade- und
Entladeleistung, Verluste, Kosten und Batterie-Endwert getrennt ausweisen.
Leistung entsteht aus Intervallenergie nur mit gekennzeichneter Division durch
die ursprüngliche Slotdauer. Keine importgewichteten Ersatzpreise, keine doppelte
LUOX-Beaufschlagung vollständiger Endkundenpreise und keine rückwirkend erfundenen
Prognosen. Fehlende PV-DC-/Batterie-DC-Grenzen bleiben explizite Sperrgründe.

## 5. Preflight und reale Abnahme

Der [bestehende Capture-Ablauf](EMS_PASSIVE_CAPTURE.md) gilt unverändert. Erst
bei bestätigten Quellen, Zugriffen, Messgrenzen und tatsächlichen Readbacks den
900-s-Preflight in einem neuen privaten Verzeichnis starten. Ein einzelner
Diagnosezyklus oder eine synthetische native Prüfung ist kein Preflight.

Nach PASS folgt eine passive reale 24-h-Erfassung mit originalem passendem Plan,
25 frischen Stundengrenzen, 97 frischen Viertelstundengrenzen und belegten
Beobachtungen mindestens minütlich. Frischegrenze 60 s und Bilanzbudget 50 Wh/h
bzw. 12,5 Wh/15 min bleiben unverändert. Danach strenger nativer A/B/C-Vergleich,
bei PASS Erweiterung auf sieben Tage. Vorher keine reale Ersparnis behaupten.
