"""Real SSH + GPUI pixels. Only run on an ephemeral GitHub-hosted VM."""
from collections import Counter
import csv
import json
import math
import os
from pathlib import Path
import subprocess as sp
import time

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
            if 'unavailable' not in error.output or attempt == 49:
                raise RuntimeError(f'{action}: {error.output}') from error
            time.sleep(.2)


def select(tab):
    do('tab.select', id=tab['tab'])


def counters():
    folder = Path('/sys/class/net/benchlink/statistics')
    return [int((folder / f'{direction}_bytes').read_text()) for direction in ('rx', 'tx')]


def window(w):
    if w.get_wm_name() == 'Herdr':
        return w
    for child in w.query_tree().children:
        found = window(child)
        if found:
            return found


class Screen:
    def __init__(self, home, out):
        # Never use a default display. This number comes from the private Weston log.
        display_id = (home / 'display').read_text().strip()
        assert display_id.startswith(':') and display_id[1:].isdigit()
        assert f'xserver listening on display {display_id}' in (home / 'weston.log').read_text()
        self.d = display.Display(display_id)
        self.win = wait(lambda: window(self.d.screen().root), 'no Herdr window')
        self.out = out
        self.display_id = display_id
        self.home = home
        # Activate the Xwayland virtual device as scripts/sandbox-input.py does.
        xtest.fake_input(self.d, X.MotionNotify, x=0, y=0)
        self.d.sync()
        time.sleep(.2)
        self.win.set_input_focus(X.RevertToParent, X.CurrentTime)
        self.d.sync()
        time.sleep(1)
        self.mode = 'window'
        if not self.shot().getbbox():
            # A redirected Xwayland surface can return a black front buffer.
            self.mode = 'composite'
            try:
                if not self.shot().getbbox():
                    self.mode = 'app-shot'
            except Exception as e:
                print('No readable composite pixmap:', type(e).__name__)
                self.mode = 'app-shot'
        print('Pixel source:', self.mode)
        (out / 'pixel-source.txt').write_text(self.mode)

    def pixels(self, x, y, width, height):
        drawable = self.win
        if self.mode == 'composite':
            drawable = self.win.composite_name_window_pixmap()
        try:
            return drawable.get_image(x, y, width, height, X.ZPixmap, 0xffffffff).data
        finally:
            if drawable is not self.win:
                drawable.free()

    def shot(self, name=None):
        if self.mode == 'app-shot':
            # Last resort on a black X server. This measures GPUI render + PNG
            # readback (an upper bound), NOT presentation. Never mix the two.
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
            if self.mode == 'app-shot':
                r, g, b = self.shot().getpixel(xy)
            else:
                b, g, r, _ = self.pixels(*xy, 1, 1)
            end = time.monotonic_ns()
            if (g - max(r, b) if key == 'a' else r - max(g, b)) > 190:
                return start, end
            if end - start > 30_000_000_000:
                raise RuntimeError(f'no visible echo for {key} at {xy}: rgb={r,g,b}')
            time.sleep(.003)

    def text(self):
        do('terminal.select_all')
        do('terminal.copy')
        result = sp.run(['xclip', '-display', self.display_id, '-selection', 'clipboard', '-out'],
                        timeout=5, text=True, capture_output=True)
        do('terminal.clear_selection')
        return result.stdout.strip().splitlines()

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


def trial(tag, keep):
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
        'telemetry': False, 'keep_hidden_remote_attached': keep,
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
        restored = {}
        if not keep:
            for role, tab in writers.items():
                n = int((root / (role + '.done')).read_text())
                assert 100 < n < 1950, f'{n} lines outside replay test range'
                select(tab)
                end = f'{role} END {n}'
                lines = []
                for _ in range(20):
                    time.sleep(.3)
                    lines = screen.text()
                    if end in lines:
                        break
                (out / (role + '.txt')).write_text('\n'.join(lines))
                screen.shot(role)
                expected = [role + ' BEGIN', *(f'{role} {i:06}' for i in range(1, n + 1)), end]
                assert lines == expected, (role, len(lines), len(expected), lines[:2], lines[-2:])
                restored[role] = n
            time.sleep(.5)
            final = counts()
            for tab in writers.values():
                addr = tab['terminal']
                assert final[addr] - initial[addr] == 1, (addr, initial, final)

        # Non-gating image observation: compare the same last tab before and after a switch.
        last = writers['writer5']
        if keep:
            select(last)
            time.sleep(.6)
        screen.key('i')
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
        print('PASS', tag, 'restored rows', restored, 'local OK; image:', image)
    except Exception:
        if screen:
            screen.shot('failure')
            if screen.mode != 'app-shot':
                screen.mode = 'app-shot'
                screen.shot('gpui-diagnostic')
        for path in ['weston.log', 'app.log']:
            if (home / path).is_file():
                print((home / path).read_text(errors='replace')[-1500:])
        raise
    finally:
        if screen:
            screen.d.close()
        sandbox('down')
        sp.run(['ssh', 'livebox', f'HC_SESSION={tag} /usr/local/bin/hc server stop'], timeout=30)


for profile in ('delay', 'limited'):
    for prefix, dev in [(['sudo'], 'benchlink'), (['sudo', 'ip', 'netns', 'exec', 'benchbox'], 'peer0')]:
        rate = ['rate', '2mbit'] if profile == 'limited' else []
        sp.run([*prefix, 'tc', 'qdisc', 'replace', 'dev', dev, 'root', 'netem', 'delay', '80ms', *rate], check=True)
        sp.run([*prefix, 'tc', 'qdisc', 'show', 'dev', dev], check=True)
    for round_id in range(1, 4):
        for keep in ([True, False] if round_id % 2 else [False, True]):
            trial(f'{profile}{round_id}-{str(keep).lower()}', keep)
