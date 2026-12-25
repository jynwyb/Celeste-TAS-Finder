"""Tests of the adapter's TAS format and acceptance criteria. No game required."""
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/'native'), str(ROOT/'finder'), str(ROOT/'research')]

import cli
import core
import evidence
import paths
import review
import tas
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


class Controls(unittest.TestCase):
    def test_menus_and_dual_bindings(self):
        for source, expected in [('1,R,J,C',{'R','J'}),('1,C',{'O'}),('1,Y,B',{'C'}),
                                 ('1,X,T,B',{'X'}),('1,P,N,T',{'S','N'}),('1',set())]:
            with self.subTest(source=source):
                self.assertEqual(set(review.physical(source)),expected)
        with self.assertRaises(ValueError):
            review.physical('1,B')

    def test_analog_uses_source_angle_or_fails(self):
        token=tas.stick_token(107.83,mode='Precise')
        frame='1,'+token
        self.assertEqual(review.raw_keys(frame, {token:['F','107.83']}),'F,107.83')
        with self.assertRaisesRegex(ValueError,'angle'):
            review.raw_keys(frame,{})

    def test_edit_inside_run_keeps_prefix_and_trailing_lines(self):
        original=core.expand(['5,R','1,K'])
        after=core.expand(['2,R','1,L,J,C','1,R','1,K'])
        doc={'locations':[(1,x) for x in range(5)]+[(2,0)]}
        edit={'原稿下标':[2,4], '旧按键':['2,R'],'新按键':['1,L,J,C']}
        flat=['5,R','1,K']
        result=review.render(flat,doc,original,after,[edit])
        self.assertEqual([s.strip() for s in result],['2,R','1,J,L','1,R','1,K'])
        with self.assertRaises(ValueError):
            review.render(flat,doc,original,after,[edit,edit])
        with self.assertRaises(ValueError):
            review.render(flat,doc,original,after,[dict(edit,旧按键=['2,L'])])


class Acceptance(unittest.TestCase):
    def test_integer_game_time(self):
        self.assertEqual(review.timing(15846*core.T),'4:29.382(15846)')
        self.assertEqual(evidence.clock(16048*core.T),dict(time='4:32.816',frames=16048))
        with self.assertRaises(ValueError):
            review.timing(core.T+1)

    def test_both_clocks_and_route_are_required(self):
        def fact(chapter, file, room='finish', event='heart'):
            return {'chapterTime':{'frames':chapter},'fileTime':{'frames':file},
                    'events':[[chapter,event,'heart']],'room':room,'stop':'cutscene','detail':'heart'}
        base=fact(21,35)
        self.assertEqual(evidence.compare(base,fact(20,35)),dict(chapterTime=1,fileTime=0))
        for row in [fact(21,35),fact(20,36),fact(22,34),fact(20,35,'other'),fact(20,35,event='exit')]:
            with self.subTest(row=row), self.assertRaises(ValueError):
                evidence.compare(base,row)


if __name__=='__main__':
    unittest.main()
