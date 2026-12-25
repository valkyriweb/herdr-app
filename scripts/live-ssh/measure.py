"""Real SSH + GPUI pixels. Only run on an ephemeral GitHub-hosted VM."""
from collections import Counter
import csv
import json
import math
import os
from pathlib import Path
import subprocess as sp
import time
import traceback

from PIL import Image, ImageChops
from Xlib import X, XK, display
from Xlib.ext import xtest

assert os.environ['RUNNER_ENVIRONMENT'] == 'github-hosted'
assert os.environ['GITHUB_REF'] == 'refs/heads/test/hidden-remote-live-ssh'
results = Path('results').resolve()
now = time.monotonic


def wait(predicate, reason, seconds=12):
    end = now() + seconds
    while now() < end:
        value = predicate()
        if value:
            return value
        time.sleep(.08)
    raise RuntimeError(reason)


def sandbox(*args):
    try:
        return sp.check_output(['scripts/sandbox', *args], text=True, timeout=45)
    except sp.CalledProcessError as error:
        if args[0] != 'do':
            print(error.output[-1500:])
        raise


def do(action, **params):
    for attempt in range(50):
        try:
            return json.loads(sandbox('do', action, json.dumps(params)))
        except sp.CalledProcessError as error:
            # require_document rejects space.new before spawning anything while
            # the first remote layout is loading. Never retry a timed-out spawn.
            pending = ('layout is unavailable', 'box is connecting', 'Herdr has no machine called box')
            if action != 'space.new' or attempt == 49 or not any(s in error.output for s in pending):
                raise RuntimeError(f'{action}: {error.output}') from error
            time.sleep(.2)


def select(tab):
    do('tab.select', id=tab['tab'])


def counters():
    folder = Path('/sys/class/net/benchlink/statistics')
    return [int((folder / f'{direction}_bytes').read_text()) for direction in ('rx', 'tx')]


def window(w):
    # The only client on this Xvfb is Weston, running a single 1400x900 output.
    for child in w.query_tree().children:
        if child.get_attributes().map_state == X.IsViewable:
            g = child.get_geometry()
            if g.width >= 1400 and g.height >= 900:
                return child


class Screen:
    def __init__(self, home, out):
        # Never use a default display. Verify both ends of the sandbox chain.
        inner = (home / 'display').read_text().strip()
        assert f'xserver listening on display {inner}' in (home / 'weston.log').read_text()
        display_id = ':' + (home / 'xvfb-display').read_text().strip()
        assert display_id != inner and display_id[1:].isdigit()
        self.d = display.Display(display_id)
        self.win = wait(lambda: window(self.d.screen().root), 'no nested Weston output')
        self.out = out
        self.display_id = display_id
        self.home = home
        # Herdr is the only client and gets keyboard focus on map. A blind
        # click can launch Weston's terminal before its pointer is initialized.
        self.win.warp_pointer(800, 450)
        self.win.set_input_focus(X.RevertToParent, X.CurrentTime)
        self.d.sync()
        time.sleep(1)
        assert self.d.get_input_focus().focus == self.win
        self.mode = 'weston-output'
        print('Pixel source:', self.mode, 'focus:', self.d.get_input_focus().focus == self.win)
        (out / 'pixel-source.txt').write_text(self.mode)

    def pixels(self, x, y, width, height):
        return self.win.get_image(x, y, width, height, X.ZPixmap, 0xffffffff).data

    def shot(self, name=None):
        if self.mode == 'app-shot':
            # Failure diagnostic only. Do not force a redraw during timing.
            path = self.home / 'capture.png'
            sp.run([os.environ['HERDR_APP_BIN'], 'shot', str(path)], check=True,
                   env=dict(os.environ, HERDR_APP_HOME=str(self.home / 'home')), stdout=sp.DEVNULL, timeout=30)
            with Image.open(path) as png:
                image = png.convert('RGB')
        else:
            g = self.win.get_geometry()
            pixels = self.pixels(0, 0, g.width, g.height)
            image = Image.frombytes('RGB', (g.width, g.height), pixels, 'raw', 'BGRX')
        if name:
            image.save(self.out / (name + '.png'))
        return image

    def marker(self):
        # First locate the wide red block printed by the PTY. Then sample just
        # its interior; a cursor blink, sidebar activity or spinner cannot qualify.
        red, green, blue = self.shot().split()
        mask = ImageChops.subtract(red, ImageChops.lighter(green, blue)).point(lambda v: 255 if v > 190 else 0)
        if not mask.getbbox():
            return None
        for y in range(0, mask.height - 5, 4):
            x = mask.crop((0, y, mask.width, y + 1)).tobytes().find(b'\xff' * 80)
            if x >= 0 and mask.getpixel((x + 40, y + 4)):
                return x + 40, y + 3

    def key(self, key):
        code = self.d.keysym_to_keycode(XK.string_to_keysym(key))
        start = time.monotonic_ns()
        xtest.fake_input(self.d, X.KeyPress, code)
        xtest.fake_input(self.d, X.KeyRelease, code)
        self.d.flush()
        return start

    def echo(self, xy, key):
        start = self.key(key)
        while True:
            b, g, r, _ = self.pixels(*xy, 1, 1)
            end = time.monotonic_ns()
            if (g - max(r, b) if key == 'a' else r - max(g, b)) > 190:
                return start, end
            if end - start > 30_000_000_000:
                raise RuntimeError(f'no visible echo for {key} at {xy}: rgb={r,g,b}')
            time.sleep(.003)

    def text(self, path):
        offset = path.stat().st_size if path.exists() else 0
        do('terminal.select_all')
        do('terminal.copy')
        do('terminal.clear_selection')
        do('terminal.paste')
        self.key('z')
        wait(lambda: path.exists() and path.read_bytes()[offset:].endswith(b'z'), 'no paste delimiter')
        return path.read_bytes()[offset:-1].decode().strip().splitlines()

    def image(self, label):
        r, g, b = self.shot(label).split()
        mask = ImageChops.subtract(ImageChops.darker(r, b), g).point(lambda v: 255 if v > 200 else 0)
        return mask.histogram()[255] > 350


