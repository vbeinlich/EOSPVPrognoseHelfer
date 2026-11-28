"""Synthetic orchestration tests, never household data or real HTTP."""

import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_economics import saved

from eos_pv_helper import economics
from eos_pv_helper.shadow_report import fee, report
from eos_pv_helper.shadow_service import Service
from eos_pv_helper.shadow_state import Queue, State

START = datetime(2026, 10, 31, 23, 45, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[1]


def config():
    c = json.loads((ROOT/'deploy/shadow/config.example.json').read_bytes())
    c['capture'].update(evcc_url='http://127.0.0.1:7070', ha_url='http://127.0.0.1:8123', eos_url='http://127.0.0.1:8503')
    c['allow_cached_initial_soc'] = True
    c['capture']['synthetic_only'] = True
    c['pv_proxy_efficiency'] = .95
    c['economics']['feed_in_eur_kwh'] = .072
    c['economics']['fixed_fees_eur_day'] = {'A':.2, 'B':.3}
    return c


def model():
    d = economics.project(saved())
    return {'battery':d['battery'], 'inverter':d['inverter']}


def settled(start, soc):
    return {'start_utc':start.isoformat(), 'end_utc':(start+timedelta(seconds=900)).isoformat(),
            'simulation':{'end_soc_percent':soc}}


def test_restart_midnight_and_duplicate_settlement_never_reset_or_double_book(tmp_path):
    state = State(tmp_path/'state')
    state.initialize(START, 40, model(), [])
    assert state.settle(START.isoformat(), 40, settled(START, 39))
    state.store.close()
    state = State(tmp_path/'state')
    assert not state.initialize(START+timedelta(days=1), 95, model(), [])
    assert not state.settle(START.isoformat(), 40, settled(START, 80))
    next_start = START+timedelta(seconds=900)
    assert state.settle(next_start.isoformat(), 39, settled(next_start, 38))
    assert state.get('virtual')['soc'] == 38
    assert len(state.rows('ledger')) == 2
    state.store.close()


def test_queue_lease_recovery_and_stale_worker_cannot_commit(tmp_path):
    q = Queue(tmp_path/'queue')
    request = {'start_utc':START.isoformat(), 'kind':'step'}
    ident = q.enqueue('step', request, START)
    assert q.enqueue('step', request, START+timedelta(seconds=1)) == ident
    first = q.claim(START, 10)
    assert q.claim(START+timedelta(seconds=5)) is None
    recovered = q.claim(START+timedelta(seconds=11))
    assert recovered['attempts'] == 2
    assert not q.finish(first, START+timedelta(seconds=12), {'old':True})
    assert q.finish(recovered, START+timedelta(seconds=13), {'valid':True})
    assert q.response(q.get(ident)) == {'valid':True}
    assert q.db.execute('SELECT COUNT(*) FROM job_events').fetchone()[0] == 4
    q.store.close()


def test_retry_backoff_and_immutable_request(tmp_path):
    q = Queue(tmp_path/'queue')
    ident = q.enqueue('step', {'start_utc':START.isoformat()}, START)
    job = q.claim(START)
    q.finish(job, START)
    assert q.claim(START+timedelta(seconds=20)) is None
    again = q.claim(START+timedelta(seconds=61))
    assert again['request_sha'] == q.get(ident)['request_sha']
    assert again['attempts'] == 2
    q.store.close()


def test_pending_actuals_can_complete_but_sealed_history_is_not_replaced(tmp_path):
    s = State(tmp_path/'state')
    s.initialize(START, 40, model(), [])
    s.fact(START.isoformat(), {'price':None})
    s.fact(START.isoformat(), {'price':.3})
    assert s.rows('facts') == [{'price':.3}]
    s.settle(START.isoformat(), 40, settled(START, 39))
    s.fact(START.isoformat(), {'price':.4})
    assert s.rows('facts') == [{'price':.3}]
    assert s.db.execute('SELECT COUNT(*) FROM revisions').fetchone()[0] == 1
    assert s.store.db.execute('SELECT COUNT(*) FROM objects').fetchone()[0] == 3
    s.store.close()


def test_decisions_completed_after_interval_never_apply_retroactively(tmp_path):
    q = Queue(tmp_path/'queue')
    req = {'start_utc':START.isoformat(), 'data':{'control_slots':96}}
    q.enqueue('optimize', req, START-timedelta(seconds=60))
    job = q.claim(START-timedelta(seconds=60))
    q.finish(job, START+timedelta(seconds=1), {'original':{},'native_replay_verified':True})
    assert list(q.plans(START)) == []
    assert len(list(q.plans(START+timedelta(seconds=900)))) == 1
    q.store.close()


def test_projection_uses_only_ex_ante_forecast_and_does_not_mutate_virtual(tmp_path):
    now = [START+timedelta(seconds=60)]
    service = Service(config(), tmp_path/'service', clock=lambda:now[0])
    service.state.initialize(START, 40, model(), [])
    def frame(power, observed):
        return {'observed_at':observed.isoformat(), 'pv':{START.isoformat():0},
                'load':{START.isoformat():power}, 'price':{START.isoformat():{'elecprice_marketprice_wh':.0003}}}
    for original in (frame(1000, START-timedelta(seconds=1)), frame(9000, now[0])):
        sha = service.state.store.object(original)
        with service.state.db:
            service.state.db.execute('INSERT INTO forecasts VALUES (?,?)', (original['observed_at'], sha))
    with pytest.raises(ValueError, match='projection_pending'):
        service.projection(START+timedelta(seconds=900))
    job = service.queue.claim(now[0])
    request = service.queue.request(job)
    assert request['data']['series']['total_load'] == [250]
    service.queue.finish(job, now[0], {'simulation':{'end_soc_percent':39}})
    assert service.projection(START+timedelta(seconds=900)) == 39
    assert service.state.get('virtual')['soc'] == 40
    service.close()


def test_virtual_state_is_not_reinitialized_from_real_soc(tmp_path):
    service = Service(config(), tmp_path/'service', clock=lambda:START)
    service.state.initialize(START, 39, model(), [])
    service.bootstrap({'soc':{'percent':99}})
    assert service.state.get('virtual')['soc'] == 39
    service.close()


def test_forecast_prices_are_original_15_minute_retail_and_no_future_measurements(tmp_path):
    service = Service(config(), tmp_path/'service', clock=lambda:START)
    value = {'pv':{START.isoformat():1000}, 'load':{START.isoformat():2000},
             'price':{START.isoformat():{'elecprice_marketprice_wh':-.0001}}}
    arrays = service.forecast_slice(value, START, 1)
    assert arrays['price'] == [-.0001]  # No 3% / VAT on a final end-customer price.
    assert arrays['load'] == [500]
    assert arrays['pv'] == pytest.approx([250/.95])
    with pytest.raises(ValueError, match='incomplete'):
        service.forecast_slice(value, START, 2)
    service.close()


@pytest.mark.parametrize('date,slots', [('2026-03-29T00:00:00+01:00',92), ('2026-10-25T00:00:00+02:00',100)])
def test_fixed_daily_fees_are_not_overcharged_on_DST(date, slots):
    assert fee(datetime.fromisoformat(date), .3)*slots == pytest.approx(.3)


def test_empty_data_are_missing_not_zero_cost_or_GO(tmp_path):
    s, q = State(tmp_path/'state'), Queue(tmp_path/'queue')
    with s.db:
        s.set('started_at', START.isoformat())
        s.set('heartbeat', START.isoformat())
    result = report(s,q,config(),START+timedelta(days=1))
    assert result['decision']['value'] == 'NO_GO'
    assert result['windows']['all']['energy_cost_eur'] == {'A':None,'B':None,'C':None}
    assert result['windows']['all']['missing_actual_intervals'] == 96
    s.store.close()
    q.store.close()


def test_config_rejects_hourly_shadow_and_invalid_proxy(tmp_path):
    for key,value in [('interval_seconds',3600), ('pv_proxy_efficiency',0)]:
        c = copy.deepcopy(config())
        c[key] = value
        with pytest.raises(ValueError):
            Service(c, tmp_path/'invalid', clock=lambda:START)


def test_two_days_automatic_actual_steps_restart_and_replay_are_idempotent(tmp_path):
    now = [START]
    path = tmp_path/'service'
    service = Service(config(), path, clock=lambda:now[0])
    service.state.initialize(START, 40, model(), [])
    for i in range(192):
        start = START+timedelta(seconds=900*i)
        now[0] = start+timedelta(seconds=901)
        quality = {'base_pv_wh':{'pv_inverter_input_dc_wh':0}}
        fact = {'start_utc':start.isoformat(), 'end_utc':(start+timedelta(seconds=900)).isoformat(),
                'grid_import_wh':100, 'grid_export_wh':0, 'price_eur_kwh':.3,
                'prepared':{'load_wh':100, 'base_pv_wh':0, 'quality':quality}}
        service.state.fact(start.isoformat(), fact)
        service.advance()
        job = service.queue.claim(now[0])
        request = service.queue.request(job)
        # Test oracle only: unity-efficiency, zero-PV native self-consumption.
        old_soc = request['data']['battery']['initial_soc_percentage']
        discharge = min(100,max(0,(old_soc-10)/100*13000))
        end_soc = old_soc-discharge/13000*100
        slot = {'soc_start_percent':old_soc, 'soc_end_percent':end_soc,
                'grid_import_wh':100-discharge, 'grid_export_wh':0,
                'battery_discharge_dc_wh':discharge, 'losses_wh':0}
        service.queue.finish(job, now[0], {'simulation':{'end_soc_percent':end_soc,'slots':[slot]},'reference':None})
        service.advance()
        service.advance()  # Replay/duplicate tick cannot book this interval again.
        if i == 95:
            service.close()
            service = Service(config(), path, clock=lambda:now[0])
    assert len(service.state.rows('ledger')) == 192
    assert service.state.get('virtual')['soc'] == pytest.approx(10)
    assert service.state.get('virtual')['initial_soc'] == 40
    output = report(service.state,service.queue,config(),now[0])
    assert output['windows']['all']['paired_intervals'] == 192
    assert output['decision']['value'] == 'NO_GO'  # Fallback and no real evidence.
    service.close()


def test_real_gateway_path_uses_only_GET_and_keeps_AB_without_protected_access(tmp_path):
    from urllib.parse import parse_qs, urlsplit

    from eos_pv_helper.normalize import ForecastError
    from eos_pv_helper.plan_actual import stamp

    now = [START]
    def reader(url, **kwargs):
        assert kwargs.get('method') == 'GET'
        assert kwargs.get('payload') is None
        u = urlsplit(url)
        if u.path == '/api/state':
            return {'version':'0.318.1', 'currency':'EUR',
                    'battery':{'devices':[{'name':'db:1','soc':40,'power':0}]},
                    'forecast':{'grid':[[int((START+timedelta(seconds=900*i)).timestamp()),
                        int((START+timedelta(seconds=900*(i+1))).timestamp()),.3] for i in range(-96,192)]}}
        if u.path.startswith('/api/config/'):
            raise ForecastError('HTTP request failed with status 401')
        if u.path.startswith('/api/states/'):
            return {'state':'unknown','last_changed':START.isoformat()}
        if u.path.endswith('/GENETIC'):
            return saved()
        query = parse_qs(u.query)
        if u.path == '/api/history/energy':
            start = stamp(query['from'][0])
            end = stamp(query['to'][0])
            rows = []
            while start<end:
                rows.append({'start':start.isoformat(),'end':(start+timedelta(seconds=900)).isoformat(),
                             'energy':.125,'returnEnergy':0})
                start += timedelta(seconds=900)
            return [{'group':'grid','title':'grid','data':rows}]
        if u.path == '/api/history/tariffs':
            start = stamp(query['from'][0])
            end = stamp(query['to'][0])
            rows = []
            while start<end:
                rows.append({'start':start.isoformat(),'grid':.3})
                start += timedelta(seconds=900)
            return rows
        if u.path == '/v1/prediction/series':
            return {'data':{(START+timedelta(seconds=900*i)).isoformat():0 for i in range(-96,192)}}
        raise AssertionError(u.path)
    service = Service(config(), tmp_path/'service', http=reader, clock=lambda:now[0])
    first = service.tick()
    assert first['decision']['value'] == 'NO_GO'
    now[0] += timedelta(seconds=901)
    second = service.tick()
    assert second['windows']['all']['energy_cost_eur']['A'] == pytest.approx(.125*.32)
    assert second['windows']['all']['energy_cost_eur']['B'] == pytest.approx(.125*.3)
    assert second['windows']['all']['energy_cost_eur']['C'] is None
    assert 'continuous-shadow' in (tmp_path/'service/site/index.html').read_text()
    service.close()


def test_replan_only_for_new_prices_relevant_forecast_or_next_boundary(tmp_path):
    service = Service(config(), tmp_path/'service', clock=lambda:START)
    target = START+timedelta(seconds=1800)
    service.state.initialize(target,40,model(),[])
    times = [START+timedelta(seconds=900*i) for i in range(-96,192)]
    value = {'observed_at':START.isoformat(),'pv':{t.isoformat():1000 for t in times},
             'load':{t.isoformat():500 for t in times},
             'price':{t.isoformat():{'elecprice_marketprice_wh':.0003} for t in times}}
    def count():return service.queue.db.execute("SELECT COUNT(*) FROM jobs WHERE kind='optimize'").fetchone()[0]
    service.plan(value)
    assert count()==1
    service.plan(value)
    assert count()==1
    price_change=copy.deepcopy(value)
    price_change['price'][target.isoformat()]['elecprice_marketprice_wh']=.0002
    service.plan(price_change)
    assert count()==2
    slight=copy.deepcopy(price_change)
    slight['pv']={k:v+1 for k,v in slight['pv'].items()}
    service.plan(slight)
    assert count()==2
    large=copy.deepcopy(price_change)
    large['pv']={k:v+1000 for k,v in large['pv'].items()}
    service.plan(large)
    assert count()==3
    service.close()


def test_original_hourly_power_forecast_can_bound_quarters_without_filling_missing_hours(tmp_path):
    service=Service(config(),tmp_path/'service',clock=lambda:START)
    at=START.replace(hour=12,minute=0)
    value={'pv':{at.isoformat():1000},'load':{at.isoformat():400},
           'price':{(at+timedelta(seconds=i*900)).isoformat():{'elecprice_marketprice_wh':.0003} for i in range(8)}}
    part=service.forecast_slice(value,at,4)
    assert part['load']==[100]*4
    assert sum(part['pv'])==pytest.approx(1000/.95)
    with pytest.raises(ValueError,match='incomplete'):
        service.forecast_slice(value,at,5)
    service.close()


def test_shadow_dashboard_extension_keeps_valid_CSP_and_neutral_legacy_status(tmp_path):
    import base64
    import hashlib
    import re

    from eos_pv_helper import dashboard, shadow_view
    from eos_pv_helper.shadow_report import publish

    state,queue=State(tmp_path/'state'),Queue(tmp_path/'queue')
    with state.db:
        state.set('started_at',START.isoformat())
    result=report(state,queue,config(),START)
    publish(tmp_path,result)
    html=(tmp_path/'site/index.html').read_text()
    data=json.loads(dashboard.DATA_PATTERN.search(html)[1])
    assert data['update_error'] is False
    assert data['continuous_shadow']['decision']['value']=='NO_GO'
    executable=re.findall(r'<script>(.*?)</script>',html,re.S)
    assert len(executable)==1
    assert shadow_view.SCRIPT in executable[0]
    checksum=base64.b64encode(hashlib.sha256(executable[0].encode()).digest()).decode()
    assert "'sha256-"+checksum+"'" in html
    state.store.close()
    queue.store.close()


def test_partial_costs_and_saving_comparisons_never_assume_missing_tariff_zero(tmp_path):
    state,queue=State(tmp_path/'state'),Queue(tmp_path/'queue')
    with state.db:
        state.set('started_at',START.isoformat())
    for i,price in enumerate((None,.3)):
        start=START+timedelta(seconds=i*900)
        state.fact(start.isoformat(),{'start_utc':start.isoformat(),'end_utc':(start+timedelta(seconds=900)).isoformat(),
            'grid_import_wh':1000,'grid_export_wh':0,'price_eur_kwh':price,'prepared':None})
    result=report(state,queue,config(),START+timedelta(seconds=1800))
    window=result['windows']['all']
    assert window['energy_cost_eur']['B']==.3
    assert window['cost_covered_intervals']['B']==1
    assert window['status']=='PARTIAL'
    assert window['cost_with_fixed_fees_eur']['B'] is None
    assert window['comparisons']['A-B']['energy_eur']==pytest.approx(.02)
    assert window['measurement_incomplete_or_failed_intervals']==2
    assert 'incomplete_or_invalid_measurement_intervals' in result['decision']['reasons']
    assert 'minute_device_observation_completeness_missing' in result['decision']['reasons']
    state.store.close()
    queue.store.close()


def test_import_costs_remain_visible_when_export_contract_is_missing(tmp_path):
    state,queue=State(tmp_path/'state'),Queue(tmp_path/'queue')
    with state.db:
        state.set('started_at',START.isoformat())
    state.fact(START.isoformat(),{'start_utc':START.isoformat(),'end_utc':(START+timedelta(seconds=900)).isoformat(),
        'grid_import_wh':1000,'grid_export_wh':100,'price_eur_kwh':.3,
        'prepared':{'status':'failed','site_balance_error_wh':51,'issues':['site_balance_exceeds_tolerance']}})
    settings=config()
    settings['economics']['feed_in_eur_kwh']=None
    window=report(state,queue,settings,START+timedelta(seconds=900))['windows']['all']
    assert window['energy_cost_eur']['A'] is None
    assert window['import_cost_eur']=={'A':.32,'B':.3,'C':None}
    assert window['import_cost_covered_intervals']=={'A':1,'B':1,'C':0}
    assert window['site_balance_failed_intervals']==1
    assert window['measurement_issue_codes']==['site_balance_exceeds_tolerance']
    state.store.close()
    queue.store.close()


def test_rolling_windows_use_closed_quarters_even_between_boundaries(tmp_path):
    state,queue=State(tmp_path/'state'),Queue(tmp_path/'queue')
    with state.db:
        state.set('started_at',(START-timedelta(days=40)).isoformat())
    result=report(state,queue,config(),START+timedelta(seconds=299))
    assert result['windows']['7d']['expected_intervals']==672
    assert result['windows']['30d']['expected_intervals']==2880
    assert datetime.fromisoformat(result['windows']['7d']['end_utc'])==START
    state.store.close()
    queue.store.close()


def test_worker_health_and_retry_are_visible_and_block_GO(tmp_path):
    state,queue=State(tmp_path/'state'),Queue(tmp_path/'queue')
    with state.db:
        state.set('started_at',START.isoformat())
    (queue.store.root/'worker-health.json').write_text(json.dumps({'at_utc':START.isoformat()}))
    assert report(state,queue,config(),START)['status']=='RUNNING_PROVISIONAL'
    ident=queue.enqueue('step',{'start_utc':START.isoformat()},START)
    queue.finish(queue.claim(START),START)
    result=report(state,queue,config(),START+timedelta(seconds=241))
    assert result['status']=='DEGRADED'
    assert result['decision']['value']=='NO_GO'
    assert 'native_worker_heartbeat_missing_or_stale' in result['decision']['reasons']
    assert 'native_worker_retry_pending' in result['decision']['reasons']
    assert queue.get(ident)['status']=='retry'
    state.store.close()
    queue.store.close()


def test_archived_original_prefix_survives_rolling_forecast_without_filling_future(tmp_path):
    at=START.replace(hour=7,minute=0)
    midnight=at.replace(hour=0)
    start=at+timedelta(minutes=30)
    service=Service(config(),tmp_path/'service',clock=lambda:at)
    current={'observed_at':at.isoformat(),
        'pv':{(at+timedelta(seconds=i*900)).isoformat():0 for i in range(8)},
        'load':{(at+timedelta(seconds=i*900)).isoformat():400 for i in range(8)},
        'price':{(midnight+timedelta(seconds=i*900)).isoformat():{'elecprice_marketprice_wh':.0003} for i in range(36)}}
    with pytest.raises(ValueError,match='prefix_not_yet_captured'):
        service.runtime_inputs(current,start,4)
    old=copy.deepcopy(current)
    old['observed_at']=(at-timedelta(minutes=30)).isoformat()
    for key in ('pv','load'):
        old[key]={(midnight+timedelta(seconds=i*900)).isoformat():800 for i in range(36)}
    sha=service.state.store.object(old)
    with service.state.db:
        service.state.db.execute('INSERT INTO forecasts VALUES (?,?)',(old['observed_at'],sha))
    result,sources=service.runtime_inputs(current,start,4)
    assert sha in sources
    assert result['load'][:28]==[200]*28
    assert result['load'][28:]==[100]*6
    # A later-received historical revision cannot enter an earlier decision.
    with service.state.db:
        service.state.db.execute('UPDATE forecasts SET observed=?',((at+timedelta(seconds=1)).isoformat(),))
    with pytest.raises(ValueError,match='prefix_not_yet_captured'):
        service.runtime_inputs(current,start,4)
    with service.state.db:
        service.state.db.execute('UPDATE forecasts SET observed=?',(old['observed_at'],))
    missing=copy.deepcopy(current)
    missing['load'].pop(start.isoformat())
    with pytest.raises(ValueError,match='prefix_not_yet_captured'):
        service.runtime_inputs(missing,start,4)
    service.close()
