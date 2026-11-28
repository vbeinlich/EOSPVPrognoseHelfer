"""Manual passive GET capture; no optimizer, service calls or device setters."""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from . import economics
from .app import request_json, validate_url
from .evcc_source import evcc_soc_sample
from .normalize import ForecastError
from .passive_store import CaptureError
from .plan_actual import stamp

CONTRACT = "eos-pv-helper/passive-capture-v1"
HA_ENTITIES = (
    "sensor.evcc_battery_soc", "sensor.evcc_battery_mode_value",
    "binary_sensor.evcc_battery_grid_charge_active", "switch.evcc_battery_discharge_control",
    "number.evcc_battery_grid_charge_limit", "select.evcc_priority_soc",
    "select.evcc_buffer_soc", "select.evcc_buffer_start_soc", "sensor.evcc_pv_power",
    "sensor.evcc_battery_power", "sensor.evcc_grid_power", "sensor.evcc_home_power",
    "sensor.evcc_m_tec_evcc_charge_power", "sensor.evcc_scheune_charge_power",
)
STATE_FIELDS = ("version", "error", "battery", "pv", "grid", "homePower", "pvPower",
                "batteryMode", "batteryGridChargeActive", "batteryGridChargeLimit",
                "batteryDischargeControl", "prioritySoc", "bufferSoc", "bufferStartSoc")
METER_FIELDS = ("template", "usage", "externalpower", "capacity", "minsoc",
                "maxsoc", "maxchargepower", "maxdischargepower", "maxacpower")


def utcnow():
    return datetime.now(UTC)


