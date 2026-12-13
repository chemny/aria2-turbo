"""Authenticated RPC for the aria2 instance managed by start.py."""
import json
import os
from urllib.request import ProxyHandler, Request, build_opener

ENDPOINT = 'http://127.0.0.1:6800/jsonrpc'
LOCAL = build_opener(ProxyHandler({}))


def call(method, params=None):
    token = 'token:' + os.environ['ARIA2_TURBO_SECRET']
    payload = dict(jsonrpc='2.0', id='turbo', method=method, params=[token, *(params or [])])
    req = Request(ENDPOINT, data=json.dumps(payload).encode(),
                  headers={'Content-Type': 'application/json'})
    with LOCAL.open(req, timeout=2) as response:
        return json.load(response)['result']
