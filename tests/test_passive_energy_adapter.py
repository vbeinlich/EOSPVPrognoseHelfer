"""Analytic synthetic inputs for the shared adapter, not household fixtures."""

import copy
from datetime import timedelta

import pytest
from test_energy_data import START, at, fixture

from eos_pv_helper.energy_data import (
    EnergyDataError,
    as_actuals,
    canonical,
    observations_from_evcc,
    prepare,
    validate_mapping,
)
from eos_pv_helper.plan_actual import Actuals


def test_evcc_original_intervals_cost_and_tariff_bucket_are_preserved_without_price_aggregation():
    row = {"start": START.isoformat(), "end": (START+timedelta(minutes=15)).isoformat(),
           "energy": .25, "returnEnergy": .1, "cost": .1, "socTemp": 50}
    energy = [{"group": "grid", "title": "grid", "data": [row]}]
    tariffs = [{"start": START.isoformat(), "grid": .4}]
    original = copy.deepcopy((energy, tariffs))
    result = observations_from_evcc(energy, tariffs, received_at=at(1))
    assert (energy, tariffs) == original
    by_id = {r["entity_id"]: r for r in result}
    assert by_id["evcc:grid:grid:energy"]["value"] == .25
    assert by_id["evcc:grid:grid:energy"]["unit"] == "kWh"
    assert by_id["evcc:tariff:grid"]["value"] == .4
    assert by_id["evcc:tariff:grid"]["end"] == row["end"]
    assert by_id["evcc:tariff:grid"]["interval_end_basis"].startswith("evcc_0.318.1")
    assert all("at" not in r for r in result)  # socTemp never becomes a point observation.
    assert by_id["evcc:grid:grid:cost"]["upstream_derivation"].endswith("not_bill")


def test_measured_dc_pv_input_survives_ac_balance_export_without_inverting_ac_measurements():
    records, config = fixture(1)
    config.update(data_kind="measured", inverter_ac_to_dc_efficiency=.95,
                  inverter_dc_to_ac_efficiency=.9)
    source = config["metrics"]["base_pv_wh"]["sources"][0]
    source.update(basis="dc_bus", measurement_point="pv_inverter_input_dc")
    for row in records:
        if row["entity_id"] == "grid_import_wh" and row["at"] == at(1):
            row["value"] = 10910  # 910 grid + 100 DC * .9 = 1,000 Wh site.
    data = prepare(records, config, at(), at(1), as_of=at(1))
    assert data["audit"]["status"] == "passed"
    exported = as_actuals(data)
    assert exported["origin"]["pv_dc_basis"] == "inverter_input_dc"
    assert exported["energy"][0]["pv_dc_wh"] == pytest.approx(100)
    assert exported["energy"][0]["pv_wh"] == pytest.approx(90)


def test_ac_only_pv_never_produces_native_dc_input_even_with_known_efficiencies():
    records, config = fixture(1)
    config.update(data_kind="measured", inverter_ac_to_dc_efficiency=.95,
                  inverter_dc_to_ac_efficiency=.9)
    data = prepare(records, config, at(), at(1), as_of=at(1))
    exported = as_actuals(data)
    assert exported["origin"]["pv_dc_basis"] == "not_measured"
    assert "pv_dc_wh" not in exported["energy"][0]


def test_invalid_dc_point_declaration_fails_before_measurements_can_be_admitted():
    records, config = fixture(1)
    config["metrics"]["base_pv_wh"]["sources"][0]["measurement_point"] = "pv_inverter_input_dc"
    with pytest.raises(EnergyDataError, match="measured inverter DC"):
        validate_mapping(config)


def test_original_evcc_integrals_keep_upstream_derivation_in_shared_preparation():
    records, config = fixture(1)
    records = [r for r in records if r["entity_id"] != "house_wh"]
    records.append({"entity_id": "house_wh", "start": at(), "end": at(1),
                    "value": 300, "unit": "Wh"})
    config["metrics"]["house_wh"]["sources"][0].update(
        kind="interval", derivation="derived_evcc_interval_integral")
    data = prepare(records, config, at(), at(1), as_of=at(1))
    assert data["rows"][0]["quality"]["house_wh"]["status"] == "derived_evcc_interval_integral"
    assert data["rows"][0]["load_wh"] == 1000


def test_a_getter_straddling_boundary_is_never_used_as_a_past_soc_point():
    before = START-timedelta(seconds=30)
    raw = {"schema_version": 1, "energy_kind": "measured_interval_wh", "energy": [], "tariffs": [],
        "origin": {"kind": "operator_meter_export", "source_artifact_sha256": "a"*64},
        "soc": [{"at_utc": before.isoformat(), "percent": 12},
                {"at_utc": (START-timedelta(seconds=1)).isoformat(), "percent": 13,
                 "observed_by_utc": (START+timedelta(seconds=2)).isoformat()}]}
    reader = Actuals(canonical(raw), now=START+timedelta(hours=1))
    assert reader.soc_at(START)[0] == 12  # Later successful response is still in the future.
    assert reader.soc_at(START+timedelta(seconds=3))[0] == 13
    assert reader.soc_at(START+timedelta(seconds=3))[1]["age_seconds"] == 4


def test_shared_adapter_and_actuals_export_preserve_bounded_soc_observation():
    records, config = fixture(1)
    config["data_kind"] = "measured"
    records = [r for r in records if r["entity_id"] != "soc"]
    records.extend([
        {"entity_id": "soc", "at": at(seconds=-30), "observed_by_utc": at(seconds=-28),
         "unit": "%", "value": 10},
        {"entity_id": "soc", "at": at(seconds=-1), "observed_by_utc": at(seconds=2),
         "unit": "%", "value": 11},
        {"entity_id": "soc", "at": at(1, seconds=-30), "observed_by_utc": at(1, seconds=-27),
         "unit": "%", "value": 10}])
    prepared = prepare(records, config, at(), at(1), as_of=at(1))
    assert prepared["rows"][0]["soc_start_percent"] == 10
    exported = as_actuals(prepared)
    assert exported["soc"][0]["observed_by_utc"] == at(seconds=-28)
    reader = Actuals(canonical(exported), now=START+timedelta(hours=1))
    assert reader.soc_at(START)[0] == 10


def test_worst_case_soc_age_stays_strict_even_if_read_completed_later():
    raw = {"schema_version": 1, "energy_kind": "measured_interval_wh", "energy": [], "tariffs": [],
        "origin": {"kind": "operator_meter_export", "source_artifact_sha256": "a"*64},
        "soc": [{"at_utc": (START-timedelta(seconds=61)).isoformat(), "percent": 10,
                 "observed_by_utc": (START-timedelta(seconds=50)).isoformat()}]}
    assert Actuals(canonical(raw), now=START).soc_at(START)[0] is None
