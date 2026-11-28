"""Offline capture completeness; admission still belongs to the existing EMS gate."""

import hashlib
import json
from datetime import timedelta
from pathlib import Path

from .energy_data import as_actuals, canonical, observations_from_evcc, prepare, validate_mapping
from .passive_store import CaptureError
from .plan_actual import Actuals, stamp


def soc_points(cycles, end):
    result = {}
    for cycle in cycles:
        sample = cycle.get("soc") or {}
        if (sample.get("freshness_verified") is True
                and sample.get("timestamp_kind") == "successful_uncached_device_read_lower_bound"):
            at = stamp(sample["source_timestamp"])
            proof = sample["freshness_evidence"]
            completed = stamp(proof["read_completed_at_utc"])
            if (not stamp(proof["read_started_at_utc"]) == at <= completed
                    or not 0 <= (completed-at).total_seconds() <= 15
                    or sample["percent"] != proof["live_soc_percent"]):
                raise CaptureError("capture_soc_proof_inconsistent")
            if at <= end:
                result[at] = {"at_utc": at.isoformat(), "percent": sample["percent"],
                              "observed_by_utc": completed.isoformat()}
    return [v for _, v in sorted(result.items())]


def observations(store, cycles, start, end):
    """One structural projection into PR30, not an alternative energy engine."""
    seen, result, seen_history = set(), [], set()
    for cycle in cycles:
        refs = cycle.get("history")
        if not refs or tuple(sorted(refs.items())) in seen_history:
            continue
        seen_history.add(tuple(sorted(refs.items())))
        energy, tariffs = [json.loads(store.read_object(refs[k])) for k in ("energy", "tariffs")]
        rows = observations_from_evcc(energy, tariffs, received_at=cycle["completed_at_utc"])
        for row in rows:
            if not start <= stamp(row["start"]) < stamp(row["end"]) <= end:
                continue
            # Identical repeated history GETs do not relabel an interval's first
            # arrival. Changed originals retain separate arrival/revision records.
            identity = canonical({k: v for k, v in row.items() if k != "received_at"})
            if identity not in seen:
                seen.add(identity)
                result.append(row)
    for point in soc_points(cycles, end):
        if stamp(point["at_utc"]) >= start-timedelta(seconds=60):
            result.append({"entity_id": "capture:verified_soc", "at": point["at_utc"],
                           "value": point["percent"], "unit": "%",
                           "observed_by_utc": point["observed_by_utc"],
                           "timestamp_kind": "successful_uncached_device_read_lower_bound"})
    return result


def prepare_window(store, config, start, end, now):
    path = config.get("energy_mapping_file")
    if not path:
        raise CaptureError("confirmed_energy_mapping_missing")
    mapping = json.loads(Path(path).read_bytes())
    validate_mapping(mapping)
    if mapping.get("interval_seconds") != 900:
        raise CaptureError("prospective_mapping_requires_original_15min_intervals")
    # This collector never accepts a configurable relaxation of the legacy gate.
    if mapping.get("site_balance_tolerance_wh", 50) != 12.5:
        raise CaptureError("prospective_quarter_balance_tolerance_must_be_12_5_Wh")
    if (mapping.get("data_kind", "measured") == "synthetic") != bool(config.get("synthetic_only")):
        raise CaptureError("capture_mapping_data_kind_mismatch")
    return prepare(observations(store, store.cycles(minimal=True), start, end), mapping,
                   start.isoformat(), end.isoformat(), as_of=now.isoformat())


def cadence_gaps(points, start, end):
    selected = [p for p in points
                if start-timedelta(seconds=60) <= stamp(p["at_utc"]) <= end]
    return [{"start_utc": a["at_utc"], "end_utc": b.get("observed_by_utc", b["at_utc"]),
             "seconds": (stamp(b.get("observed_by_utc", b["at_utc"]))-stamp(a["at_utc"])).total_seconds()}
            for a, b in zip(selected, selected[1:])
            if (stamp(b.get("observed_by_utc", b["at_utc"]))-stamp(a["at_utc"])).total_seconds() > 60]