def measure(screen, xy, root, writers, out):
    def progress():
        return [(root / (role + '.progress')).read_bytes().count(b'\n') for role in writers]

    start = root / 'clock'
    start.write_text(str(now() + .3))
    start.rename(root / 'start')
    wait(lambda: all((root / (w + '.progress')).exists() for w in writers), 'writers did not start')
    time.sleep(1)
    milestones = [progress()]
    samples = []
    with (out / 'timings.csv').open('w') as f:
        writer = csv.writer(f)
        writer.writerow(['key', 'injected_ns', 'visible_ns', 'ms'])
        before = counters()
        begin = now()
        for i in range(100):
            key = 'ab'[i % 2]
            sent, visible = screen.echo(xy, key)
            ms = (visible - sent) / 1e6
            writer.writerow([key, sent, visible, ms])
            samples.append(ms)
            if i == 49:
                milestones.append(progress())
        duration = now() - begin
        after = counters()
    milestones.append(progress())
    (root / 'stop').touch()
    screen.shot('visible')
    rates = [round((b - a) / duration) for a, b in zip(before, after)]
    stats = dict(n=len(samples), source=screen.mode, seconds=duration, rx_Bps=rates[0], tx_Bps=rates[1],
                 total_Bps=sum(rates), progress=milestones)
    for p in (50, 95, 100):
        stats[f'p{p}'] = round(sorted(samples)[math.ceil(len(samples) * p / 100) - 1], 2)
    (out / 'measurement.json').write_text(json.dumps(stats, indent=2))
    print('MEASURE', out.name, json.dumps(stats))
    assert all(a < b < c for a, b, c in zip(*milestones)), milestones
    wait(lambda: all((root / (w + '.done')).exists() for w in writers), 'writer stalled')


