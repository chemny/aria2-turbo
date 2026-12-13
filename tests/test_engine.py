"""Offline regression tests. All writes go to a private temporary directory."""
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'engine'))
import engine as e

# The Windows-only lock is used in __main__ only.
with patch.dict(sys.modules, {'msvcrt': Mock()}):
    import queue_worker as worker


class EngineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = hashlib.shake_256(b'range').digest(1025)
        self.meta = dict(size=len(self.data), sha=hashlib.sha256(self.data).hexdigest(),
                         url='https://example.invalid/file', tag='"version"')
        self.dst = self.root / 'file'
        self.job = e.Job(self.meta, self.dst)
        self.part = self.job.parts[0]

    def test_thresholds_and_seed(self):
        self.assertEqual(e.LEVELS, tuple(2_000_000_000 >> i for i in range(8)))
        self.assertEqual(e.tier(15_624_999), 0)
        for size in (15_625_000, 20_800_484_632, 1_000_000_001):
            spans = e.seed(size)
            self.assertEqual(len(spans), 2 if size == 15_625_000 else 16)
            self.assertEqual([0] + [b for a,b,_ in spans],
                             [a for a,b,_ in spans] + [size])

    def test_scheduler_and_resume(self):
        p = self.part
        p.update(status='running')
        p.account(0, 50)
        p.account(25, 65)
        self.assertEqual(p.count, 65)
        self.job.phase = "active"
        p.future = Mock()
        p.future.done.return_value = False
        pool = Mock()
        other = e.Job(self.meta, self.root / 'second')
        with patch.object(e, 'LEVELS', (64,)):
            e.tick([self.job, other], pool, None, limit=2)
            self.assertIs(pool.submit.call_args.args[0].__self__, other.parts[0])
            self.assertEqual(len(self.job.parts), 1)
            e.tick([self.job], pool, None, limit=2)
            child = self.job.parts[1]
            self.assertEqual(child.lo, 545)
            child.update(status='running')
            child.account(0, 16)
            self.assertIsNotNone(self.job.split(child))
            p.update(tries=1)
            self.assertIsNone(p.candidate())
        self.assertEqual(sum(x.owned for x in self.job.parts), len(self.data))
        for x in self.job.parts:
            buf = bytearray(self.data[x.lo:x.lo+x.size])
            for a,b in x.holes:
                buf[a:b] = bytes(b-a)
            x.path.write_bytes(buf)
            x.update(status='done', digest=e.digest(x.path))
        restored = e.Job(self.meta, self.dst)
        self.assertEqual(restored.layout, self.job.layout)
        self.assertTrue(all(x.count == x.owned for x in restored.parts))
        restored.assemble()
        self.assertEqual(restored.phase, 'complete')
        self.assertEqual(self.dst.read_bytes(), self.data)
        child.path.write_bytes(bytes(child.size))
        self.assertEqual(e.Job(self.meta, self.dst).parts[1].saved['status'], 'pending')

    def test_refuse_unsafe_publish(self):
        self.part.path.write_bytes(bytes(len(self.data)))
        self.job.assemble()
        self.assertEqual(self.job.phase, 'pending')
        self.assertFalse(self.dst.exists())
        self.part.path.write_bytes(self.data)
        self.dst.write_bytes(b'original')
        self.job.assemble()
        self.assertEqual(self.dst.read_bytes(), b'original')
        with self.assertRaisesRegex(ValueError, 'identity'):
            e.Job(dict(self.meta, sha='0'*64), self.dst)

    def test_interrupt_backoff(self):
        p = self.part
        p.update(status='running')
        with patch.object(e.time, 'time', return_value=100):
            for i, delay in enumerate((30, 120, 300)):
                p.update(status='running', tries=i)
                saved = e.Job(self.meta, self.dst).parts[0].saved
                self.assertEqual((saved['status'], saved['due']), ('retry', 100+delay))
            p.update(tries=3)
            p.retry('timeout')
            self.assertEqual(p.saved['status'], 'pending')
        p.path.write_bytes(b'incomplete')
        p.update(status='running', tries=0)
        self.assertEqual(e.Job(self.meta, self.dst).parts[0].saved['status'], 'pending')

    def test_capacity(self):
        rows = [{'connections': str(n)} for n in (0, 8, 9)]
        with patch('rpc_client.call', return_value=rows):
            self.assertEqual(worker.capacity(), 12)
        with patch('rpc_client.call', side_effect=OSError):
            self.assertEqual(worker.capacity(), 0)

    def test_registration(self):
        meta = dict(self.meta, size=15_625_000)
        url = meta['url']
        with patch.object(worker, 'QUEUE', self.root / 'queue'), \
             patch.object(worker.os.path, 'isreserved', return_value=False, create=True), \
             patch.object(worker, 'probe', return_value=meta), \
             patch.object(worker.shutil, 'disk_usage') as usage:
            usage.return_value.free = 3*meta['size'] + 512*e.M - 1
            submit = lambda: worker.register(url, self.root, 'new.bin', meta['sha'])
            self.assertEqual(submit(), 'standard')
            usage.return_value.free += 1
            self.assertEqual(worker.register(url, self.root, 'new.bin', ''), 'standard')
            ticket = submit()
            self.assertRegex(ticket, '^range-[a-f0-9]{24}$')
            self.assertEqual(submit(), ticket)
            self.assertEqual(len(list(worker.QUEUE.glob('*.json'))), 1)

    def test_adapter_delegation_and_limits(self):
        server = e.Server(('127.0.0.1', 0), e.Adapter).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        server.routes['/piece'] = self.part
        self.part.holes = [(4, 8)]
        request = Request(f'http://127.0.0.1:{server.server_port}/piece',
                          headers={'Range': 'bytes=2-10'})
        opener = build_opener(ProxyHandler({}))
        def source(meta, a, b):
            return io.BytesIO(self.data[a:b+1])
        with patch.object(e, 'section', side_effect=source) as read:
            with opener.open(request, timeout=3) as response:
                self.assertEqual(response.status, 206)
                self.assertEqual(response.read(), self.data[2:4]+bytes(4)+self.data[8:11])
            self.assertEqual([x.args[1:] for x in read.call_args_list], [(2,3),(8,10)])
        for n, total in [(8,8), (0,128)]:
            with server.lock:
                self.part.opened, server.opened = n, total
            with self.assertRaises(HTTPError) as err:
                opener.open(request, timeout=3)
            err.exception.close()
            self.assertEqual(err.exception.code, 503)

    def test_invalid_range_responses(self):
        valid = {'Content-Range': 'bytes 0-2/1025', 'Content-Length': '3',
                 'ETag': self.meta['tag']}
        for code, headers in [(200, {}), (206, {'ETag':'"other"'}),
                              (206, {'Content-Length':'9'}), (206, {'Content-Encoding':'gzip'}),
                              (206, {'Content-Range':'bytes 1-3/1025'})]:
            response = Mock(status=code, headers=valid | headers)
            with patch.object(e.web, 'urlopen', return_value=response), self.assertRaises(ValueError):
                e.section(self.meta, 0, 2)
            response.close.assert_called_once()