def quarter(at):
    return at.replace(minute=at.minute // 15 * 15, second=0, microsecond=0)


def validate(config):
    allowed = {"schema_version", "period_seconds", "synthetic_only", "evcc_url", "ha_url", "eos_url",
               "battery_name", "pv_name", "grid_name", "ha_token_file", "evcc_token_file",
               "archive_source", "energy_mapping_file", "reference_start_utc"}
    if set(config)-allowed:
        raise CaptureError("capture_config_unknown_fields_no_inline_credentials")
    if type(config.get("schema_version")) is not int or config["schema_version"] != 1:
        raise CaptureError("capture_config_version_invalid")
    period = config.get("period_seconds", 30)
    if type(period) is not int or period != 30:
        raise CaptureError("capture_period_must_be_30_seconds")
    for service in ("evcc", "ha", "eos"):
        origin = config.get(service + "_url", "")
        validate_url(origin)
        parsed = urlsplit(origin)
        if parsed.path not in ("", "/") or parsed.query:
            raise CaptureError("capture_service_must_be_local_origin")
    for usage in ("battery", "pv", "grid"):
        if not re.fullmatch(r"db:[0-9]+", config.get(usage + "_name", "")):
            raise CaptureError("capture_device_identity_required")
    if type(config.get("synthetic_only", False)) is not bool:
        raise CaptureError("capture_synthetic_flag_invalid")


class Collector:
    def __init__(self, config, store, *, http=request_json, clock=utcnow):
        validate(config)
        self.config, self.store, self.http, self.clock = config, store, http, clock
        descriptor = {k: v for k, v in config.items() if k not in (
            "ha_token_file", "evcc_token_file")}
        # Prevent a recorder output from becoming a source or credential directory.
        for key in ("ha_token_file", "evcc_token_file", "archive_source"):
            if config.get(key):
                path = Path(config[key]).resolve()
                if store.root == path or store.root in path.parents or path in store.root.parents:
                    raise CaptureError("capture_output_overlaps_source_or_secret")
        store.bind("configuration", descriptor)
        if store.setting("reference_start_utc") is None:
            start = stamp(config["reference_start_utc"]) if config.get("reference_start_utc") else (
                quarter(clock()) + timedelta(minutes=15))
            if start < clock() or start != quarter(start):
                raise CaptureError("reference_start_must_be_prospective_UTC_quarter_boundary")
            store.bind("reference_start_utc", start.isoformat())
        self.calls = []

    def get(self, service, path, *, selector=None, **kwargs):
        """Only explicit reader routes; no arbitrary configured paths or methods."""
        if kwargs.pop("method", "GET") != "GET" or kwargs.get("payload") is not None:
            raise CaptureError("capture_only_GET_allowed")
        parsed = urlsplit(path)
        allowed = (
            service == "evcc" and (parsed.path in ("/api/state", "/api/history/energy",
                                                   "/api/history/tariffs")
                or re.fullmatch(r"/api/config/devices/meter/(?:[0-9]+|db:[0-9]+/status)",
                                parsed.path))
            or service == "ha" and parsed.path in {"/api/states/" + e for e in HA_ENTITIES}
            or service == "eos" and parsed.path ==
            "/v1/energy-management/optimization/solution/GENETIC")
        if not allowed or parsed.scheme or parsed.netloc or parsed.fragment:
            raise CaptureError("capture_route_not_allowed")
        # Callers cannot override authentication or origin through kwargs.
        if set(kwargs) - {"uncached", "timeout"}:
            raise CaptureError("capture_http_options_not_allowed")
        args = {"method": "GET", "timeout": 3, "uncached": True, **kwargs}
        key = service + "_token_file"
        if self.config.get(key):
            args["token_file"] = self.config[key]
        started = self.clock()
        record = {"service": service, "path": path, "method": "GET",
                  "read_started_at_utc": started.isoformat()}
        self.calls.append(record)
        try:
            value = self.http(self.config[service + "_url"].rstrip("/") + path, **args)
            expected = list if parsed.path in ("/api/history/energy", "/api/history/tariffs") else dict
            if not isinstance(value, expected):
                raise CaptureError("capture_reader_contract_invalid")
            record.update(status="received", read_completed_at_utc=self.clock().isoformat())
            if selector:
                value = selector(value)
                record["storage_scope"] = "measurement_whitelist_credentials_excluded"
            record["object_sha256"] = self.store.object(value)
            return value
        except ForecastError as exc:
            record.update(status="failed", read_completed_at_utc=self.clock().isoformat(),
                          reason="read_failed_or_unauthorized")
            status = re.fullmatch(r"HTTP request failed with status ([0-9]{3})", str(exc))
            if status:
                record["http_status"] = int(status[1])
                if record["http_status"] in (401, 403):
                    record["reason"] = "authenticated_read_access_missing"
            raise

    def meter_config(self, name):
        def select(raw):
            # Never persist the raw device config, including embedded YAML.
            params = raw.get("config", {})
            if not isinstance(params, dict):
                raise CaptureError("capture_meter_configuration_invalid")
            selected = {k: params[k] for k in METER_FIELDS if k in params}
            selected.update({k: True for k in ("cache", "yaml") if k in params})
            return {"name": raw.get("name"), "type": raw.get("type"), "config": selected}
        return self.get("evcc", "/api/config/devices/meter/" + name.split(":")[1], selector=select)

    def sample_soc(self, state):
        origin = self.config["evcc_url"].rstrip("/")

        def reader(url, **kwargs):
            if not url.startswith(origin + "/"):
                raise CaptureError("capture_origin_changed")
            path = url[len(origin):]
            if path.endswith("/status"):
                return self.get("evcc", path, **kwargs)
            return self.meter_config(self.config["battery_name"])

        return evcc_soc_sample(state, {
            "device_name": self.config["battery_name"], "freshness": "e3dc-rscp-status",
            "max_age_seconds": 60}, origin, reader, self.clock,
            refresh_snapshot=lambda: self.snapshot())

    def snapshot(self):
        def select(raw):
            selected = {k: raw[k] for k in STATE_FIELDS if k in raw}
            # Original price publication is also needed for prospective local
            # shadow decisions. Never copy arbitrary configuration/credentials.
            selected["currency"] = raw.get("currency")
            selected["forecast"] = {"grid": raw.get("forecast", {}).get("grid", [])}
            selected["loadpoints"] = [{k: lp[k] for k in ("title", "chargePower", "name") if k in lp}
                                      for lp in raw.get("loadpoints", [])]
            return selected
        return self.get("evcc", "/api/state", selector=select)

    def history(self, previous, *, version):
        if version != "0.318.1":
            raise CaptureError("evcc_history_contract_version_unverified")
        end = quarter(self.clock())
        start = stamp(previous["history_end_utc"]) - timedelta(minutes=15) if (
            previous and previous.get("history_end_utc")) else end - timedelta(minutes=30)
        end = min(end, start + timedelta(days=1))  # Bounded restart/backfill.
        refs = {}
        for kind in ("energy", "tariffs"):
            query = {"from": start.isoformat(), "to": end.isoformat()}
            if kind == "energy":
                query.update(aggregate="15m", grouped="false")
            value = self.get("evcc", "/api/history/" + kind + "?" + urlencode(query))
            refs[kind] = self.store.object(value)
        return {"history_start_utc": start.isoformat(), "history_end_utc": end.isoformat(),
                "history": refs}

    def archive(self):
        """Mirror existing producer originals, never generate or alter a claim."""
        source = self.config.get("archive_source")
        if not source:
            return {"status": "missing", "reason": "original_archive_source_unconfigured"}
        root = Path(source)
        refs = {}
        try:
            for name in ("sync-state.json", "sync-report.json"):
                raw = bounded_read(root / name, 8_000_000)
                refs[name] = self.store.object(raw, media_type="application/octet-stream")
            state = json.loads(self.store.read_object(refs["sync-state.json"]))
            versions = [v for v, c in state.get("events", {}).items()
                        if re.fullmatch(r"[0-9a-f]{64}", v) and c.get("status") == "succeeded"]
            if len(versions) > 4096:
                raise CaptureError("archive_event_budget_exceeded")
            archives, missing = [], []
            for version in versions:
                try:
                    solution = bounded_read(root / ("solution-" + version + ".json"), 8_000_000)
                    bundle = bounded_read(root / "genetic-evidence" / (version + ".zip"), 60_000_000)
                    archives.append({"version": version,
                        "solution_sha256": self.store.object(solution, media_type="application/octet-stream"),
                        "archive_sha256": self.store.object(bundle, media_type="application/zip")})
                except (OSError, CaptureError):
                    missing.append(version)
            return {"status": "captured_unvalidated" if archives else "missing",
                    "originals": refs, "archives": archives, "missing_versions": missing,
                    "historical_binding_verified": False}
        except (OSError, ValueError, CaptureError):
            return {"status": "missing", "reason": "original_archive_unreadable_or_incomplete"}

    def tick(self):
        started = self.clock()
        self.calls = []
        last = self.store.latest()
        cycle = {"contract": CONTRACT, "started_at_utc": started.isoformat(),
                 "synthetic_only": self.config.get("synthetic_only") is True,
                 "soc": None, "sources": {}, "errors": []}
        if last:
            for key in ("history", "history_start_utc", "history_end_utc", "solution_sha256",
                        "strategy", "archive"):
                if key in last:
                    cycle[key] = last[key]

        def attempt(label, operation):
            try:
                value = operation()
                cycle["sources"][label] = {"object_sha256": self.store.object(value)}
                return value
            except (ForecastError, ValueError, KeyError, TypeError):
                cycle["errors"].append(label + "_unavailable_or_invalid")
                return None

        state = attempt("evcc_state", self.snapshot)
        if state is not None:
            try:
                cycle["soc"] = self.sample_soc(state)
            except ForecastError:
                cycle["errors"].append("successful_uncached_soc_read_missing")
        for usage in ("pv", "grid"):
            def power(usage=usage):
                name = self.config[usage + "_name"]
                config = self.meter_config(name)
                return {"metadata": config, "basis": "unconfirmed",
                        "values": self.get("evcc", "/api/config/devices/meter/" + name + "/status")}
            attempt(usage + "_meter", power)
        for entity in HA_ENTITIES:
            attempt(entity, lambda entity=entity: self.get("ha", "/api/states/" + entity))

        # Closed history and original solution/archive need only one poll per
        # quarter. Keep their references on the intervening minute samples.
        if not last or quarter(started) != quarter(stamp(last["started_at_utc"])):
            history = attempt("closed_history", lambda: self.history(
                last, version=state.get("version") if state else None))
            if history:
                cycle.update(history)
            solution = attempt("eos_original", lambda: self.get(
                "eos", "/v1/energy-management/optimization/solution/GENETIC"))
            if solution is not None:
                cycle["solution_sha256"] = self.store.object(solution)
                cycle.pop("strategy", None)
                try:
                    projected = economics.project(solution)
                    cycle["strategy"] = {"start_utc": projected["start_utc"],
                        "interval_seconds": projected["interval_seconds"],
                        "control_slots": projected["control_slots"],
                        "original_15m_flows": projected["interval_seconds"] == 900}
                except economics.ComparisonError:
                    cycle["errors"].append("original_strategy_contract_invalid")
            cycle["archive"] = self.archive()
        cycle["completed_at_utc"] = self.clock().isoformat()
        cycle["requests"] = self.calls
        self.store.append(cycle)
        return cycle


def bounded_read(path, limit):
    if path.is_symlink() or path.parent.is_symlink():
        raise CaptureError("archive_source_symlink")
    before = path.stat()
    if not path.is_file() or before.st_size > limit:
        raise CaptureError("archive_source_not_regular_or_oversized")
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise CaptureError("archive_source_changed_during_read")
    if len(raw) != before.st_size or len(raw) > limit:
        raise CaptureError("archive_source_read_incomplete")
    return raw
