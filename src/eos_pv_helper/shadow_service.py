"""Continuous gateway: GET originals, shared preparation, durable jobs; no solver/POST."""

import argparse
import copy
import hashlib
import json
import math
import signal
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

from . import economics
from .app import request_json
from .energy_data import canonical, observations_from_evcc, prepare, validate_mapping
from .inputs import interval_averages, raw_series, retail_prices
from .passive_capture import Collector, quarter
from .passive_quality import observations, soc_points
from .passive_store import Store
from .plan_actual import stamp
from .shadow_state import Queue, State
from .storage import atomic_json


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("finite_shadow_number_required")
    return value


def validate(config):
    if config.get("schema_version") != 1:
        raise ValueError("shadow_configuration_version")
    if config.get("interval_seconds") != 900:
        raise ValueError("shadow_requires_900_seconds")
    options = config["optimization"]
    for key, low, high in (("generations", 10, 1000), ("individuals", 10, 1000),
                           ("horizon_hours", 1, 48), ("forecast_max_age_seconds", 30, 3600)):
        if type(options[key]) is not int or not low <= options[key] <= high:
            raise ValueError("shadow_optimizer_options_invalid")
    for key in ("terminal_eur_kwh", "forecast_change_fraction"):
        if number(options[key]) < 0:
            raise ValueError("shadow_negative_option")
    if config["economics"]["fixed_import_eur_kwh"] != .32:
        raise ValueError("scenario_A_requires_0_32_EUR_kWh")
    if config.get("pv_proxy_efficiency") is not None and not 0 < number(config["pv_proxy_efficiency"]) <= 1:
        raise ValueError("shadow_proxy_efficiency_invalid")
    if config.get("forecast_pv_basis") not in ("dc", "ac_proxy"):
        raise ValueError("shadow_forecast_boundary_required")
    for value in config["economics"].get("wear_eur_kwh", []):
        if number(value) < 0:
            raise ValueError("negative_shadow_wear")
    amounts = [config['economics'].get('feed_in_eur_kwh'),
               *config['economics'].get('fixed_fees_eur_day', {}).values(),
               *config.get('decision', {}).values()]
    if any(v is not None and number(v)<0 for v in amounts):
        raise ValueError('invalid_shadow_economic_assumption')
    if type(config.get('allow_cached_initial_soc', False)) is not bool:
        raise ValueError('explicit_initial_soc_policy_required')
    if type(options.get('seed')) is not int or not 0<=options['seed']<2**32:
        raise ValueError('explicit_reproducible_seed_required')


def model_data(model, start, soc, pv, load, price, feed, controls):
    return {"start_utc": start.isoformat(), "interval_seconds": 900,
        "control_slots": len(load), "battery": {**model["battery"], "initial_soc_percentage": soc},
        "inverter": model["inverter"], "series": {"pv_forecast_wh": pv, "total_load": load,
            "electricity_price_per_wh": price, "feed_in_tariff_per_wh": feed}, "controls": controls}


