#!/usr/bin/python3
"""Count the app's outgoing attach RPCs. Core-to-app data goes directly to the app."""
import json
import os
import struct
import subprocess
import sys

core = '/usr/local/bin/herdr-core'
if sys.argv[1:] != ['connect']:
    os.execv(core, [core, *sys.argv[1:]])

source = sys.stdin.buffer
with subprocess.Popen([core, 'connect'], stdin=subprocess.PIPE) as child:
    with child.stdin as dest, open(os.environ['ATTACH_LOG'], 'a', buffering=1) as log:
        dest.write(source.readline())  # unframed hello
        dest.flush()
        while header := source.read(9):
            channel, kind, size = struct.unpack('<IBI', header)
            payload = source.read(size)
            if channel == kind == 0:
                rpc = json.loads(payload)
                if rpc.get('method') == 'terminal.attach':
                    print(rpc['params']['terminal'], file=log)
            dest.write(header)
            dest.write(payload)
            dest.flush()
