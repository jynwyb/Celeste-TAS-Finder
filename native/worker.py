"""Share headless games between short-lived Finder clients. One transaction per lease."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import time

HERE = Path(__file__).resolve().parent
SIM = HERE.parent/'sim'
RUN = SIM/'run'
INSTANCE = hashlib.sha256(os.fsencode(SIM)).hexdigest()[:12]
LANES = int(os.environ.get('FINDER_WORKERS', '1'))
PIN = os.getenv('FINDER_LANE')
if PIN is not None and not (PIN.isdecimal() and 0 <= int(PIN) < 16):
    raise ValueError('FINDER_LANE must be 0..15')
TIMEOUT = float(os.environ.get('FINDER_TIMEOUT', '300'))
if not 1 <= LANES <= 16:
    raise ValueError('FINDER_WORKERS must be 1..16')


def shutdown(lane):
    subprocess.run(['docker', '--host=unix:///var/run/docker.sock', 'rm', '-f',
                    f'finder-native-{INSTANCE}-{lane}'], timeout=40,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (RUN/str(lane)/'rpc').unlink(missing_ok=True)


@contextlib.contextmanager
def lease():
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        for lane in ([int(PIN)] if PIN is not None else range(LANES)):
            directory = RUN/str(lane)
            directory.mkdir(exist_ok=True, parents=True, mode=0o700)
            with (directory/'lock').open('a') as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                yield lane, directory
                return
        time.sleep(.025)
    raise TimeoutError('No idle Finder workers')


def launch(lane, directory, start):
    shutdown(lane)
    logfile = directory/'game.log'
    if logfile.exists():
        logfile.replace(directory/'previous.log')
    with logfile.open('wb') as log:
        proc = subprocess.Popen([HERE/'worker.sh', str(lane), start],
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                                env=dict(os.environ, FINDER_INSTANCE=INSTANCE))
    deadline = time.monotonic()+TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f'Game exited during start. See {logfile}')
        if (directory/'rpc').exists() and os.access(directory/'rpc',os.W_OK):
            return
        time.sleep(.1)
    shutdown(lane)
    raise TimeoutError(f'Game did not start. See {logfile}')


def call(payload):
    with lease() as (lane,directory):
        rpc = directory/'rpc'
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(TIMEOUT)
            try:
                sock.connect(str(rpc))
            except (FileNotFoundError,ConnectionRefusedError):
                launch(lane,directory,payload['id'])
                sock.connect(str(rpc))
            try:
                sock.sendall(json.dumps(payload,separators=(',',':'),allow_nan=False).encode()+b'\n')
                raw = sock.makefile('rb').readline()
                if not raw:
                    raise ConnectionError(f'Lost game. See {directory}/game.log')
                return json.loads(raw)
            except (OSError, ValueError):
                shutdown(lane)
                raise
