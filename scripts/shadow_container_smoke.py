"""Disposable LOCAL packaged-controller/worker test, synthetic inputs only."""

import argparse
import hashlib
import json
import subprocess
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = ('shadow_service','shadow_native','shadow_state','shadow_report','shadow_view','passive_capture','passive_store')

DRIVER = r'''
import importlib.util,hashlib,json,sys
from datetime import UTC,datetime,timedelta
from pathlib import Path
from urllib.parse import urlsplit
from eos_pv_helper.shadow_service import Service
from eos_pv_helper.normalize import ForecastError
from eos_pv_helper.shadow_state import Queue,State
now=datetime.now(UTC)
if sys.argv[1]=='capture':
 c=json.loads(Path('/review/config.json').read_bytes())
 c['allow_cached_initial_soc']=True;c['pv_proxy_efficiency']=.95
 c['capture']['synthetic_only']=True
 c['economics']['feed_in_eur_kwh']=.072
 c['optimization'].update(horizon_hours=1,individuals=10,generations=10)
 c['capture'].update(evcc_url='http://127.0.0.1:7070',ha_url='http://127.0.0.1:8123',eos_url='http://127.0.0.1:8503')
 midnight=now.replace(hour=0,minute=0,second=0,microsecond=0)
 def http(url,**kw):
  assert kw.get('method')=='GET' and 'payload' not in kw
  p=urlsplit(url).path
  if p=='/api/state':return {'version':'0.318.1','currency':'EUR','battery':{'devices':[{'name':'db:1','soc':40,'power':0}]},'forecast':{'grid':[[int((midnight+timedelta(seconds=i*900)).timestamp()),int((midnight+timedelta(seconds=(i+1)*900)).timestamp()),.3] for i in range(192)]}}
  if p.startswith('/api/config/'):raise ForecastError('HTTP request failed with status 401')
  if p.startswith('/api/states/'):return {'state':'unknown'}
  if p.endswith('/GENETIC'):return json.loads(Path('/review/template.json').read_bytes())
  if p.startswith('/api/history/'):return []
  if p=='/v1/prediction/series':return {'data':{(midnight+timedelta(seconds=900*i)).isoformat():0 for i in range(192)}}
  raise AssertionError(p)
 s=Service(c,'/data',http=http);r=s.tick();s.close()
 assert r['decision']['value']=='NO_GO'
 print(json.dumps({'virtual':r['virtual'],'optimization_pending':True}))
else:
 q=Queue('/data/queue');jobs=q.db.execute("SELECT id FROM jobs WHERE kind='optimize' AND status='succeeded'").fetchall()
 if len(jobs)!=1:
  diagnostics=[]
  for body, in q.db.execute('SELECT body FROM job_events ORDER BY id'):
   event=json.loads(body)
   if event.get('diagnostic_sha256'):diagnostics.append(q.store.read_object(event['diagnostic_sha256']).decode()[-3000:])
  for ident, in q.db.execute('SELECT id FROM jobs WHERE response_sha IS NOT NULL'):
   response=q.response(q.get(ident));diagnostics.append(str({k:v for k,v in response.items() if k!='original'})[:3000])
  raise AssertionError({'jobs':[list(r) for r in q.db.execute('SELECT kind,status,error FROM jobs')],'diagnostics':diagnostics})
 response=q.response(q.get(jobs[0][0]));assert response['native_replay_verified']
 s=State('/data/state');v=s.get('virtual');assert v['soc']==v['initial_soc']==40
 fingerprints={}
 for name in ('shadow_service','shadow_native','shadow_state','shadow_report','shadow_view','passive_capture','passive_store'):
  p=Path(importlib.util.find_spec('eos_pv_helper.'+name).origin)
  assert 'site-packages' in str(p)
  fingerprints[name]=hashlib.sha256(p.read_bytes()).hexdigest()
 assert Path('/data/site/index.html').is_file()
 print(json.dumps({'synthetic_only':True,'original_900_plan':response['original']['interval_seconds']==900,'native_replay':True,'virtual_unchanged_after_restart':True,'jobs':len(jobs),'installed_sources':fingerprints}))
 q.store.close();s.store.close()
'''


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--image',required=True)
    p.add_argument('--context',default='desktop-linux')
    args=p.parse_args()
    docker=['docker','--context',args.context]
    def run(*argv):
        done=subprocess.run([*docker,*argv],capture_output=True,text=True,timeout=240)
        if done.returncode:
            raise RuntimeError(done.stderr[-3000:]+done.stdout[-3000:])
        return done.stdout
    endpoint=run('context','inspect',args.context,'--format','{{.Endpoints.docker.Host}}').strip()
    if endpoint not in ('npipe:////./pipe/dockerDesktopLinuxEngine','unix:///var/run/docker.sock'):
        raise ValueError('Only a local test Docker engine is allowed')
    image=run('image','inspect',args.image,'--format','{{.Id}}').strip()
    prefix='ems-shadow-test-'+uuid.uuid4().hex
    volumes=[prefix+'-data',prefix+'-queue']
    driver=ROOT/'private'/('shadow-test-'+uuid.uuid4().hex+'.py')
    driver.parent.mkdir(exist_ok=True)
    driver.write_text(DRIVER,encoding='utf-8')
    common=['run','--rm','--name',prefix+'-run','--pull=never','--network','none','--read-only','--user','10001:10001',
            '--cap-drop=ALL','--security-opt=no-new-privileges','--cpus=1','--memory=2g','--pids-limit=128',
            '--tmpfs','/tmp:rw,exec,nosuid,nodev,size=512m,mode=1777']
    mounts=['--mount',f'type=volume,source={volumes[0]},target=/data',
            '--mount',f'type=volume,source={volumes[1]},target=/data/queue',
            '--mount',f'type=bind,source={driver},target=/review/test.py,readonly',
            '--mount',f'type=bind,source={ROOT / "deploy/shadow/config.example.json"},target=/review/config.json,readonly',
            '--mount',f'type=bind,source={ROOT / "tests/fixtures/replay-synthetic-solution.json"},target=/review/template.json,readonly']
    try:
        for volume in volumes:
            run('volume','create','--label','ems.synthetic-test=true',volume)
        run(*common,*mounts,'--entrypoint','python',image,'-B','/review/test.py','capture')
        run(*common,'--mount',f'type=volume,source={volumes[1]},target=/queue',
            '--entrypoint','python',image,'-B','-m','eos_pv_helper.shadow_native','--queue','/queue','--once')
        run(*common,*mounts,'--entrypoint','python',image,'-B','/review/test.py','capture')
        result=json.loads(run(*common,*mounts,'--entrypoint','python',image,'-B','/review/test.py','inspect').splitlines()[-1])
        for name in MODULES:
            assert result['installed_sources'][name]==hashlib.sha256((ROOT/'src/eos_pv_helper'/(name+'.py')).read_bytes()).hexdigest()
        result['image_id']=image
        print(json.dumps(result,indent=2))
    finally:
        subprocess.run([*docker,'rm','--force',prefix+'-run'],capture_output=True,timeout=30)
        for volume in volumes:
            assert volume.startswith(prefix)
            subprocess.run([*docker,'volume','rm',volume],capture_output=True,timeout=30)
        driver.unlink(missing_ok=True)


if __name__=='__main__':
    main()