def monitor(store, config, now):
    cycles = store.cycles(minimal=True)
    start = stamp(store.setting("reference_start_utc"))
    latest = cycles[-1] if cycles else {}
    latest_sample = next((r["soc"] for r in reversed(cycles) if r.get("soc")), None)
    age = (now-stamp(latest_sample["source_timestamp"])).total_seconds() if latest_sample else None
    recent = latest_sample is not None and 0 <= age <= 60
    heartbeat = ((now-stamp(latest["completed_at_utc"])).total_seconds() if latest else None)
    reasons = []
    if not recent:
        reasons.append("successful_uncached_soc_read_missing_or_stale")
    if heartbeat is None or not 0 <= heartbeat <= 60:
        reasons.append("capture_heartbeat_missing_or_stale")
    if latest.get("strategy", {}).get("interval_seconds") != 900:
        reasons.append("original_15min_strategy_missing_no_upsampling")
    if not any(c.get("strategy") and stamp(c["strategy"]["start_utc"]) == start
               and c["strategy"]["control_slots"]*c["strategy"]["interval_seconds"] >= 86400
               for c in cycles):
        reasons.append("original_strategy_for_reference_start_missing")
    if latest.get("archive", {}).get("status") != "captured_unvalidated":
        reasons.append("original_request_response_claim_archive_missing")
    else:
        reasons.append("original_request_claim_binding_needs_existing_offline_validator")
    if not config.get("energy_mapping_file"):
        reasons.append("confirmed_AC_DC_mapping_missing")
    # These state fields are saved as observations/configuration, never promoted
    # to independent device mode/limits readback by their names or HTTP receipt.
    reasons.append("actual_mode_reserve_and_limits_readback_not_independently_confirmed")
    result = {"contract": "eos-pv-helper/passive-quality-v1", "checked_at_utc": now.isoformat(),
        "reference_start_utc": start.isoformat(), "read_only": True,
        "synthetic_only": bool(config.get("synthetic_only")), "cycles": len(cycles),
        "heartbeat_age_seconds": heartbeat, "verified_soc_age_seconds": age,
        "technical_soc_sampling_verified": bool(recent and heartbeat is not None and 0 <= heartbeat <= 60),
        "observed_unchanged_values_are_new_reads_only_with_successful_getter_proof": True,
        "reasons": reasons, "windows": {}, "stages": {
            "1_interfaces": "BLOCKED" if reasons else "PASS",
            "2_capture_technical": "PASS" if not reasons and not latest.get("errors")
                and recent and heartbeat is not None and 0 <= heartbeat <= 60
                else "BLOCKED",
            "3_real_24h": "PENDING", "4_real_7d": "PENDING", "5_ABC": "NOT_RUN"}}
    current = store.latest() or {}
    result["source_read_failures"] = [{k: r[k] for k in ("service", "path", "reason", "http_status")
                                       if k in r} for r in current.get("requests", [])
                                      if r.get("status") == "failed"]
    for days in (1, 7):
        end = start+timedelta(days=days)
        points = soc_points(cycles, min(now, end))
        actuals = Actuals(canonical({"schema_version": 1, "energy_kind": "measured_interval_wh",
            "origin": {"kind": "operator_meter_export",
                       "source_artifact_sha256": hashlib.sha256(canonical(points)).hexdigest()},
            "energy": [], "tariffs": [], "soc": points}), now=now)
        hour_boundaries = [start+timedelta(hours=i) for i in range(days*24+1)]
        quarter_boundaries = [start+timedelta(minutes=15*i) for i in range(days*96+1)]
        missing = [t.isoformat() for t in hour_boundaries
                   if t > now or actuals.soc_at(t)[0] is None]
        missing_quarters = [t.isoformat() for t in quarter_boundaries
                            if t > now or actuals.soc_at(t)[0] is None]
        gaps = cadence_gaps(points, start, min(now, end))
        window = {"start_utc": start.isoformat(), "end_utc": end.isoformat(),
            "status": "PENDING" if now < end else "NOT_COMPARABLE",
            "verified_soc_points": len(points), "required_hour_boundaries": len(hour_boundaries),
            "fresh_hour_boundaries": len(hour_boundaries)-len(missing),
            "required_quarter_boundaries": len(quarter_boundaries),
            "fresh_quarter_boundaries": len(quarter_boundaries)-len(missing_quarters),
            "missing_hour_boundaries_utc": missing, "soc_gaps_over_60_seconds": gaps,
            "historical_acceptance_passed": False, "realized_savings_eur": None}
        closed = min(now, end)
        closed = closed.replace(minute=closed.minute//15*15, second=0, microsecond=0)
        if closed > start:
            rows = observations(store, cycles, start, closed)
            coverage = {}
            for row in rows:
                if "start" in row and row.get("value") is not None:
                    coverage.setdefault(row["entity_id"], set()).add((row["start"], row["end"]))
            window["closed_original_interval_coverage"] = {
                "expected_quarters": int((closed-start).total_seconds()/900),
                "original_intervals_by_source": {k: len(v) for k,v in coverage.items()},
                "meter_basis_confirmed": False}
            if config.get("energy_mapping_file"):
                try:
                    partial = prepare_window(store, config, start, closed, now)
                    window["closed_shared_preparation_audit"] = partial["audit"]
                except (ValueError, OSError, KeyError, TypeError):
                    window["closed_shared_preparation_error"] = "mapping_or_original_data_invalid"
        if now >= end and config.get("energy_mapping_file"):
            try:
                prepared = prepare_window(store, config, start, end, now)
                window["shared_preparation_audit"] = prepared["audit"]
                # Only the existing strict adapter can release a measured export.
                as_actuals(prepared)
                window["strict_preparation_passed"] = True
            except (ValueError, OSError, KeyError, TypeError):
                window["strict_preparation_passed"] = False
        result["windows"][str(days)] = window
        if now >= end:
            result["stages"]["3_real_24h" if days == 1 else "4_real_7d"] = "NOT_COMPARABLE"
    result["status"] = "BLOCKED" if reasons else "COLLECTING"
    return result