def trial(tag, keep, probe=None):
    print('START', tag)
    out = results / tag
    out.mkdir()
    log = out / 'attaches.txt'
    log.touch()
    os.environ.update(HERDR_APP_SANDBOX=tag, ATTACH_LOG=str(log))
    root = Path('/tmp') / tag
    root.mkdir()
    root.chmod(0o1777)  # peer writes its own output counters here
    home = Path('/var/tmp/herdr-app-' + tag)
    config = home / 'home'
    config.mkdir(parents=True)
    (config / 'shared.json').write_text(json.dumps({'frame.welcomed': True, 'layout': 'main'}))
    (config / 'settings.json').write_text(json.dumps({
        'telemetry': False,
        **({'keep_hidden_remote_attached': keep} if keep is not None else {}),
        'core': str(Path(__file__).with_name('observe.py').resolve())}))
    screen = None
    try:
        # Use the same peer-owned paths at startup, on machine add, and at shutdown.
        sp.run(['ssh', 'livebox', f'HC_SESSION={tag} /usr/local/bin/hc server start'],
               check=True, timeout=30, stdout=sp.DEVNULL)
        sandbox('hc', 'machine', 'add', 'livebox', '--name', 'box', '--session', tag, '--json')
        sandbox('up')
        cmd = ['/usr/local/bin/live-workload', str(root)]
        local = do('space.new', name='local', argv=cmd + ['local'])
        print('Window up; checking local echo')
        screen = Screen(home, out)
        local_xy = wait(screen.marker, 'no local echo block')
        screen.echo(local_xy, 'a')
        screen.echo(local_xy, 'b')
        screen.shot('local-before')

        def counts():
            return Counter(log.read_text().splitlines())

        if probe is not None:
            return probe(root, out, screen, local, cmd, counts)

        print('Starting remote writers')
        writers = {}
        for i in range(6):
            role = 'writer' + str(i)
            args = {'machine': 'box'} if not i else {}
            tab = do('tab.new' if i else 'space.new', name=role, argv=cmd + [role], **args)
            writers[role] = tab
            assert tab['terminal'].startswith('box/'), tab
            wait(lambda: (root / (role + '.ready')).exists() and counts()[tab['terminal']], 'writer not attached')
            time.sleep(.45)
        front = do('tab.new', name='echo', argv=cmd + ['remote'])
        assert front['terminal'].startswith('box/'), front
        xy = wait(screen.marker, 'no SSH echo block')
        screen.echo(xy, 'a')
        screen.echo(xy, 'b')
        initial = counts()
        measure(screen, xy, root, writers, out)
        assert counts() == initial, 'unexpected attach during steady state'
        # Apply the same strict comparison to live and replayed tabs. Complete
        # the local, image and attach checks even if a text comparison fails.
        restored = {}
        for role, tab in writers.items():
            n = int((root / (role + '.done')).read_text())
            assert 100 < n < 1950, f'{n} lines outside replay test range'
            addr = tab['terminal']
            snapshot = json.loads(sandbox('hc', 'read', addr, '--lines', '2000', '--json'))
            core = snapshot['text'].strip().splitlines()
            (out / (role + '-core.txt')).write_text('\n'.join(core))
            select(tab)
            if not keep:
                wait(lambda: counts()[addr] > initial[addr], 'no reattach request')
            time.sleep(.65)  # let the attach response and history arrive before using the PTY
            end = f'{role} END {n}'
            lines = []
            for _ in range(20):
                time.sleep(.3)
                lines = screen.text(root / (role + '.paste'))
                if end in lines:
                    break
            (out / (role + '.txt')).write_text('\n'.join(lines))
            screen.shot(role)
            expected = [role + ' BEGIN', *(f'{role} {i:06}' for i in range(1, n + 1)), end]
            restored[role] = dict(rows=n, core_exact=core == expected, app_exact=lines == expected,
                                  nonblank_exact=[s for s in lines if s] == expected,
                                  blank_rows=[i for i, s in enumerate(lines, 1) if not s],
                                  tail_exact=lines[-40:] == expected[-40:])
        time.sleep(.5)
        final = counts()
        for role, tab in writers.items():
            addr = tab['terminal']
            restored[role]['new_attaches'] = final[addr] - initial[addr]

        # Non-gating image observation: compare the same last tab before and after a switch.
        last = writers['writer5']
        screen.key('k')
        time.sleep(1)
        seen = screen.image('image-before')
        select(local)
        local_xy = wait(screen.marker, 'local tab did not return')
        screen.echo(local_xy, 'a')
        screen.shot('local-after')
        assert counts()[local['terminal']] == initial[local['terminal']] == 1, 'local reattached'
        select(last)
        time.sleep(1)
        retained = screen.image('image-after')
        assert counts()[last['terminal']] - initial[last['terminal']] == (0 if keep else 2), 'image tab attach count'
        image = ('kept' if retained else 'lost') if seen else 'not rendered initially'
        behavior = dict(restored=restored, local='pass', image=image, initial=initial, final=counts())
        (out / 'behavior.json').write_text(json.dumps(behavior, indent=2))
        print('CHECKS', tag, json.dumps(restored), 'local OK; image:', image)
        assert all(r['new_attaches'] == (0 if keep else 1) for r in restored.values()), 'wrong attach count'
        assert all(r['core_exact'] for r in restored.values()), 'core differs from program output'
        assert all(r['app_exact'] for r in restored.values()), 'app differs from program output'
    except Exception:
        if screen:
            screen.shot('failure')
            if screen.mode != 'app-shot':
                screen.mode = 'app-shot'
                screen.shot('gpui-diagnostic')
        for path in ['weston.log', 'xvfb.log', 'app.log']:
            if (home / path).is_file():
                print((home / path).read_text(errors='replace')[-1500:])
        raise
    finally:
        if screen:
            screen.d.close()
        sandbox('down')
        sp.run(['ssh', 'livebox', f'HC_SESSION={tag} /usr/local/bin/hc server stop'], timeout=30)


if __name__ == '__main__':
    failed = []
    for profile in ('delay', 'limited'):
        for prefix, dev in [(['sudo'], 'benchlink'), (['sudo', 'ip', 'netns', 'exec', 'benchbox'], 'peer0')]:
            rate = ['rate', '2mbit'] if profile == 'limited' else []
            sp.run([*prefix, 'tc', 'qdisc', 'replace', 'dev', dev, 'root', 'netem', 'delay', '80ms', *rate], check=True)
            sp.run([*prefix, 'tc', 'qdisc', 'show', 'dev', dev], check=True)
        for round_id in range(1, 4):
            for keep in ([True, False] if round_id % 2 else [False, True]):
                tag = f'{profile}{round_id}-{str(keep).lower()}'
                try:
                    trial(tag, keep)
                except Exception:
                    # A restoration failure is a failed job, but should not prevent
                    # the remaining independent trials from collecting their data.
                    if not (results / tag / 'measurement.json').exists():
                        raise
                    traceback.print_exc()
                    failed.append(tag)
    if failed:
        raise RuntimeError(f'behavior failures: {failed}')
