"""Tests of the adapter's TAS format and acceptance criteria. No game required."""
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/'native'), str(ROOT/'finder')]

import cli
import core
import paths
import tasfile


class Checkpoints(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        patcher = patch.object(cli, 'SIM', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, name, obj):
        path = self.root/name
        path.write_text(json.dumps(obj))
        return path

    def test_boot_preserves_real_menu_input(self):
        key = cli.boot(['#! console load 6', '1', '# ignored', 'Add 50', '1,D,J'], True)
        script = self.root/'boot'/(key+'.tas')
        self.assertEqual(script.read_text(), 'console load 6\n1\n1,D,J\n9998\nSaveAndQuitReenter\n1\n')
        with self.assertRaises(ValueError):
            cli.boot(['NotAControl,123'])
        with patch.object(paths, 'NATIVE', True):
            original = ['1,S','1,D,J','SaveAndQuitReenter']
            self.assertEqual(tasfile._menu_fix(original, 1),original)

    def test_checkpoint_order_and_matching_prefix(self):
        key = cli.boot(['console rmx2 3'])
        base = dict(id=key, format=cli.FORMAT, level={'room':'00'})
        start = self.write('start.json', base)
        cp = core.ckpt(start, core.expand(['2,L','1']), self.root/'first.json')
        nested = core.ckpt(cp, core.expand(['2,R,J,C']), self.root/'next.json')
        self.assertEqual(cli.parse_state(nested), (base,['2,L','1','2,R,J,C']))
        (self.root/'boot'/(key+'.tas')).write_text('1')
        with self.assertRaisesRegex(ValueError,'hash mismatch'):
            cli.parse_state(nested)

    def test_protocol_batch_and_failure_reset(self):
        key = cli.boot(['console load 1'])
        good = self.write('start.json',dict(id=key,format=cli.FORMAT,level={'room':'a'}))
        bad = self.write('bad.json',{})
        query = {'inputs':['1,L']}
        cases = [query,{'state':str(good)},query,{'batch':[query,query]}, {'state':str(bad)},query]
        feed = io.BytesIO((''.join(json.dumps(x)+'\n' for x in cases)).encode())
        sink = io.StringIO()
        def fake(msg):
            return dict(ok=True,results=[dict(ok=True,count=1) for _ in msg['batch']])
        with patch.object(cli.sys,'stdin',io.TextIOWrapper(feed)), patch.object(cli.sys,'stdout',sink), \
             patch.object(cli.worker,'call',side_effect=fake) as worker:
            cli.serve()
        results=[json.loads(s) for s in sink.getvalue().splitlines()]
        self.assertEqual([x['ok'] for x in results],[False,True,True,True,False,False])
        self.assertEqual(results[2]['count'],1)
        self.assertEqual(len(results[3]['results']),2)
        self.assertEqual(worker.call_count,2)
