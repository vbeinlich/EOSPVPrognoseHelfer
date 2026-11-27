"""Synthetic transport fixtures; never evidence for a real reference day."""

import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from eos_pv_helper.normalize import ForecastError
from eos_pv_helper.passive import export_originals
from eos_pv_helper.passive_capture import Collector
from eos_pv_helper.passive_quality import cadence_gaps, monitor, soc_points
from eos_pv_helper.passive_store import CaptureError, Store

NOW = datetime(2026, 6, 1, 12, tzinfo=UTC)


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


@pytest.fixture
def case(tmp_path):
    store = Store(tmp_path / "capture")
    clock = Clock()
    config = {"schema_version": 1, "synthetic_only": True, "period_seconds": 30,
        "evcc_url": "http://127.0.0.1:7070", "eos_url": "http://127.0.0.1:8503",
        "ha_url": "http://127.0.0.1:8123", "battery_name": "db:5", "pv_name": "db:4",
        "grid_name": "db:6"}
    requests = []

    def http(url, **kwargs):
        assert kwargs.get("method") == "GET" and "payload" not in kwargs
        requests.append((url, kwargs))
        path = urlsplit(url).path
        if path == "/api/state":
            return {"version": "0.318.1", "battery": {"devices": [
                {"name": "db:5", "soc": 13, "power": 0}]}, "batteryMode": "unknown",
                "mqtt": {"password": "MUST_NOT_SAVE"}, "loadpoints": []}
        if path.endswith("/status"):
            return {"soc": {"value": 13, "error": ""}, "power": {"value": 0, "error": ""}}
        if "/api/config/devices/meter/" in path:
            number = path.rsplit("/", 1)[1]
            return {"name": "db:"+number, "type": "template", "config": {
                "template": "e3dc-rscp", "usage": {"4": "pv", "5": "battery", "6": "grid"}[number],
                "password": "MUST_NOT_SAVE", "key": "MUST_NOT_SAVE"}}
        if path.startswith("/api/states/"):
            return {"entity_id": path.rsplit("/", 1)[1], "state": "13",
                "last_changed": (NOW-timedelta(hours=2)).isoformat(),
                "last_updated": (NOW-timedelta(hours=2)).isoformat(),
                "last_reported": (NOW-timedelta(hours=1)).isoformat()}
        if path.startswith("/api/history/"):
            return []
        if path.endswith("/GENETIC"):
            return {"synthetic_only": True}
        pytest.fail("Unexpected route")

    yield config, store, clock, requests, http
    store.close()


def test_unchanged_soc_getters_create_new_observations_ha_change_time_stays_old(case):
    config, store, clock, calls, http = case
    collector = Collector(config, store, http=http, clock=clock)
    first = collector.tick()
    clock.now += timedelta(seconds=30)
    second = collector.tick()
    assert first["soc"]["percent"] == second["soc"]["percent"] == 13
    assert first["soc"]["source_timestamp"] != second["soc"]["source_timestamp"]
    assert len(soc_points(store.cycles(), clock.now)) == 2
    original = json.loads(store.read_object(second["sources"]["sensor.evcc_battery_soc"]["object_sha256"]))
    assert original["last_reported"] < NOW.isoformat()
    assert len([u for u, _ in calls if u.endswith("db:5/status")]) == 2
    assert monitor(store, config, clock.now)["technical_soc_sampling_verified"] is True


def test_production_payloads_and_credentials_are_not_persisted(case):
    config, store, clock, calls, http = case
    collector = Collector(config, store, http=http, clock=clock)
    collector.tick()
    bodies = b"".join(bytes(r[0]) for r in store.db.execute("SELECT body FROM objects"))
    assert b"MUST_NOT_SAVE" not in bodies
    assert b"password" not in bodies and b"mqtt" not in bodies


@pytest.mark.parametrize("verb,path", [("POST", "/api/batterygridchargelimit/0.1"),
    ("GET", "/api/db/reset"), ("POST", "/v1/optimize"),
    ("GET", "http://127.0.0.1:7070/api/state"), ("GET", "/api/state#secret")])
def test_route_and_method_allowlist_blocks_actions_before_transport(case, verb, path):
    config, store, clock, calls, http = case
    collector = Collector(config, store, http=http, clock=clock)
    with pytest.raises(CaptureError):
        collector.get("evcc", path, method=verb)
    assert calls == []


