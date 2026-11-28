"""Public synthetic browser fixture, no network or optimizer execution."""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from dashboard_fixture import make

from eos_pv_helper import dashboard, shadow_view
from eos_pv_helper.shadow_report import report
from eos_pv_helper.shadow_state import Queue, State


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination', required=True)
    args = parser.parse_args()
    root = Path(args.destination)
    root.mkdir(mode=0o700)
    now = datetime.now(UTC)
    start = now.replace(minute=now.minute//15*15, second=0, microsecond=0)-timedelta(hours=1)
    config = json.loads(Path('deploy/shadow/config.example.json').read_bytes())
    config['capture']['synthetic_only'] = True
    config['economics']['feed_in_eur_kwh'] = .072
    state, queue = State(root/'state'), Queue(root/'queue')
    with state.db:
        state.set('started_at', start.isoformat())
        state.set('heartbeat', now.isoformat())
    for i in range(4):
        at = start+timedelta(seconds=900*i)
        state.fact(at.isoformat(), {'start_utc':at.isoformat(),
            'end_utc':(at+timedelta(seconds=900)).isoformat(),
            'grid_import_wh':100, 'grid_export_wh':0, 'price_eur_kwh':.3, 'prepared':None})
    result = dashboard.prepare(dashboard.collect(make(root/'originals')))
    result['continuous_shadow'] = report(state, queue, config, now)
    (root/'index.html').write_text(shadow_view.render(result), encoding='utf-8')
    state.store.close()
    queue.store.close()


if __name__ == '__main__':
    main()
