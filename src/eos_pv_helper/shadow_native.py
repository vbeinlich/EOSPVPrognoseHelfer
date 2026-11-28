"""Only worker-side native EOS calls. No HTTP transport or device integration."""

import argparse
import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from . import economics_native as native
from .energy_data import canonical
from .shadow_state import Queue


def verify_local_response(data, original, terminal_eur_kwh):
    """Bind direct native calls; historical archive admission is unchanged.

    Native AUTO curves can legitimately saturate below full battery capacity.
    Their evaluation stays in the pinned native class, never an invented tail.
    """
    from akkudoktoreos.optimization.genetic.genetic import TerminalValueCurve

    from . import economics
    from .plan_actual import stamp

    terminal_file = Path(__import__('inspect').getfile(TerminalValueCurve))
    if __import__('hashlib').sha256(terminal_file.read_bytes().replace(b'\r\n',b'\n')).hexdigest() != '44d9b4e8b3bb4faf8e660b646134e6233768e5e946fd4443d62eece1516e1a45':
        raise ValueError('unreviewed_native_terminal_curve')
    count = data['control_slots']
    if stamp(original['start_solution_datetime']) != stamp(data['start_utc']) or original['interval_seconds']!=900:
        raise ValueError('native_response_time_binding_failed')
    params=original['parameters']
    if params['ems']['price_per_wh_battery'] != terminal_eur_kwh/1000:
        raise ValueError('native_terminal_scalar_binding_failed')
    for key,values in data['series'].items():
        actual=params['ems'][key][:count]
        if len(actual)!=len(values) or any(not math.isclose(a,b,abs_tol=1e-9) for a,b in zip(actual,values)):
            raise ValueError('native_response_input_binding_failed')
    for source,target in (('pv_battery','battery'),('inverter','inverter')):
        for key,value in data[target].items():
            if params[source].get(key)!=value:
                raise ValueError('native_response_model_binding_failed')
    controls={key:original[key] for key in ('ac_charge','dc_charge','discharge_allowed')}
    if any(len(v)!=count or any(not 0<=economics.number(x)<=1 for x in v) for v in controls.values()):
        raise ValueError('native_control_contract_invalid')
    replay=native.simulate({**data,'controls':controls},baseline=False,load_scale=1)
    for key,alias in economics.RESULT.items():
        expected=economics.field(original['result'],key,alias)
        if len(expected)!=count or any(not math.isclose(a,b,rel_tol=1e-9,abs_tol=1e-5)
                                      for a,b in zip(replay['result'][key],expected)):
            raise ValueError('native_response_flow_replay_failed')
    for key,alias in economics.TOTALS.items():
        if not math.isclose(replay['result'][key],economics.field(original['result'],key,alias),abs_tol=1e-5):
            raise ValueError('native_response_total_replay_failed')
    terminal=original['terminal_value']
    if terminal['mode']=='AUTO' and terminal['curve'] is not None:
        credit=TerminalValueCurve.model_validate(terminal['curve']).value(replay['end_usable_ac_wh'])
    elif (terminal['mode']=='FIXED' and terminal['curve'] is None
          and terminal.get('reason','').startswith('AUTO could not derive a curve:')):
        credit=replay['end_usable_ac_wh']*terminal_eur_kwh/1000
    else:
        raise ValueError('unexpected_native_terminal_mode')
    if (not math.isclose(replay['end_usable_ac_wh'],terminal['battery_energy_wh'],abs_tol=1e-5)
            or not math.isclose(credit,terminal['credited_euro'],abs_tol=1e-5)):
        raise ValueError('native_response_end_value_replay_failed')
    return replay


def isolated():
    # Deployment uses network_mode:none. Refuse an accidentally LAN-connected worker.
    if sys.platform != "linux" or set(p.name for p in Path('/sys/class/net').iterdir()) != {"lo"}:
        raise ValueError("shadow_worker_requires_network_none")


