"""Opt-in test with the installed aria2c and a synthetic loopback source."""
import concurrent.futures
import hashlib
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'engine'))
import engine as e

DATA = hashlib.shake_256(b'local-range').digest(32 * e.M + 113)


class Source(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.send_response(200)
        self.send_header('Content-Length', str(len(DATA)))
        self.send_header('ETag', '"sample"')
        self.end_headers()

    def do_GET(self):
        a, b = map(int, self.headers['Range'][6:].split('-'))
        self.send_response(206)
        self.send_header('ETag', '"sample"')
        self.send_header('Content-Range', f'bytes {a}-{b}/{len(DATA)}')
        self.send_header('Content-Length', str(b-a+1))
        self.end_headers()
        self.wfile.write(DATA[a:b+1])


def main():
    if not e.ARIA.is_file():
        raise SystemExit(f'Missing {e.ARIA}')
    e.web.install_opener(e.web.build_opener(e.web.ProxyHandler({})))
    with e.Server(('127.0.0.1', 0), Source) as src, e.Server(('127.0.0.1', 0), e.Adapter) as adapter:
        src.start()
        adapter.start()
        try:
            meta = e.probe(f'http://127.0.0.1:{src.server_port}/sample', hashlib.sha256(DATA).hexdigest())
            with tempfile.TemporaryDirectory() as folder, concurrent.futures.ThreadPoolExecutor(18) as pool:
                job = e.Job(meta, Path(folder)/'sample.bin')
                while job.phase not in ('complete', 'pending'):
                    e.tick([job], pool, adapter)
                    time.sleep(.1)
                if job.phase != 'complete' or job.dst.read_bytes() != DATA:
                    raise RuntimeError((job.error, [p.saved for p in job.parts]))
                print('SHA-256 OK', len(job.parts), 'parts, peak', adapter.peak)
        finally:
            src.shutdown()
            adapter.shutdown()


if __name__ == '__main__':
    main()
