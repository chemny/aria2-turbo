import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'monitor'))
import transfer_view as view
from download_recovery import Recovery
from frontend.layout import render_page


class MonitorTests(unittest.TestCase):
    def test_snapshot_history_and_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / 'history.sqlite3'
            key = 'a'*24
            row = dict(gid='range-'+key, status='active', stage='active', name='item',
                       dir=tmp, path=str(root/'item'), total=200, completed=100,
                       connections=3, speed_bps=10, error='', parts=[{}, {}])

            def publish(at):
                (root/'status.json').write_text(json.dumps(dict(at=at, rows=[row])))

            def rpc(method, params=None):
                return {'aria2.getGlobalStat': {}, 'aria2.tellActive': []}[method]

            with patch.object(view, 'RANGE_ROOT', root), patch.object(view.history, 'DB', db), \
                 patch.object(view, 'BATCH_STATE', root/'batch.json'), \
                 patch.object(view, 'Recovery', lambda: Recovery(root/'recovery.json')):
                publish(1)
                self.assertEqual(view.read_ranges(32)[row['gid']]['status'], 'paused')
                tracker = view.Tracker()
                publish(time.time())
                status = tracker.collect(rpc)
                self.assertEqual(status['pct'], 50)
                self.assertEqual(status['aria2']['num_active'], 1)
                ack = root/(key+'.ack')
                self.assertFalse(ack.exists())
                row.update(status='complete', stage='complete', completed=200)
                publish(time.time())
                tracker.collect(rpc)
                self.assertTrue(ack.exists())
                view.Tracker().collect(rpc)
                connection = sqlite3.connect(db)
                try:
                    rows = connection.execute("SELECT id, bytes FROM downloads WHERE id LIKE 'aria2:range-%'").fetchall()
                    self.assertEqual(rows, [('aria2:'+row['gid'], 200)])
                finally:
                    connection.close()

    def test_render(self):
        page = render_page()
        self.assertNotIn('<!-- shared -->', page)
        self.assertIn('下载监控', page)
        self.assertIn('/api/status', page)