def compute(request):
    isolated()
    import akkudoktoreos

    native.fingerprint(Path(akkudoktoreos.__path__[0]))
    # Upstream discovers its source version with a read-only local git probe.
    # Complete trusted import-time discovery before the compute audit policy;
    # the container has no network throughout, including these imports.
    __import__('akkudoktoreos.core.version')
    from .replay_worker_job import deny_external_actions

    sys.addaudithook(deny_external_actions)
    if request["kind"] == "calibrate":
        import base64

        from . import ems_shadow, historical
        from .doctor import snapshot_acceptance
        from .plan_actual import Actuals, stamp

        raw = base64.b64decode(request["archive"], validate=True)
        manifest, files = historical.unpack(raw)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'original.zip'
            path.write_bytes(raw)
            evidence, status = snapshot_acceptance(path, now=stamp(request["as_of"]))
        if status or not evidence.get("input_binding_complete"):
            return {"kind":"calibrate", "status":"NOT_COMPARABLE", "reasons":["original_archive_rejected"]}
        actuals = Actuals(canonical(request["actuals"]))
        result = ems_shadow.evaluate(files['solution-'+manifest['event_version']+'.json'],
            {"admission":"committed_original_archive"}, actuals, request["conditions"],
            as_of=stamp(request["as_of"]))
        return {"kind":"calibrate", "result":result, "status":result["status"],
                "actuals_sha256":actuals.sha, "conditions":request["conditions"]}
    data = request["data"]
    if data["interval_seconds"] != 900 or data["start_utc"] != request["start_utc"]:
        raise ValueError("shadow_native_grid_invalid")
    if request["kind"] == "step":
        run = native.simulate(data, baseline=False, load_scale=1)
        reference = None
        if request.get("reference_soc") is not None:
            import copy

            calibrated = copy.deepcopy(data)
            calibrated["battery"]["initial_soc_percentage"] = request["reference_soc"]
            reference = native.simulate(calibrated, baseline=True, load_scale=1)
        return {"kind": "step", "simulation": run, "reference": reference}
    if request["kind"] != "optimize":
        raise ValueError("shadow_native_job_kind_invalid")
    from akkudoktoreos.core.coreabc import get_config, get_ems, singletons_init
    from akkudoktoreos.optimization.genetic.genetic import GeneticOptimization
    from akkudoktoreos.optimization.genetic.geneticparams import GeneticOptimizationParameters
    from akkudoktoreos.utils.datetimeutil import to_datetime

    settings = get_config(init={"with_init_settings": True, "with_env_settings": False,
        "with_dotenv_settings": False, "with_file_settings": False, "with_file_secret_settings": False})
    hours = data["control_slots"] / 4
    options = request["options"]
    settings.merge_settings_from_dict({
        "general": {"timezone_override": "UTC"}, "ems": {"mode": "DISABLED"},
        "adapter": {"provider": None}, "prediction": {"hours": int(hours)},
        "devices": {"batteries": {}, "inverters": {}},
        "optimization": {"algorithm": "GENETIC", "genetic": {
            "interval_sec": 900, "horizon_hours": int(hours), "tail_horizon_hours": 0,
            "individuals": options["individuals"], "generations": options["generations"], "workers": 1,
            "terminal_value_mode": "AUTO",
            "terminal_value_euro_per_kwh": options["terminal_eur_kwh"]}}})
    singletons_init()
    get_ems().set_start_datetime(to_datetime(request["start_utc"], in_timezone="UTC"))
    parameters = GeneticOptimizationParameters.model_validate({
        "ev": None,
        "forecast_interval_seconds": 900, "start_solution_datetime": request["start_utc"],
        "ems": {**request["runtime_series"], "price_per_wh_battery": options['terminal_eur_kwh']/1000},
        "pv_battery": {"device_id": "shadow-battery", **data["battery"]},
        "inverter": {"device_id": "shadow-inverter", "battery_id": "shadow-battery", **data["inverter"]}})
    result = GeneticOptimization(fixed_seed=options["seed"]).optimize_ems(
        parameters, ngen=options["generations"], individuals=options["individuals"])
    original = result.model_dump(mode="json")
    if original["interval_seconds"] != 900:
        raise ValueError("native_optimizer_grid_mismatch")
    try:
        replay=verify_local_response(data,original,options['terminal_eur_kwh'])
    except (ValueError,KeyError,TypeError) as exc:
        return {'kind':'optimize','original':original,'native_replay_verified':False,
                'reason':'native_response_binding_or_replay_rejected',
                'validation_code':str(exc) if isinstance(exc,ValueError) else type(exc).__name__}
    return {"kind": "optimize", "original": original,
            "engine": replay["engine"], "native_replay_verified": True,
            "optimizer": "local_native_GENETIC_no_HTTP"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue")
    parser.add_argument("--compute", action="store_true")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args(argv)
    isolated()
    if not 5 <= args.timeout <= 900:
        return 2
    if args.compute:
        import resource
        from contextlib import redirect_stdout

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_CPU, (args.timeout, args.timeout))
        resource.setrlimit(resource.RLIMIT_FSIZE, (64_000_000, 64_000_000))
        request = json.loads(sys.stdin.buffer.read(8_000_001))
        with redirect_stdout(sys.stderr):
            result = compute(request)
        print(json.dumps(result, allow_nan=False))
        return 0
    queue = Queue(args.queue)
    stopped = False
    health_at = 0

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        while not stopped:
            job = queue.claim(datetime.now(UTC), args.timeout + 30)
            if job and job['kind'] == 'optimize':
                from .plan_actual import stamp

                if stamp(job['start']) <= datetime.now(UTC):
                    queue.expire(job, datetime.now(UTC))
                    job = None
            if job:
                response = None
                diagnostic = None
                with tempfile.TemporaryDirectory(prefix="ems-shadow-") as temporary:
                    env = {**os.environ, "EOS_DIR": temporary, "EOS_CONFIG_DIR": temporary,
                           "HOME": temporary, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
                    try:
                        run = subprocess.run([sys.executable, "-B", "-m", "eos_pv_helper.shadow_native", "--compute",
                                              "--timeout", str(args.timeout)],
                            input=canonical(queue.request(job)), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, cwd=temporary, env=env, timeout=args.timeout)
                        if run.returncode == 0:
                            response = json.loads(run.stdout)
                        else:
                            diagnostic = {"code":"native_nonzero_exit", "returncode":run.returncode,
                                          "private_stderr":run.stderr[-64000:].decode(errors='replace')}
                    except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
                        diagnostic = {"code":"native_timeout_or_invalid_response", "type":type(exc).__name__}
                queue.finish(job, datetime.now(UTC), response, diagnostic)
            from .storage import atomic_json

            if time.monotonic()-health_at>=30:
                atomic_json(Path(args.queue)/'worker-health.json', {"at_utc":datetime.now(UTC).isoformat()})
                health_at = time.monotonic()
            if args.once:
                break
            if not job:
                time.sleep(2)
    finally:
        queue.store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
