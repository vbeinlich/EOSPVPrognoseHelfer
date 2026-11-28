"""Explicitly authorised local GENETIC in a network-disabled disposable worker."""

import json
import os
import subprocess
import sys

import pytest
from test_economics import saved

pytest.importorskip('akkudoktoreos.optimization.genetic.genetic')

from eos_pv_helper import economics  # noqa: E402
from eos_pv_helper.plan_actual import stamp  # noqa: E402


@pytest.mark.genetic_execution
@pytest.mark.parametrize('hours,empty_residual',[(1,False),(24,False),(1,True)])
def test_isolated_original_900_GENETIC_and_native_replay(tmp_path, hours, empty_residual):
    original = saved(count=hours*4, seconds=900)
    request = {'kind':'optimize', 'start_utc':original['start_solution_datetime'],
        'data':economics.project(original),
        'options':{'seed':42, 'individuals':10, 'generations':10, 'terminal_eur_kwh':.32}}
    if empty_residual:
        request['data']['series']['total_load']=[0]*4
        request['data']['inverter'].update(ac_to_dc_efficiency=.95,dc_to_ac_efficiency=.92)
    else:
        request['data']['series']['total_load']=[100+i*10 for i in range(hours*4)]
    # Explicit synthetic midnight prefix required by the reviewed native API.
    request['runtime_series'] = {k: [values[0]]*48+values for k, values in request['data']['series'].items()}
    env = {**os.environ, 'EOS_DIR':str(tmp_path), 'EOS_CONFIG_DIR':str(tmp_path), 'HOME':str(tmp_path)}
    run = subprocess.run([sys.executable,'-B','-m','eos_pv_helper.shadow_native','--compute','--timeout','60'],
        input=json.dumps(request).encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=70, env=env, cwd=tmp_path)
    assert run.returncode == 0, run.stderr.decode()[-5000:]
    result = json.loads(run.stdout)
    assert result['native_replay_verified'] is True
    assert result['original']['terminal_value']['mode']==('FIXED' if empty_residual else 'AUTO')
    assert result['original']['interval_seconds'] == 900
    assert len(result['original']['ac_charge']) == hours*4
    assert result['optimizer'] == 'local_native_GENETIC_no_HTTP'
    assert stamp(result['original']['start_solution_datetime']) == stamp(request['start_utc'])


def test_native_step_keeps_virtual_and_real_start_reference_separate(tmp_path):
    original = saved(count=1, seconds=900)
    original['discharge_allowed'] = [1]
    request = {'kind':'step','start_utc':original['start_solution_datetime'],
               'data':economics.project(original), 'reference_soc':80}
    env = {**os.environ, 'EOS_DIR':str(tmp_path), 'EOS_CONFIG_DIR':str(tmp_path), 'HOME':str(tmp_path)}
    run = subprocess.run([sys.executable,'-B','-m','eos_pv_helper.shadow_native','--compute','--timeout','60'],
        input=json.dumps(request).encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=70, env=env, cwd=tmp_path)
    assert run.returncode == 0, run.stderr.decode()[-2000:]
    result = json.loads(run.stdout)
    assert result['simulation']['end_soc_percent'] == pytest.approx(40-250/13000*100)
    assert result['reference']['end_soc_percent'] == pytest.approx(80-250/13000*100)
