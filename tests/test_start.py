import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import start
import rpc_client


class StartupTests(unittest.TestCase):
    def test_secret_rotation_and_session_preservation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ), \
             patch.object(start, 'RUNTIME', Path(tmp)):
            config, session = start.configure()
            first = config.read_bytes()
            session.write_text('queued')
            start.configure()
            self.assertNotEqual(first, config.read_bytes())
            self.assertEqual(session.read_text(), 'queued')
            secret = os.environ['ARIA2_TURBO_SECRET']
            self.assertIn('rpc-secret=' + secret, config.read_text())
            with patch.object(rpc_client.LOCAL, 'open', return_value=io.BytesIO(b'{"result":[]}')) as send:
                self.assertEqual(rpc_client.call('aria2.tellActive', [['gid']]), [])
                req = send.call_args.args[0]
                self.assertEqual(json.loads(req.data)['params'], ['token:' + secret, ['gid']])
