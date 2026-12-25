"""Trace the same fixed PTY output live, after five returns, and on first open."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess as sp
import time
import traceback

from measure import do, sandbox, select, trial, wait, results

expected = ['BEGIN', *(f'row {i:03}' for i in range(1, 91)), 'END']
expected.insert(11, '')  # intentional blank after row 010


def fresh(data, cols, rows):
    raw = sp.check_output([os.environ['HERDR_APP_BIN'], 'probe-vt', str(cols), str(rows)],
                          input=data, timeout=10)
    return raw.decode().strip().splitlines()


def trace(root, out, screen, local, cmd, counts):
    scratch = Path(os.environ['REPLAY_SCRATCH'])
    report = {}
    (out / 'expected.txt').write_text('\n'.join(expected))

    def capture(name, tab, role, number):
        addr = tab['terminal']
        wait(lambda: counts()[addr] >= number, 'missing attach: ' + name)
        time.sleep(.85)
        views = []
        for path in scratch.glob('view-*'):
            address, cols, rows = path.read_text().split()
            if address == addr:
                views.append((int(path.name.split('-')[1]), int(cols), int(rows)))
        assert len(views) == counts()[addr] == number, (name, views, counts())
        ch, cols, rows = sorted(views)[-1]
        folder = out / name
        folder.mkdir()
        wire = (scratch / f'wire-{ch}').read_bytes()
        feed = (scratch / f'feed-{ch}').read_bytes()
        # Only publish the synthetic writer's identified terminal stream, never
        # the subscription channel, RPCs, shell sessions or sandbox scratch.
        assert b'row 090' in wire and b'row 090' in feed, (name, len(wire), len(feed))
        (folder / 'core-data.bin').write_bytes(wire)
        (folder / 'vt-input.bin').write_bytes(feed)
        snapshot = json.loads(sandbox('hc', 'read', addr, '--lines', '2000', '--json'))
        core = snapshot['text'].strip().splitlines()
        app = screen.text(root / (role + '.paste'))
        screen.shot(name)
        isolated = fresh(wire, cols, rows)
        for key, lines in [('core', core), ('app', app), ('fresh', isolated)]:
            (folder / (key + '.txt')).write_text('\n'.join(lines))
        check = dict(channel=ch, cols=cols, rows=rows, attaches=number,
                     byte_count=len(wire), sha256=hashlib.sha256(wire).hexdigest(),
                     feed_identical=wire == feed, core_exact=core == expected,
                     app_exact=app == expected, fresh_matches_app=isolated == app,
                     empty_rows=[i for i, row in enumerate(app, 1) if not row])
        # Offline differential only. Neither live byte stream nor the exact
        # comparison above is modified. Keep the program's own blank intact.
        join = re.search(rb'\x1b\[0m\r\n(\n+)\x1b\[H\x1b\[2J', wire)
        if join:
            cut = join.start(1)
            minus_one = fresh(wire[:cut] + wire[cut + 1:], cols, rows)
            (folder / 'offline-minus-one.txt').write_text('\n'.join(minus_one))
            check.update(join_offset=join.start(), extra_lfs=len(join[1]),
                         join_hex=join[0].hex(' '), minus_one_exact=minus_one == expected)
        report[name] = check
        (out / 'trace.json').write_text(json.dumps(report, indent=2))
        print(out.name, name, 'bytes', len(wire), 'equal', wire == feed,
              'grid', cols, rows, 'empty rows', check['empty_rows'])

    live = do('space.new', machine='box', name='live', argv=cmd + ['live'])
    wait(lambda: (root / 'live.ready').exists() and counts()[live['terminal']], 'live not started')
    time.sleep(.8)
    (root / 'go').touch()
    wait(lambda: (root / 'live.done').exists(), 'no output')
    capture('continuous', live, 'live', 1)
    for i in range(1, 6):
        select(local)
        wait(screen.marker, 'local tab not visible')
        time.sleep(.45)
        select(live)
        capture(f'return-{i}', live, 'live', 1 if out.name == 'master' else 1 + i)

    # This terminal has never had an app viewer. Write its history before
    # adoption; the old and new builds use exactly the same terminal.keep path.
    prior = json.loads(sandbox('hc', 'run', '--bg', '--on', 'box', '--json', '--', *cmd, 'prior'))
    addr = prior['address']
    wait(lambda: (root / 'prior.done').exists(), 'no prior history')
    time.sleep(1)
    assert addr.startswith('box/') and not counts()[addr], addr
    before = json.loads(sandbox('hc', 'read', addr, '--lines', '2000', '--json'))
    (out / 'pre-attach.txt').write_text(before['text'])
    assert before['text'].strip().splitlines() == expected and not counts()[addr]
    do('terminal.keep', terminal=addr)
    capture('first-attach', {'terminal': addr}, 'prior', 1)
    assert all(c['feed_identical'] and c['core_exact'] and c['fresh_matches_app'] for c in report.values())
    assert all(c['app_exact'] for c in report.values()), 'app differs from program output'


failed = []
for case in ('master', 'pr5'):
    scratch = Path('/var/tmp/herdr-app-' + case) / 'capture'
    scratch.mkdir(parents=True)
    os.environ.update(REPLAY_SCRATCH=str(scratch), HERDR_APP_BIN=os.environ['RUNNER_TEMP'] + '/' + case + '-app')
    try:
        # Small independent join probe: 3 rows, one historical line, B and C on screen.
        for n in (3, 2):
            data = b'A\x1b[0m\r\n' + b'\n' * n + b'\x1b[H\x1b[2JB\r\nC'
            (results / f'{case}-{n}lf.json').write_text(json.dumps(dict(hex=data.hex(' '), lines=fresh(data, 20, 3))))
        trial(case, None if case == 'master' else False, trace)
    except Exception:
        traceback.print_exc()
        failed.append(case)
if failed:
    raise RuntimeError(f'strict comparison failed: {failed}')