def test_401_cannot_turn_cached_ha_or_evcc_state_into_new_measurement(case):
    config, store, clock, calls, http = case

    def denied(url, **kwargs):
        if "/api/config/" in url:
            raise ForecastError("HTTP request failed with status 401")
        return http(url, **kwargs)

    collector = Collector(config, store, http=denied, clock=clock)
    for i in range(3):
        clock.now = NOW+timedelta(seconds=30*i)
        assert collector.tick()["soc"] is None
    assert soc_points(store.cycles(), clock.now) == []
    report = monitor(store, config, clock.now)
    assert report["stages"]["2_capture_technical"] == "BLOCKED"
    assert report["status"] == "BLOCKED"


def test_restart_preserves_immutable_objects_reference_start_and_original_samples(case):
    config, store, clock, calls, http = case
    first = Collector(config, store, http=http, clock=clock)
    first.tick()
    original = store.cycles()[0]
    start = store.setting("reference_start_utc")
    clock.now += timedelta(minutes=3)
    Collector(config, store, http=http, clock=clock).tick()
    assert store.cycles()[0] == original
    assert store.setting("reference_start_utc") == start
    for digest, body in store.db.execute("SELECT sha,body FROM objects"):
        assert store.read_object(digest) == body


def test_unreadable_original_archives_are_reported_not_rebuilt(case, tmp_path):
    config, store, clock, calls, http = case
    config["archive_source"] = str(tmp_path / "missing-original-archive")
    cycle = Collector(config, store, http=http, clock=clock).tick()
    assert cycle["archive"]["status"] == "missing"
    assert not (tmp_path / "missing-original-archive").exists()


def test_output_cannot_overlap_credential_source_or_archive(case, tmp_path):
    config, store, clock, calls, http = case
    for key in ("ha_token_file", "evcc_token_file", "archive_source"):
        bad = {**config, key: str(store.root / "secret")}
        with pytest.raises(CaptureError, match="overlaps"):
            Collector(bad, store, http=http, clock=clock)


def test_sqlite_objects_cannot_be_silently_corrupted_or_replaced(case):
    config, store, clock, calls, http = case
    digest = store.object({"original": 13})
    assert digest == store.object({"original": 13})
    assert store.db.execute("SELECT count(*) FROM objects").fetchone()[0] == 1
    with store.db:
        store.db.execute("UPDATE objects SET body=? WHERE sha=?", (b"{}", digest))
    with pytest.raises(CaptureError, match="corrupt"):
        store.read_object(digest)


def test_writer_exclusion_and_configuration_changes_fail_closed(case):
    config, store, clock, calls, http = case
    Collector(config, store, http=http, clock=clock)
    with store.writer():
        with pytest.raises(CaptureError, match="busy"):
            with store.writer():
                pytest.fail("second writer acquired the same capture")
    with pytest.raises(CaptureError, match="settings_changed"):
        Collector({**config, "battery_name": "db:50"}, store, http=http, clock=clock)


def test_monitor_detects_stale_heartbeat_and_soc_without_new_acquisition(case):
    config, store, clock, calls, http = case
    Collector(config, store, http=http, clock=clock).tick()
    count = len(calls)
    report = monitor(store, config, NOW+timedelta(minutes=2))
    assert len(calls) == count
    assert "capture_heartbeat_missing_or_stale" in report["reasons"]
    assert "successful_uncached_soc_read_missing_or_stale" in report["reasons"]


def test_future_boundaries_never_pass_and_missing_dc_mode_prevents_real_acceptance(case):
    config, store, clock, calls, http = case
    Collector(config, store, http=http, clock=clock).tick()
    report = monitor(store, config, clock.now)
    assert report["windows"]["1"]["required_hour_boundaries"] == 25
    assert report["windows"]["1"]["required_quarter_boundaries"] == 97
    assert report["windows"]["7"]["required_quarter_boundaries"] == 673
    assert report["windows"]["1"]["fresh_hour_boundaries"] == 0
    assert not report["windows"]["1"]["historical_acceptance_passed"]
    assert report["stages"]["5_ABC"] == "NOT_RUN"


def test_no_synthetic_success_is_relabelled_as_a_real_day(case):
    config, store, clock, calls, http = case
    Collector(config, store, http=http, clock=clock).tick()
    report = monitor(store, config, NOW+timedelta(days=7, hours=1))
    assert report["synthetic_only"] is True
    assert report["windows"]["1"]["status"] == "NOT_COMPARABLE"
    assert report["windows"]["7"]["status"] == "NOT_COMPARABLE"


@pytest.mark.parametrize("field,value", [("period_seconds", 61), ("synthetic_only", 1),
    ("battery_name", "../../actuator"), ("ha_password", "inline-secret"),
    ("evcc_url", "http://user:password@127.0.0.1:7070")])
def test_invalid_configuration_never_reaches_transport(case, field, value):
    config, store, clock, calls, http = case
    with pytest.raises(ForecastError):
        Collector({**config, field: value}, store, http=http, clock=clock)
    assert calls == []


