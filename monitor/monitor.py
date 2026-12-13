"""Local download dashboard and recovery loop."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import time

import segment_boost
import transfer_view
from frontend.layout import render_page

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))
from rpc_client import call

ADDRESS = ('127.0.0.1', 9395)
latest = {'aria2': {'online': False}}


def sample():
    global latest
    tracker = transfer_view.Tracker()
    while True:
        try:
            data = tracker.collect(call)
        except Exception as exc:
            print('Download sampling failed:', type(exc).__name__, flush=True)
            data = {'aria2': {'online': False}}
        aria = data['aria2']
        try:
            live = aria.get('active', []) + aria.get('waiting', [])
            data['download_history'] = transfer_view.recent(live)
        except Exception:
            data.update(download_history=[], history_unavailable=True)
        latest = dict(data, sampled_at=time.time(), boost=segment_boost.view)
        time.sleep(2)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        port = self.server.server_port
        if self.headers.get('Host') not in (f'127.0.0.1:{port}', f'localhost:{port}'):
            return self.send_error(403)
        if self.path == '/api/status':
            body = json.dumps(latest).encode()
            mime = 'application/json'
        elif self.path == '/':
            body = render_page().encode()
            mime = 'text/html'
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == '__main__':
    with ThreadingHTTPServer(ADDRESS, Handler) as server:
        threading.Thread(target=segment_boost.watch, args=(call,), daemon=True).start()
        threading.Thread(target=sample, daemon=True).start()
        server.serve_forever()
