"""Run the three aria2-turbo services in one Windows console."""
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / 'runtime'
sys.path.insert(0, str(ROOT / 'engine'))
from rpc_client import call


def configure():
    RUNTIME.mkdir(exist_ok=True)
    config = RUNTIME / 'aria2.conf'
    session = RUNTIME / 'downloads.session'
    session.touch(exist_ok=True)
    secret = secrets.token_hex(32)
    template = (ROOT / 'config/aria2.example.conf').read_text(encoding='utf-8')
    config.write_text(f'{template.rstrip()}\nrpc-secret={secret}\n', encoding='utf-8')
    os.environ['ARIA2_TURBO_SECRET'] = secret
    os.environ['ARIA2_TURBO_PYTHON'] = sys.executable
    return config, session


def run():
    aria = shutil.which(os.environ.get('ARIA2C') or 'aria2c')
    if not aria:
        raise SystemExit('Add aria2c.exe to PATH or set ARIA2C to the executable path.')
    for port in (6800, 9395):
        with socket.socket() as check:
            try:
                check.bind(('127.0.0.1', port))
            except OSError:
                raise SystemExit(f'Local port {port} unavailable. No services started.')
    config, session = configure()
    processes = []
    try:
        daemon = subprocess.Popen([aria, f'--conf-path={config}', f'--input-file={session}',
                                   f'--save-session={session}', f'--stop-with-process={os.getpid()}'],
                                  cwd=ROOT, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        processes.append(daemon)
        for _ in range(50):
            if daemon.poll() is not None:
                raise SystemExit('aria2c exited during startup.')
            try:
                call('aria2.getVersion')
                break
            except OSError:
                time.sleep(.2)
        else:
            raise SystemExit('aria2 RPC unavailable.')
        for args in (['engine/queue_worker.py', 'run'], ['monitor/monitor.py']):
            child = subprocess.Popen([sys.executable, '-B', '-X', 'utf8', *args],
                                     cwd=ROOT, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
            processes.append(child)
        print('aria2-turbo   http://127.0.0.1:9395/   Ctrl+C to stop', flush=True)
        while all(p.poll() is None for p in processes):
            time.sleep(1)
        raise SystemExit('A service exited. Check console output and engine/worker.log.')
    except KeyboardInterrupt:
        print('Stopping aria2-turbo...')
    finally:
        for child in reversed(processes[1:]):
            if child.poll() is None:
                child.terminate()
                child.wait()
        if processes and daemon.poll() is None:
            try:
                call('aria2.shutdown')
                daemon.wait(timeout=15)
            except (OSError, subprocess.TimeoutExpired, ValueError, KeyError):
                daemon.terminate()
                daemon.wait()


if __name__ == '__main__':
    if os.name != 'nt' or sys.version_info < (3, 13):
        raise SystemExit('aria2-turbo requires Windows and Python 3.13+.')
    import msvcrt
    RUNTIME.mkdir(exist_ok=True)
    with (RUNTIME / 'start.lock').open('ab') as lock:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        run()
