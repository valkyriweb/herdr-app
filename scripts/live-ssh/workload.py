#!/usr/bin/python3
"""Programs launched in the PTYs by Herdr. The control files are outside the SSH link."""
import base64
import os
from pathlib import Path
import sys
import time
import tty

root, role = Path(sys.argv[1]), sys.argv[2]


def emit(data):
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def record(suffix, n):
    with (root / (role + suffix)).open('a') as f:
        print(n, file=f)


tty.setraw(0)
emit(b'\x1b[?25l\x1b[2J\x1b[H')
if role in ('local', 'remote'):
    emit(f'{role} echo\r\n'.encode())
    key = b'b'
    while key:
        color = b'0;255;0' if key == b'a' else b'255;0;0'
        emit(b'\r\x1b[48;2;' + color + b'm' + b' ' * 20 + b'\x1b[0m  echo: ' + key)
        key = os.read(0, 1)
        if key not in (b'a', b'b'):
            raise RuntimeError('unexpected input')

if role in ('live', 'prior'):
    # Identical transcripts. One is emitted on an attached tab, one before
    # terminal.keep. Include a real empty row that must survive both paths.
    record('.ready', os.getpid())
    while role == 'live' and not (root / 'go').exists():
        time.sleep(.02)
    lines = ['BEGIN', *(f'row {i:03}' for i in range(1, 91)), 'END']
    lines.insert(11, '')
    emit(('\r\n'.join(lines) + '\r\n').encode())
    record('.done', len(lines))
    while data := os.read(0, 16384):
        with (root / (role + '.paste')).open('ab') as f:
            f.write(data)
    sys.exit()

emit(f'{role} BEGIN\r\n'.encode())
record('.ready', os.getpid())
while not (root / 'start').exists():
    time.sleep(.02)

# Synchronized bursts: six PTYs x 10 Hz x ~3.8 kB. Repaint one line many
# times, then commit one numbered row, staying inside 2,000 lines of replay.
period = .1
next_tick = float((root / 'start').read_text())
n = 0
while not (root / 'stop').exists():
    time.sleep(max(0, next_tick - time.monotonic()))
    next_tick += period
    n += 1
    repaint = (b'\r' + b'.' * 47) * 79
    emit(repaint + f'\r\x1b[K{role} {n:06}\r\n'.encode())
    record('.progress', n)
emit(f'{role} END {n}\r\n'.encode())
record('.done', n)
# The driver copies the app's full selection and pastes it back here. This
# raw PTY is not a shell. Neither z (delimiter) nor k (image) occurs in it.
while data := os.read(0, 16384):
    if data == b'k':
        break
    with (root / (role + '.paste')).open('ab') as f:
        f.write(data)
# Optional Kitty image observation, after the text has been checked.
if data == b'k':
    pixels = base64.b64encode(bytes([255, 0, 255]) * 24 * 24)
    emit(b'\x1b_Ga=T,f=24,s=24,v=24,c=6,r=3,q=2;' + pixels + b'\x1b\\')
time.sleep(3600)