class Service:
    def __init__(self, config, root, *, http=request_json, clock=lambda: datetime.now(UTC)):
        validate(config)
        self.config, self.root, self.http, self.clock = config, Path(root), http, clock
        self.capture = Store(self.root/'capture')
        self.collector = Collector(config["capture"], self.capture, http=http, clock=clock)
        self.state, self.queue = State(self.root/'state'), Queue(self.root/'queue')
        # Secret paths are credentials, never part of the durable/public descriptor.
        descriptor = copy.deepcopy(config)
        descriptor["capture"] = {k:v for k,v in descriptor["capture"].items() if 'token' not in k}
        self.state.store.bind("shadow_configuration", descriptor)
        self.errors = []
        self.mapping = None
        if config.get("energy_mapping_file"):
            self.mapping = json.loads(Path(config["energy_mapping_file"]).read_bytes())
            validate_mapping(self.mapping)
            if self.mapping.get("interval_seconds") != 900 or self.mapping.get("site_balance_tolerance_wh") != 12.5:
                raise ValueError("strict_quarter_mapping_required")
            self.state.store.bind("energy_mapping", self.mapping)
            self.state.store.bind("mapping_sha_for_report", digest(self.mapping))
        if self.state.get("started_at") is None:
            with self.state.db:
                self.state.set("started_at", clock().isoformat())

    def close(self):
        for store in (self.capture, self.state.store, self.queue.store):
            store.close()

    def original(self, cycle, name):
        ref = cycle.get("sources", {}).get(name)
        return json.loads(self.capture.read_object(ref["object_sha256"])) if ref else None

    def bootstrap(self, cycle):
        if self.state.get("virtual") is not None:
            return
        original = self.original(cycle, "eos_original")
        if original is None:
            return
        data = economics.project(original)
        sample = cycle.get("soc")
        quality = []
        if sample is None:
            if not self.config.get("allow_cached_initial_soc"):
                self.errors.append("initial_fresh_soc_missing_capture_AB_continues")
                return
            snapshot = self.original(cycle, "evcc_state") or {}
            device = next((r for r in snapshot.get("battery", {}).get("devices", [])
                           if r.get("name") == self.config["capture"]["battery_name"]), None)
            if device is None:
                return
            sample = {"percent": number(device["soc"])}
            quality.append("initial_soc_cached_provisional_not_a_fresh_observation")
        quality.append("virtual_initial_value_not_a_future_real_soc_measurement")
        if not data['battery']['min_soc_percentage'] <= number(sample['percent']) <= data['battery']['max_soc_percentage']:
            raise ValueError('observed_initial_soc_outside_declared_model_limits')
        model = {"battery": {**data["battery"], "levelized_cost_of_storage_kwh": 0},
                 "inverter": data["inverter"], "source_sha256": cycle["solution_sha256"],
                 "physical_calibration": "NOT_COMPARABLE"}
        # Standing virtual fallback is committed before any affected interval.
        # Two quarters of lead allow the isolated optimizer to finish before start.
        start = quarter(self.clock())+timedelta(minutes=30)
        self.state.initialize(start, sample["percent"], model, quality)

    def forecasts(self, cycle):
        snapshot = self.original(cycle, "evcc_state")
        prices = retail_prices(snapshot)
        origin = self.config["capture"]["eos_url"].rstrip('/')
        series, originals = {}, {"prices": prices}
        for name, key in (("pv", "pvforecast_ac_power"), ("load", "loadforecast_power_w")):
            # Fixed read-only route. No refresh endpoint, PUT, optimizer POST, or fallback forecast.
            value = self.http(origin+'/v1/prediction/series?'+urlencode(
                {"key": key, "processing": "raw", "dropna": "false"}), method="GET", uncached=True, timeout=5)
            originals[name] = value
            series[name] = {t.isoformat(): v for t,v in raw_series(value).items()}
        observed = self.clock().isoformat()
        # Preserve first receipt time separately from the original future support points.
        value = {"observed_at": observed, "pv": series["pv"], "load": series["load"],
                 "price": prices["data"], "originals": originals}
        sha = self.state.store.object(value)
        with self.state.db:
            self.state.db.execute("INSERT OR IGNORE INTO forecasts VALUES (?,?)", (observed, sha))
        return value

    def import_facts(self, cycle):
        refs = cycle.get("history")
        if not refs:
            return
        energy, tariffs = [json.loads(self.capture.read_object(refs[k])) for k in ("energy", "tariffs")]
        records = observations_from_evcc(energy, tariffs, received_at=cycle["completed_at_utc"])
        times = sorted({r["start"] for r in records if r["entity_id"] == self.config["grid_import_entity"]})
        for raw_start in times:
            start = stamp(raw_start)
            if start < stamp(self.state.get("started_at")) or start+timedelta(seconds=900) > self.clock():
                continue
            selected = {r["entity_id"]: r for r in records if stamp(r["start"]) == start}
            if any(stamp(selected[key]['end']) != start+timedelta(seconds=900)
                   for key in (self.config['grid_import_entity'], self.config['grid_export_entity']) if key in selected):
                raise ValueError('actual_grid_interval_is_not_original_900_seconds')
            grid = number(selected[self.config["grid_import_entity"]]["value"])*1000
            exported = selected.get(self.config["grid_export_entity"])
            price = selected.get("evcc:tariff:grid")
            if number(grid)<0 or (exported and number(exported['value'])<0):
                raise ValueError('negative_actual_grid_energy')
            if price:
                number(price['value'])
            fact = {"start_utc": start.isoformat(), "end_utc": (start+timedelta(seconds=900)).isoformat(),
                    "grid_import_wh": grid, "grid_export_wh": exported["value"]*1000 if exported else None,
                    "price_eur_kwh": price["value"] if price else None,
                    "source_quality": "derived_evcc_interval_integral_not_metered_bill", "prepared": None}
            if self.mapping:
                obs = observations(self.capture, self.capture.cycles(minimal=True, since=(start-timedelta(seconds=60)).isoformat()), start,
                                   start+timedelta(seconds=900))
                feed = self.config['economics'].get('feed_in_eur_kwh')
                if feed is not None:
                    obs.append({'entity_id':'configured.feed_in_tariff', 'start':start.isoformat(),
                        'end':fact['end_utc'], 'value':feed, 'unit':'EUR/kWh',
                        'original':{'kind':'operator_contract_not_meter_reading'}})
                prepared = prepare(obs, self.mapping, start.isoformat(), fact["end_utc"],
                                   as_of=self.clock().isoformat())
                fact["prepared"] = prepared["rows"][0]
            self.state.fact(start.isoformat(), fact)

    def forecast_slice(self, value, start, count):
        out = {}
        required = {start+timedelta(seconds=900*i) for i in range(count)}
        if not required.issubset({stamp(k) for k in value['price']}):
            raise ValueError("original_forecast_or_prices_incomplete_no_padding")
        for key in ("pv", "load"):
            out[key] = interval_averages({stamp(k):v for k,v in value[key].items()}, start, count, 900)
        out["price"] = interval_averages({stamp(k): r["elecprice_marketprice_wh"]
            for k,r in value["price"].items()}, start, count, 900)
        if any(v is None for a in out.values() for v in a):
            raise ValueError("original_forecast_or_prices_incomplete")
        if any(number(v)<0 for key in ('pv','load') for v in out[key]):
            raise ValueError('negative_original_power_forecast')
        efficiency = self.config.get("pv_proxy_efficiency") if self.config["forecast_pv_basis"] == "ac_proxy" else 1
        if efficiency is None:
            raise ValueError("forecast_DC_boundary_or_explicit_proxy_missing")
        return {"pv": [number(v)*.25/efficiency for v in out["pv"]],
                "load": [number(v)*.25 for v in out["load"]], "price": out["price"]}

    def controls(self, start):
        plan = next(self.queue.plans(start), None)
        if plan:
            job, request, response, i = plan
            return ({k:[response["original"][k][i]] for k in ("ac_charge", "dc_charge", "discharge_allowed")},
                    job["id"], request, i)
        return {"ac_charge":[0], "dc_charge":[1], "discharge_allowed":[1]}, "standing_virtual_self_consumption_fallback", None, 0

    def runtime_inputs(self, forecast, start, count):
        """Recover only the unused past native prefix from receipt-time originals."""
        midnight=start.replace(hour=0,minute=0,second=0,microsecond=0)
        total=int((start-midnight).total_seconds()/900)+count
        merged=copy.deepcopy(forecast)
        sources=[digest(forecast)]
        try:
            return self.forecast_slice(merged,midnight,total),sources
        except ValueError:
            pass
        for sha, in self.state.db.execute('SELECT sha FROM forecasts WHERE observed<=? AND observed>=? ORDER BY observed DESC',
                (forecast['observed_at'],(midnight-timedelta(days=2)).isoformat())):
            archived=json.loads(self.state.store.read_object(sha))
            used=False
            for key in ('pv','load','price'):
                for at,value in archived[key].items():
                    if (midnight-timedelta(hours=1)<=stamp(at)<start and value is not None
                            and merged[key].get(at) is None):
                        merged[key][at]=value
                        used=True
            if used:
                sources.append(sha)
                try:
                    return self.forecast_slice(merged,midnight,total),sources
                except ValueError:
                    pass
        raise ValueError('original_midnight_prefix_not_yet_captured_no_reconstruction')

    def projection(self, target):
        v = self.state.get("virtual")
        soc, cursor = v["soc"], stamp(v["cursor"])
        if cursor == target:
            return soc
        if not cursor < target <= cursor+timedelta(days=1):
            raise ValueError("virtual_backlog_exceeds_projection_budget")
        pv, load, prices, cutoffs = [], [], [], []
        controls = {k:[] for k in ("ac_charge", "dc_charge", "discharge_allowed")}
        position = cursor
        while position < target:
            row = self.state.db.execute("SELECT sha FROM forecasts WHERE observed<=? ORDER BY observed DESC LIMIT 1",
                                        (position.isoformat(),)).fetchone()
            if row is None:
                raise ValueError("no_ex_ante_forecast_for_unclosed_interval")
            observed = json.loads(self.state.store.read_object(row[0]))
            part = self.forecast_slice(observed, position, 1)
            chosen, _, _, _ = self.controls(position)
            for key in controls:
                controls[key].extend(chosen[key])
            pv.extend(part["pv"])
            load.extend(part["load"])
            prices.extend(part["price"])
            cutoffs.append(position.isoformat())
            position += timedelta(seconds=900)
        feed = self.config["economics"].get("feed_in_eur_kwh")
        if feed is None:
            raise ValueError("export_contract_missing")
        data = model_data(self.state.get("model"), cursor, soc, pv, load, prices, [feed/1000]*len(pv), controls)
        # Immutable numeric request plus cutoffs; receipt-time originals are in
        # forecasts. No actual future flow is read and this never changes virtual.
        ident = self.queue.enqueue("projection", {"kind":"step", "start_utc":cursor.isoformat(),
             "data":data, "forecast_cutoffs":cutoffs, "reference_soc":None}, self.clock())
        job = self.queue.get(ident)
        if job["status"] != "succeeded":
            raise ValueError("virtual_projection_pending")
        return self.queue.response(job)["simulation"]["end_soc_percent"]

    def plan(self, forecast):
        v = self.state.get("virtual")
        if v is None:
            return
        now = self.clock()
        start = max(stamp(v["cursor"]), quarter(now)+timedelta(seconds=900))
        if start <= now+timedelta(seconds=210):
            start += timedelta(seconds=900)
        if (now-stamp(forecast["observed_at"])).total_seconds() > self.config["optimization"]["forecast_max_age_seconds"]:
            raise ValueError("forecast_stale")
        options = self.config["optimization"]
        count = 0
        for i in range(options['horizon_hours']*4):
            try:
                self.forecast_slice(forecast,start+timedelta(seconds=900*i),1)
                count += 1
            except ValueError:
                break
        count = count//4*4  # Native configuration has whole-hour horizons, slots remain 900 s.
        if count<4:
            raise ValueError('less_than_one_original_forecast_hour_available')
        arrays = self.forecast_slice(forecast, start, count)
        # Stable publications do not restart optimization every capture tick.
        signature = {"start": start.isoformat(), "prices": arrays["price"],
                     "pv": arrays["pv"], "load": arrays["load"]}
        previous = self.state.get("last_publication")
        changed = previous is None or previous["start"] != signature["start"] or previous["prices"] != signature["prices"]
        if previous and not changed:
            for key in ("pv", "load"):
                delta = sum(abs(a-b) for a,b in zip(signature[key], previous[key], strict=True))
                changed |= delta > max(50, sum(abs(a) for a in previous[key])*options["forecast_change_fraction"])
        if not changed:
            return
        controls = {"ac_charge":[0]*count, "dc_charge":[1]*count, "discharge_allowed":[1]*count}
        model = self.state.get("model")
        feed = self.config["economics"].get("feed_in_eur_kwh")
        if feed is None:
            raise ValueError("export_contract_missing_no_implicit_zero")
        data = model_data(model, start, self.projection(start), arrays["pv"], arrays["load"], arrays["price"],
                          [feed/1000]*count, controls)
        midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
        prefix_count = int((start-midnight).total_seconds()/900)
        runtime,prefix_sources = self.runtime_inputs(forecast,start,count)
        # The pinned native API consumes midnight-relative input, then trims to
        # the real start. Missing original prefix points are never zero-padded.
        runtime_series = {"pv_forecast_wh":runtime["pv"], "total_load":runtime["load"],
            "electricity_price_per_wh":runtime["price"], "feed_in_tariff_per_wh":[feed/1000]*(prefix_count+count)}
        request = {"kind":"optimize", "start_utc":start.isoformat(), "observed_at":forecast["observed_at"],
                   "forecast_sha256":digest(forecast), "data":data, "options": options,
                   "forecast_power_resampling":"bounded_original_power_support_max_3600s_not_actual_measurements",
                   "runtime_prefix_original_sha256s":prefix_sources,
                   "runtime_series":runtime_series}
        self.queue.enqueue("optimize", request, now)
        with self.state.db:
            self.state.set("last_publication", signature)

    def advance(self):
        v = self.state.get("virtual")
        if v is None:
            return
        start = stamp(v["cursor"])
        fact = next((r for r in self.state.rows("facts") if r["start_utc"] == v["cursor"]), None)
        if fact is None or fact["prepared"] is None:
            return
        measured = fact["prepared"]
        if measured.get("load_wh") is None or measured.get("base_pv_wh") is None or fact["price_eur_kwh"] is None:
            return
        pv = measured["quality"].get("base_pv_wh", {}).get("pv_inverter_input_dc_wh")
        quality = []
        if pv is None:
            if self.config.get("pv_proxy_efficiency") is None:
                self.errors.append("actual_DC_missing_explicit_proxy_required_for_provisional_C")
                return
            pv = measured["base_pv_wh"]/self.config["pv_proxy_efficiency"]
            quality.append("AC_to_DC_proxy_not_independent_DC_measurement")
        controls, plan_id, request, index = self.controls(start)
        if request:
            expected_pv = request["data"]["series"]["pv_forecast_wh"][index]
            expected_load = request["data"]["series"]["total_load"][index]
        else:
            quality.append("predeclared_virtual_fallback_not_optimized")
            expected_pv, expected_load = None, None
        model = self.state.get("model")
        feed = self.config["economics"].get("feed_in_eur_kwh")
        if feed is None:
            return
        data = model_data(model, start, v["soc"], [pv], [measured["load_wh"]],
                          [fact["price_eur_kwh"]/1000], [feed/1000], controls)
        job_request = {"kind":"step", "start_utc":start.isoformat(), "data":data,
                       "reference_soc":measured.get("soc_start_percent"), "fact_sha":digest(fact),
                       "plan_id":plan_id, "virtual_opening_soc":v["soc"]}
        ident = self.queue.enqueue("step", job_request, self.clock())
        job = self.queue.get(ident)
        if job["status"] != "succeeded":
            return
        response = self.queue.response(job)
        calibration = {"strict_status":"NOT_COMPARABLE",
                       "reasons":["independent_operating_mode_and_DC_calibration_evidence_required"]}
        reference = response.get("reference")
        if reference and measured.get("soc_end_percent") is not None:
            calibration.update(soc_delta_pp=reference["end_soc_percent"]-measured["soc_end_percent"],
                               scope="separate_real_start_reference_not_virtual_reset")
        if reference:
            calibration['grid_import_delta_wh']=reference['slots'][0]['grid_import_wh']-fact['grid_import_wh']
        row = {"start_utc":start.isoformat(), "end_utc":fact["end_utc"], "fact_sha":digest(fact),
               "plan_id":plan_id, "job_id":ident, "quality":quality,
               "simulation":response["simulation"], "calibration":calibration,
               "forecast_errors":{"pv_wh":pv-expected_pv if expected_pv is not None else None,
                                  "load_wh":measured["load_wh"]-expected_load if expected_load is not None else None}}
        self.state.settle(start.isoformat(), v["soc"], row)

    def calibration(self):
        """Watch existing PR31 strict exports; never manufacture device evidence."""
        directory = self.config.get("strict_calibration_directory")
        if not directory:
            return


        path = Path(directory)
        paths = [path] if (path/'original.zip').is_file() else sorted(p for p in path.iterdir() if p.is_dir())[-32:]
        for path in paths:
            self.calibration_directory(path)

    def calibration_directory(self, path):
        import base64

        from .passive_capture import bounded_read

        actuals = json.loads(bounded_read(path/'actuals.json', 2_000_000))
        conditions = json.loads(bounded_read(path/'conditions.json', 100_000))
        proof = bounded_read(path/'physical-evidence.json', 1_000_000)
        if hashlib.sha256(proof).hexdigest() != conditions.get("evidence_sha256"):
            raise ValueError("physical_evidence_hash_mismatch")
        archive = bounded_read(path/'original.zip', 3_000_000)
        end = max(r["end_utc"] for r in actuals["energy"])
        if stamp(end)>self.clock():
            raise ValueError("calibration_window_not_completed")
        self.queue.enqueue("calibrate", {"kind":"calibrate", "start_utc":min(r["start_utc"] for r in actuals["energy"]),
            "as_of":end, "archive":base64.b64encode(archive).decode(), "actuals":actuals,
            "conditions":conditions}, self.clock())

    def tick(self):
        self.errors = []
        cycle = self.collector.tick()
        for label, action in (("bootstrap", lambda:self.bootstrap(cycle)),
                              ("actuals", lambda:self.import_facts(cycle)), ("settle", self.advance),
                              ("calibration", self.calibration)):
            try:
                action()
            except (ValueError, KeyError, TypeError, OSError):
                self.errors.append(label+"_unavailable_or_invalid")
        try:
            self.plan(self.forecasts(cycle))
        except (ValueError, KeyError, TypeError, OSError):
            self.errors.append("original_forecast_or_local_plan_unavailable")
        with self.state.db:
            self.state.set("heartbeat", self.clock().isoformat())
            self.state.set("errors", self.errors)
            self.state.set('source_failures', [{k:r[k] for k in ('service','path','reason','http_status') if k in r}
                for r in cycle.get('requests', []) if r.get('status')=='failed'])
            v = self.state.get("virtual")
            begin = max(stamp(v["start"]), self.clock()-timedelta(days=7)) if v else self.clock()
            points = soc_points(self.capture.cycles(minimal=True, since=(begin-timedelta(seconds=60)).isoformat()), self.clock())
            times = [stamp(p["at_utc"]) for p in points if begin<=stamp(p["at_utc"])<=self.clock()]
            gaps = [(b-a).total_seconds() for a,b in zip([begin]+times, times+[self.clock()])]
            self.state.set("capture_quality", {"verified_device_observations":len(times),
                 "max_observation_gap_seconds":max(gaps) if len(times)>=2 and begin<self.clock() else None})
        from .shadow_report import publish, report

        result = report(self.state, self.queue, self.config, self.clock())
        atomic_json(self.root/'report.json', result)
        publish(self.root, result)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--data", required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    service = Service(json.loads(Path(args.config).read_bytes()), args.data)
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        with service.capture.writer():
            while not stopped:
                due = time.monotonic()+30
                try:
                    service.tick()
                except (ValueError, OSError):
                    atomic_json(service.root/'service-error.json', {
                        "status":"DEGRADED", "at_utc":datetime.now(UTC).isoformat(),
                        "reason":"capture_or_persistence_failed_no_fabricated_intervals"})
                if args.once:
                    break
                while not stopped and time.monotonic()<due:
                    time.sleep(min(1, max(0,due-time.monotonic())))
    finally:
        service.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
