"""Accounting/report projection only. Physics stays in native EOS; no steering."""

import json
import os
import tempfile
from datetime import timedelta
from zoneinfo import ZoneInfo

from .plan_actual import stamp


def fee(at, amount):
    if amount is None:
        return None
    zone = ZoneInfo("Europe/Berlin")
    day = at.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    seconds = ((day+timedelta(days=1)).astimezone(ZoneInfo("UTC"))-
               day.astimezone(ZoneInfo("UTC"))).total_seconds()
    return amount*900/seconds


def account(fact, economics, imported=None, exported=None):
    imported = fact["grid_import_wh"] if imported is None else imported
    exported = fact["grid_export_wh"] if exported is None else exported
    feed = economics.get("feed_in_eur_kwh")
    price = fact["price_eur_kwh"]
    if exported is None or (exported and feed is None):
        return {"A":None, "B":None}
    revenue = exported*(feed or 0)/1000
    return {"A": imported*.32/1000-revenue,
            "B": imported*price/1000-revenue if price is not None else None}


def report(state, queue, config, now):
    facts = state.rows("facts")
    ledger = {r["start_utc"]:r for r in state.rows("ledger")}
    economics = config["economics"]
    series = []
    for fact in facts:
        costs = account(fact, economics)
        row = ledger.get(fact["start_utc"])
        simulation = row["simulation"]["slots"][0] if row else None
        costs["C"] = account(fact, economics, simulation["grid_import_wh"], simulation["grid_export_wh"])["B"] if simulation else None
        price = fact['price_eur_kwh']
        imports = {'A':fact['grid_import_wh']*.32/1000,
                   'B':fact['grid_import_wh']*price/1000 if price is not None else None,
                   'C':simulation['grid_import_wh']*price/1000 if simulation and price is not None else None}
        measured = fact.get("prepared") or {}
        series.append({"start_utc":fact["start_utc"], "end_utc":fact["end_utc"], "energy_cost_eur":costs,
            "import_cost_eur":imports,
            "real_soc":measured.get("soc_end_percent"), "virtual_soc":simulation["soc_end_percent"] if simulation else None,
            "real_import_wh":fact["grid_import_wh"], "real_export_wh":fact["grid_export_wh"],
            "virtual_import_wh":simulation["grid_import_wh"] if simulation else None,
            "virtual_export_wh":simulation["grid_export_wh"] if simulation else None,
            "losses_C_wh":simulation["losses_wh"] if simulation else None,
            "real_discharge_dc_proxy_wh":measured.get("battery_discharge_wh"),
            "virtual_discharge_dc_wh":simulation["battery_discharge_dc_wh"] if simulation else None,
            "forecast_errors":row["forecast_errors"] if row else None,
            "reference_soc_error_pp":row["calibration"].get("soc_delta_pp") if row else None,
            "reference_grid_delta_wh":row['calibration'].get('grid_import_delta_wh') if row else None,
            "measurement_status":measured.get('status','NOT_PREPARED'),
            "measurement_issues":measured.get('issues',[]),
            "site_balance_error_wh":measured.get('site_balance_error_wh'),
            "quality":"PROVISIONAL" if row else "C_PENDING",
            "fallback":bool(row and row["plan_id"].startswith("standing_")),
            "calibration":row["calibration"]["strict_status"] if row else "NOT_COMPARABLE"})
    zone = ZoneInfo("Europe/Berlin")
    today = now.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    closed_end=now.replace(minute=now.minute//15*15,second=0,microsecond=0)
    beginnings = {"today":today, "yesterday":today-timedelta(days=1),
                  "7d":closed_end-timedelta(days=7), "30d":closed_end-timedelta(days=30),
                  "all":stamp(state.get("started_at"))}
    windows = {}
    for name, start in beginnings.items():
        end = today if name == "yesterday" else closed_end if name in ('7d','30d') else now
        selected = [r for r in series if stamp(r["start_utc"])>=start and stamp(r["end_utc"])<=end]
        totals, full, covered = {}, {}, {}
        fees = economics.get("fixed_fees_eur_day", {})
        for key in ("A", "B", "C"):
            values = [r["energy_cost_eur"][key] for r in selected]
            known = [v for v in values if v is not None]
            covered[key] = len(known)
            totals[key] = sum(known) if known else None
            rate = fees.get("A" if key == "A" else "B")
            full[key] = totals[key]+sum(fee(stamp(r["start_utc"]), rate) for r in selected) if known and len(known)==len(selected) and rate is not None else None
        paired = [r for r in selected if all(r["energy_cost_eur"][k] is not None for k in ("A", "B", "C"))]
        saving = sum(r["energy_cost_eur"]["B"]-r["energy_cost_eur"]["C"] for r in paired) if paired else None
        denominator = sum(r["energy_cost_eur"]["B"] for r in paired)
        comparisons = {}
        for a,b in (('A','B'), ('A','C'), ('B','C')):
            common = [r for r in selected if r['energy_cost_eur'][a] is not None and r['energy_cost_eur'][b] is not None]
            delta = sum(r['energy_cost_eur'][a]-r['energy_cost_eur'][b] for r in common) if common else None
            base = sum(r['energy_cost_eur'][a] for r in common)
            left_fee, right_fee = fees.get('A' if a=='A' else 'B'), fees.get('A' if b=='A' else 'B')
            comparisons[a+'-'+b] = {'paired_intervals':len(common), 'energy_eur':delta,
                'energy_percent':100*delta/base if delta is not None and base>0 else None,
                'including_fixed_fees_eur':delta+sum(fee(stamp(r['start_utc']),left_fee-right_fee) for r in common)
                     if delta is not None and left_fee is not None and right_fee is not None else None}
        wear = {}
        model = state.get("model")
        for rate in economics.get("wear_eur_kwh", []):
            real = [r["real_discharge_dc_proxy_wh"] for r in paired]
            virtual = [r["virtual_discharge_dc_wh"] for r in paired]
            wear[str(rate)] = None if not real or any(v is None for v in real) or model is None else (
                saving+(sum(real)/model["inverter"]["dc_to_ac_efficiency"]-sum(virtual))*rate/1000)
        terminal = None
        if paired and model:
            first, last = paired[0], paired[-1]
            first_fact = next(f for f in facts if f["start_utc"] == first["start_utc"])
            real_start = (first_fact.get("prepared") or {}).get("soc_start_percent")
            if real_start is not None and last["real_soc"] is not None:
                virtual_start = ledger[first["start_utc"]]["simulation"]["slots"][0]["soc_start_percent"]
                capacity = model["battery"]["capacity_wh"]
                factor = model["battery"]["discharging_efficiency"]*model["inverter"]["dc_to_ac_efficiency"]
                def usable(soc):
                    low,high = model['battery']['min_soc_percentage'],model['battery']['max_soc_percentage']
                    return max(0,min(soc,high)-low)/100*capacity*factor
                delta = usable(last['virtual_soc'])-usable(virtual_start)-usable(last['real_soc'])+usable(real_start)
                terminal = delta/1000*config["optimization"]["terminal_eur_kwh"]
        errors = [abs(r["reference_soc_error_pp"]) for r in selected if r["reference_soc_error_pp"] is not None]
        forecast_errors = {key:[abs(r["forecast_errors"][key]) for r in selected
                          if r["forecast_errors"] and r["forecast_errors"].get(key) is not None]
                           for key in ("pv_wh", "load_wh")}
        first_expected = max(start.astimezone(ZoneInfo("UTC")), stamp(state.get("started_at")))
        rounded = first_expected.replace(minute=first_expected.minute//15*15, second=0, microsecond=0)
        if rounded<first_expected:
            rounded += timedelta(seconds=900)
        last_expected = end.astimezone(ZoneInfo("UTC")).replace(minute=end.minute//15*15, second=0, microsecond=0)
        expected = max(0, int((last_expected-rounded).total_seconds()/900))
        full = {k:v if covered[k] == expected else None for k,v in full.items()}
        reference_rows=[r for r in selected if r['reference_grid_delta_wh'] is not None]
        delta=sum(r['reference_grid_delta_wh'] for r in reference_rows) if reference_rows else None
        measured_import=sum(r['real_import_wh'] for r in reference_rows)
        import_totals,import_covered={},{}
        for key in ('A','B','C'):
            values=[r['import_cost_eur'][key] for r in selected if r['import_cost_eur'][key] is not None]
            import_totals[key]=sum(values) if values else None
            import_covered[key]=len(values)
        windows[name] = {"start_utc":start.astimezone(ZoneInfo("UTC")).isoformat(), "end_utc":end.astimezone(ZoneInfo("UTC")).isoformat(), "actual_intervals":len(selected),
            "measurement_incomplete_or_failed_intervals":sum(r['measurement_status']!='complete' or bool(r['measurement_issues']) for r in selected),
            "site_balance_failed_intervals":sum(r['site_balance_error_wh'] is not None and abs(r['site_balance_error_wh'])>12.5 for r in selected),
            "measurement_issue_codes":sorted({issue for r in selected for issue in r['measurement_issues']}),
            "import_cost_eur":import_totals, "import_cost_covered_intervals":import_covered,
            "reference_grid_delta_kwh":delta/1000 if delta is not None else None,
            "reference_grid_delta_percent":100*delta/measured_import if delta is not None and measured_import>0 else None,
            "reference_grid_compared_intervals":len(reference_rows),
            "expected_intervals":expected, "missing_actual_intervals":max(0,expected-len(selected)),
            "cost_covered_intervals":covered, "energy_cost_scope":"known_subtotals_missing_intervals_not_zero",
            "paired_intervals":len(paired), "energy_cost_eur":totals, "cost_with_fixed_fees_eur":full,
            "B_minus_C_energy_eur":saving, "saving_percent":100*saving/denominator if saving is not None and denominator>0 else None,
            "terminal_difference_credit_eur":terminal,
            "B_minus_C_with_terminal_eur":saving+terminal if saving is not None and terminal is not None else None,
            "wear_sensitivity_eur":wear, "wear_basis":"model_DC_proxy_for_real_discharge_not_measured_wear",
            "reference_soc_MAE_pp":sum(errors)/len(errors) if errors else None,
            "forecast_MAE_Wh":{key:sum(values)/len(values) if values else None for key,values in forecast_errors.items()},
            "comparisons":comparisons,
            "fallback_intervals":sum(r["fallback"] for r in selected), "status":("PARTIAL" if any(n<expected for n in covered.values()) else "PROVISIONAL") if selected else "NO_DATA"}
    jobs = queue.db.execute("SELECT status,COUNT(*) FROM jobs GROUP BY status").fetchall()
    job_counts=dict(jobs)
    worker_age=None
    try:
        worker=json.loads((queue.store.root/'worker-health.json').read_bytes())
        worker_age=(now-stamp(worker['at_utc'])).total_seconds()
    except (OSError,ValueError,KeyError,TypeError):
        pass
    worker_fresh=worker_age is not None and 0<=worker_age<=240
    last = queue.db.execute("SELECT MAX(completed) FROM jobs WHERE kind='optimize' AND status='succeeded'").fetchone()[0]
    from .ems_shadow import model_parameters

    receipts = []
    for job_id, in queue.db.execute("SELECT id FROM jobs WHERE kind='calibrate' AND status='succeeded'"):
        receipt = queue.response(queue.get(job_id))
        result = receipt.get("result", {})
        if (receipt.get("status") == "COMPARABLE" and model
                and result.get("model_parameters_sha256") == model_parameters(model)
                and receipt.get("conditions", {}).get("measurement_mapping_sha256") == state.store.setting("mapping_sha_for_report")):
            limits = config.get('decision', {})
            metrics = result.get('actual_input_reference', {}).get('summary', {})
            grid_error = metrics.get('grid_import_wh', {}).get('delta_percent')
            soc_error = metrics.get('soc_end_percent', {}).get('mae_percentage_points')
            if (grid_error is not None and soc_error is not None
                    and abs(grid_error) <= limits.get('model_max_grid_delta_percent', -1)
                    and soc_error <= limits.get('model_max_soc_MAE_pp', -1)):
                receipts.append(result)
    week_start = closed_end-timedelta(days=7)
    week = [r for r in series if stamp(r["start_utc"])>=week_start and stamp(r['end_utc'])<=closed_end]
    reasons = []
    if any(r['measurement_status']!='complete' or r['measurement_issues']
           or r['site_balance_error_wh'] is None or abs(r['site_balance_error_wh'])>12.5 for r in week):
        reasons.append('incomplete_or_invalid_measurement_intervals')
    if not worker_fresh:
        reasons.append('native_worker_heartbeat_missing_or_stale')
    if job_counts.get('retry',0):
        reasons.append('native_worker_retry_pending')
    if config['capture'].get('synthetic_only'):
        reasons.append('synthetic_sources_never_real_GO')
    if (len(week)<7*96 or any(not any(stamp(c["start_utc"])<=stamp(r["start_utc"]) and
                    stamp(r["end_utc"])<=stamp(c["end_utc"]) for c in receipts) for r in week)):
        reasons.append("strict_real_model_acceptance_for_full_week_missing")
    if any(r["fallback"] for r in week) or len(week)<7*96:
        reasons.append("seven_complete_optimized_days_required")
    if windows["7d"]["B_minus_C_with_terminal_eur"] is None or windows["7d"]["B_minus_C_with_terminal_eur"]<=0:
        reasons.append("positive_terminal_adjusted_saving_not_proven")
    if windows["7d"]["missing_actual_intervals"] or windows["7d"]["paired_intervals"]<7*96:
        reasons.append("complete_paired_coverage_required")
    observation_gap = state.get("capture_quality", {}).get("max_observation_gap_seconds")
    if observation_gap is None or observation_gap>60:
        reasons.append("minute_device_observation_completeness_missing")
    if state.get("errors"):
        reasons.append("active_service_errors")
    if any('AC_to_DC_proxy_not_independent_DC_measurement' in r.get('quality', []) for r in ledger.values()):
        reasons.append('live_DC_proxy_is_not_a_strict_measurement')
    budget = config.get('decision', {}).get('uncertainty_budget_eur')
    sensitivity = windows['7d']['wear_sensitivity_eur']
    terminal = windows['7d']['terminal_difference_credit_eur']
    if budget is None or not sensitivity or any(v is None for v in sensitivity.values()) or terminal is None:
        reasons.append('economic_model_uncertainty_not_quantified')
    elif min(sensitivity.values())+terminal-budget <= 0:
        reasons.append('saving_not_positive_after_wear_and_uncertainty')
    if not config.get("energy_mapping_file"):
        reasons.append("energy_mapping_missing_AB_capture_still_available")
    if any(economics.get("fixed_fees_eur_day", {}).get(k) is None for k in ('A','B')):
        reasons.append("tariff_fixed_fees_unconfirmed")
    if state.db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0]:
        reasons.append("late_revision_requires_separate_restatement_original_ledger_preserved")
    v = state.get("virtual")
    if v is None:
        reasons.append("virtual_initialization_pending")
    elif v["quality"]:
        reasons.extend(q for q in v["quality"] if 'cached' in q)
    return {"contract":"eos-pv-helper/continuous-shadow-v1", "checked_at_utc":now.isoformat(),
        "synthetic_only":bool(config['capture'].get('synthetic_only')),
        "started_at_utc":state.get("started_at"), "heartbeat":state.get("heartbeat"),
        "uptime_seconds":(now-stamp(state.get("started_at"))).total_seconds(),
        "virtual":v, "windows":windows, "series":series, "jobs":job_counts,
        "worker_heartbeat_age_seconds":worker_age,
        "last_successful_optimization":last, "errors":state.get("errors", []),
        "source_failures":state.get('source_failures', []),
        "status":"DEGRADED" if state.get("errors") or state.get('source_failures') or not worker_fresh or job_counts.get('retry',0) else "RUNNING_PROVISIONAL",
        "calibration_receipts":len(receipts), "capture_quality":state.get("capture_quality", {}),
        "decision":{"value":"NO_GO" if reasons else "GO_REVIEW_REQUIRED", "reasons":sorted(set(reasons)),
                    "criteria":["7+ full real days", "100% interval/SoC coverage", "unchanged strict real calibration PASS",
                                "no fallback or unexplained revisions", "positive terminal-adjusted saving including fees/uncertainty"]},
        "D":{"enabled":False,"reason":"perfect_future_bound_not_used_for_decisions"},
        "interpretation":"A_B_repriced_actual_flows_C_hypothetical_not_realized_savings",
        "private_data":True, "devices_commanded":False, "production_optimization_posts":False}


def publish(root, value):
    from . import dashboard, shadow_view

    original = dashboard.prepare(dashboard.collect_originals([]))
    original["continuous_shadow"] = value
    html = shadow_view.render(original)
    site = root/'site'
    site.mkdir(exist_ok=True)
    path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=site, delete=False) as handle:
            path = handle.name
            handle.write(html)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(path, site/'index.html')
    finally:
        if path and os.path.exists(path):
            os.unlink(path)
