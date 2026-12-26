"""Share headless games between short-lived Finder clients. One transaction per lease."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import time

HERE = Path(__file__).resolve().parent
SIM = HERE.parent/'sim'
RUN = SIM/'run'
LANES = int(os.environ.get('FINDER_WORKERS', '1'))
PIN = os.getenv('FINDER_LANE')
if PIN is not None and not (PIN.isdecimal() and 0 <= int(PIN) < 16):
    raise ValueError('FINDER_LANE must be 0..15')
TIMEOUT = float(os.environ.get('FINDER_TIMEOUT', '300'))
if not 1 <= LANES <= 16:
    raise ValueError('FINDER_WORKERS must be 1..16')


def shutdown(lane):
    # The game is a host process group started by launch()/worker.sh. Its leader
    # is `unshare`; the rootfs, /boot and /bridge bind mounts live only in its
    # private mount namespace and disappear with it.
    directory = RUN/str(lane)
    pidfile = directory/'pid'
    try:
        pid = int(pidfile.read_text())
    except (OSError, ValueError):
        pid = None
    if pid:
        try:
            cmdline = Path(f'/proc/{pid}/cmdline').read_bytes()
        except OSError:
            cmdline = b''
        if b'unshare' in cmdline:
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    pidfile.unlink(missing_ok=True)
    (directory/'rpc').unlink(missing_ok=True)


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
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    (directory/'pid').write_text(str(proc.pid))
    deadline = time.monotonic()+TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            (directory/'pid').unlink(missing_ok=True)
            raise RuntimeError(f'Game exited during start. See {logfile}')
        if (directory/'rpc').exists() and os.access(directory/'rpc',os.W_OK):
            return
        time.sleep(.1)
    shutdown(lane)
    raise TimeoutError(f'Game did not start. See {logfile}')


def call(payload):
    with lease() as (lane,directory):
        rpc = directory/'rpc'
        pidfile = directory/'pid'
        if rpc.exists() and pidfile.exists():
            # A running game keeps its loaded mods even after a rebuild.
            started = pidfile.stat().st_mtime_ns
            mods = (SIM/'mods'/f'{name}.zip' for name in ('FinderBridge', 'CelesteTAS', 'SpeedrunTool'))
            if any(mod.exists() and mod.stat().st_mtime_ns > started for mod in mods):
                shutdown(lane)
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
