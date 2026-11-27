"""Explicitly started passive recorder and offline quality/export commands."""

import argparse
import json
import os
import tempfile
import time
from datetime import timedelta
from pathlib import Path

from .energy_data import as_actuals
from .energy_data import canonical as energy_canonical
from .passive_capture import Collector, utcnow
from .passive_quality import cadence_gaps, monitor, prepare_window, soc_points
from .passive_store import CaptureError, Store
from .plan_actual import stamp
from .storage import atomic_json


def export(store, config, days, now):
    start = stamp(store.setting("reference_start_utc"))
    end = start+timedelta(days=days)
    if now < end:
        raise CaptureError("reference_period_not_completed")
    prepared = prepare_window(store, config, start, end, now)
    destination = store.root / ("window-" + str(days) + "d")
    destination.mkdir(mode=0o700, exist_ok=True)
    atomic_json(destination / "prepared.json", prepared)
    if cadence_gaps(soc_points(store.cycles(minimal=True), end), start, end):
        raise CaptureError("successful_soc_sampling_gap_over_60_seconds")
    # Deliberately retain the existing strict export gate. A failed export is
    # an inspectable prepared audit, never a provisional accepted Actuals file.
    actuals = as_actuals(prepared)
    atomic_json(destination / "actuals.json", actuals)
    return destination


def export_originals(store):
    """Materialize exact producer bytes for replay_worker.snapshot, not a new ZIP."""
    archive = next((c["archive"] for c in reversed(store.cycles(minimal=True))
                    if c.get("archive", {}).get("archives")), None)
    if archive is None:
        raise CaptureError("original_request_response_claim_archive_missing")
    import hashlib

    identity = hashlib.sha256(energy_canonical(archive)).hexdigest()
    destination = store.root / "original-archives" / identity
    (destination / "genetic-evidence").mkdir(mode=0o700, parents=True, exist_ok=True)
    files = dict(archive["originals"])
    for item in archive["archives"]:
        files["solution-"+item["version"]+".json"] = item["solution_sha256"]
        files["genetic-evidence/"+item["version"]+".zip"] = item["archive_sha256"]
    for name, digest in files.items():
        raw = store.read_object(digest)
        target = destination / name
        if target.exists():
            if target.read_bytes() != raw:
                raise CaptureError("original_export_conflict")
            continue
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            # Publish only complete bytes; a crash cannot leave a partial
            # original at its final name or replace an existing original.
            os.link(temporary, target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    # This is the local copy's IPC lock, not a manufactured production artifact.
    (destination / "sync.lock").touch(exist_ok=True)
    return destination


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="Private local JSON configuration")
    parser.add_argument("--output", required=True, help="Separate private capture directory")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--once", action="store_true")
    action.add_argument("--capture-seconds", type=int, help="Bounded manual run; no scheduler install")
    action.add_argument("--status", action="store_true", help="Offline; no source requests")
    action.add_argument("--export-days", type=int, choices=[1, 7], help="Existing strict PR30 export")
    action.add_argument("--export-originals", action="store_true", help="Exact existing producer files")
    args = parser.parse_args(argv)
    store = None
    try:
        config = json.loads(Path(args.config).read_bytes())
        if args.capture_seconds is not None and not 1 <= args.capture_seconds <= 8*86400:
            raise CaptureError("capture_duration_out_of_bounds")
        store = Store(args.output)
        offline = bool(args.status or args.export_days or args.export_originals)
        with store.writer(purpose="export" if offline else "capture"):
            if offline:
                if store.setting("reference_start_utc") is None:
                    raise CaptureError("capture_session_not_initialized")
                store.bind("configuration", {k: v for k, v in config.items()
                    if k not in ("ha_token_file", "evcc_token_file")})
            else:
                collector = Collector(config, store)
            if args.export_originals:
                export_originals(store)
            elif args.export_days:
                export(store, config, args.export_days, utcnow())
            elif not args.status:
                deadline = time.monotonic() + (args.capture_seconds or 0)
                due = time.monotonic()
                first = True
                while True:
                    if not first and time.monotonic() >= deadline:
                        break
                    first = False
                    collector.tick()
                    report = monitor(store, config, utcnow())
                    atomic_json(store.root / "quality.json", report)
                    if args.once or time.monotonic() >= deadline:
                        break
                    due += config.get("period_seconds", 30)
                    # No catch-up storm and no invented samples after suspension.
                    if due < time.monotonic():
                        due = time.monotonic()
                    time.sleep(min(max(0, due-time.monotonic()), max(0, deadline-time.monotonic())))
            report = monitor(store, config, utcnow())
            atomic_json(store.root / "quality.json", report)
            print(json.dumps({k: report[k] for k in ("status", "cycles", "stages")}))
            return 0 if report["status"] == "COLLECTING" else 2
    except KeyboardInterrupt:
        print("Passive capture stopped; committed originals preserved.")
        return 130
    except (CaptureError, OSError, ValueError, KeyError, TypeError):
        print("Passive capture/export blocked; inspect the private quality report or configuration.")
        return 2
    finally:
        if store is not None:
            store.close()


if __name__ == "__main__":
    raise SystemExit(main())