def test_export_keeps_exact_original_bytes_without_manufacturing_archive_binding(case):
    config, store, clock, calls, http = case
    version = "a"*64
    originals = {"sync-state.json": b'{"original": 1}\n', "sync-report.json": b'{"original":2}'}
    refs = {k: store.object(v, media_type="application/octet-stream") for k,v in originals.items()}
    solution, zip_bytes = b'{"original_solution":true}', b"unvalidated-original-ZIP-bytes"
    item = {"version": version,
        "solution_sha256": store.object(solution, media_type="application/octet-stream"),
        "archive_sha256": store.object(zip_bytes, media_type="application/zip")}
    store.append({"started_at_utc": NOW.isoformat(), "archive": {
        "status": "captured_unvalidated", "originals": refs, "archives": [item],
        "historical_binding_verified": False}})
    destination = export_originals(store)
    assert (destination / "sync-state.json").read_bytes() == originals["sync-state.json"]
    assert (destination / "genetic-evidence" / (version+".zip")).read_bytes() == zip_bytes
    assert (destination / ("solution-"+version+".json")).read_bytes() == solution
    assert export_originals(store) == destination
    assert store.cycles()[0]["archive"]["historical_binding_verified"] is False


def test_corrupted_cycle_cannot_supply_forged_measurement_proof(case):
    config, store, clock, calls, http = case
    Collector(config, store, http=http, clock=clock).tick()
    with store.db:
        store.db.execute("UPDATE cycles SET body=?", (b'{"soc":13}',))
    with pytest.raises(CaptureError, match="cycle_corrupt"):
        store.latest()


def test_malformed_source_response_is_logged_as_failure_not_a_fresh_sample(case):
    config, store, clock, calls, http = case

    def malformed(url, **kwargs):
        return None if url.endswith("/api/state") else http(url, **kwargs)

    cycle = Collector(config, store, http=malformed, clock=clock).tick()
    assert cycle["soc"] is None
    assert "evcc_state_unavailable_or_invalid" in cycle["errors"]
    assert cycle["requests"][0]["status"] == "failed"


def test_sampling_cadence_uses_worst_case_gap_between_successful_read_windows():
    points = [{"at_utc": NOW.isoformat(), "percent": 13,
               "observed_by_utc": (NOW+timedelta(seconds=1)).isoformat()},
              {"at_utc": (NOW+timedelta(seconds=50)).isoformat(), "percent": 13,
               "observed_by_utc": (NOW+timedelta(seconds=65)).isoformat()}]
    gaps = cadence_gaps(points, NOW, NOW+timedelta(seconds=70))
    assert gaps[0]["seconds"] == 65


def test_failed_history_poll_retains_watermark_for_later_original_backfill(case):
    config, store, clock, calls, http = case
    collector = Collector(config, store, http=http, clock=clock)
    first = collector.tick()
    clock.now = NOW+timedelta(hours=1)

    def failed(url, **kwargs):
        if "/api/history/" in url:
            raise ForecastError("HTTP request failed")
        return http(url, **kwargs)

    collector.http = failed
    second = collector.tick()
    assert second["history_end_utc"] == first["history_end_utc"]
    clock.now = NOW+timedelta(hours=2)
    collector.http = http
    collector.tick()
    history_calls = [urlsplit(u) for u, _ in calls if "/api/history/energy" in u]
    assert parse_qs(history_calls[-1].query)["from"] == [(NOW-timedelta(minutes=15)).isoformat()]


def test_unknown_evcc_version_is_not_projected_as_audited_interval_energy(case):
    config, store, clock, calls, http = case

    def changed(url, **kwargs):
        result = http(url, **kwargs)
        if url.endswith("/api/state"):
            result["version"] = "unknown-new-version"
        return result

    cycle = Collector(config, store, http=changed, clock=clock).tick()
    assert "history" not in cycle
    assert "closed_history_unavailable_or_invalid" in cycle["errors"]
    assert cycle["soc"] is None


def test_offline_status_does_not_construct_network_readers_or_resolve_source_hosts(case, monkeypatch, tmp_path):
    from eos_pv_helper import passive

    config, store, clock, calls, http = case
    Collector(config, store, http=http, clock=clock).tick()
    path = tmp_path / "private-config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setattr(passive, "utcnow", clock)
    monkeypatch.setattr(passive, "Collector", lambda *a, **kw: pytest.fail("Offline status created a reader"))
    count = len(calls)
    with store.writer():
        # Status/export must not stop the minute recorder during day acceptance.
        assert passive.main(["--config", str(path), "--output", str(store.root), "--status"]) == 2
    assert len(calls) == count
