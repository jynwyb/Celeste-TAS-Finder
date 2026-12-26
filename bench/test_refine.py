"""Offline tests for the long-budget runner. No game installation required."""
import json
import sqlite3
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'finder'))
import refine
import refine_worker as worker
from rejoin import Move, T, anchor_batch, matched_events, phase, scoped, verdict


def anchors(H, ref, x, e, m, hi, radius):
    return list(anchor_batch(H, ref, [(m,x)], e, hi, radius))


def trace(n, events):
    return dict(ok=True, count=n, time=n*T, times=[i*T for i in range(1, n+1)],
                frames=[[i, i, 1, 1, 0, 'Normal', 1, True] for i in range(1, n+1)],
                events=events, terminal=True, stop='cutscene', detail='Heart',
                chapterTime=(100+n)*T, fileDelta=n*T)


class RejoinTest(unittest.TestCase):
    def setUp(self):
        self.H = ['1,'+k for k in 'LRUDJKXKJGVRUDL']
        self.ref = trace(15, [[6, 'room', 'A'], [8, 'entered', 'A']])
        self.new = trace(8, [[5, 'room', 'A'], [7, 'entered', 'A']])
        self.m = Move(2, 5, ['1,U', '1,V'], 'merge')

    def test_late_entry_and_shifted_first_input(self):
        p = phase(self.ref, self.new, 2, self.m)
        self.assertEqual((p['entry'], p['ld'], p['post'], p['drift']), (-1,1,2,2))
        edits = anchors(self.H, self.ref, self.new, 2, self.m, 12, 3)
        self.assertEqual(edits[0].kind, 'entered')
        self.assertEqual(edits[0].apply(self.H, 2), self.m.apply(self.H, 2)[:7]+self.H[8:])
        self.assertEqual(edits[0].shift, 1)  # not a fixed-length splice
        for m in edits:
            self.assertEqual(m, Move.load(m.record()))
            self.assertTrue(scoped(self.H, m.apply(self.H), 2, 12))

    def test_unknown_incomplete_and_bad_route(self):
        wrong = dict(self.new, events=[[1,'room','X'], [3,'entered','X'], *self.new['events']])
        self.assertEqual(list(matched_events(self.ref, wrong, 2)), [])
        self.assertIsNone(phase(self.ref, wrong, 2, self.m)['entry'])
        short = trace(1, [])
        self.assertIsNone(phase(self.ref, short, 2, self.m)['ld'])
        self.assertEqual(anchors(self.H, self.ref, short, 2, self.m, 15, 3), [])
        with self.assertRaises(ValueError):
            phase(self.ref, dict(self.new, events=[[9,'room','A']]), 2, self.m)

    def test_freeze_and_repeated_ordinal(self):
        x = dict(self.new, times=[t-T for t in self.new['times']], time=self.new['time']-T)
        p = phase(self.ref, x, 2, self.m)
        self.assertEqual((p['entry'], p['ld'], p['post']), (0,2,2))
        both = [[1,'room','A'], [1,'entered','A'], *self.ref['events']]
        self.assertEqual(list(matched_events(dict(self.ref,events=both), self.new, 2)),
                         [('room',6,5),('entered',8,7)])

    def test_both_boundaries_guarded(self):
        # The event matches at 8 but the old copied cursor has consumed 10.
        for hi, radius in [(9, 2), (10, 1), (6, 10)]:
            edits = anchors(self.H, self.ref, self.new, 2, self.m, hi, radius)
            self.assertNotIn('entered', [m.kind for m in edits])
        self.assertFalse(scoped(self.H, self.H[:-1], 2, 12))
        self.assertFalse(scoped(self.H, self.H[1:], 2, 12))
        self.assertTrue(scoped(self.H, self.H[:2]+self.H[12:], 2, 12))
        with self.assertRaises(ValueError):
            self.m.apply(self.H, 3)

    def test_terminal_verdict_is_not_input_length(self):
        keys = self.H[:4]+['1']+self.H[4:]
        good = trace(14, self.ref['events'])
        check = lambda y: verdict(self.H, keys, self.ref, y, 2, 12)
        self.assertEqual(check(good), (T,T))
        for change in [dict(ok=False), dict(terminal=False), dict(stop='death'), dict(events=[]),
                       dict(events=good['events']+[[13,'death','A']]), dict(chapterTime=0), dict(detail='Other')]:
            self.assertIsNone(check(dict(good, **change)))
        self.assertEqual(check(dict(good, fileDelta=17*T)), (T,-2*T))

    def test_outside_actual_room_not_just_input_limits(self):
        events = self.ref['events']+[[12,'room','B'], [13,'entered','B']]
        ref = dict(self.ref, events=events)
        shifted = trace(14, [[7,'room','A'], *events[1:]])
        self.assertIsNone(verdict(self.H, self.H, ref, shifted, 5, 11, {'rooms':['A']}))


class ResumeTest(unittest.TestCase):
    def test_roll_back_failed_native_batch_and_resume(self):
        class Pool:
            fail = True
            def map(self, fn, jobs):
                if fn is worker.generate:
                    return [([Move(1,3,['1,J'],'merge')], dict(steps=5)) for _ in jobs]
                if self.fail:
                    raise RuntimeError('native interruption')
                return [dict(hits=[], rows=[], parents=[], waiting=[], counts={'short':len(m)}) for _,m,_,_ in jobs]
        with TemporaryDirectory() as tmp, sqlite3.connect(':memory:') as db:
            z = SimpleNamespace(out=Path(tmp), batch=2, seed=0, steps=5, max_steps=100, short=3, timing=0, full=2, lo=1, hi=3)
            w = worker.Window(dict(room='A', wins=[{'a':1}]), [1,2], 9, None, '')
            ctx = worker.Context(['1']*10, trace(10, []), [w], z, None)
            state = refine.restore(db,'abc',[w])
            pool = Pool()
            with self.assertRaises(RuntimeError):
                refine.batch(ctx, db, pool, state)
            self.assertEqual(db.execute('SELECT count(*) FROM seen').fetchone()[0], 0)
            self.assertEqual(refine.restore(db,'abc',[w])['rounds'], 0)
            pool.fail = False
            with patch('builtins.print'):
                refine.batch(ctx, db, pool, state)
                resumed = refine.restore(db,'abc',[w])
                self.assertEqual(state, resumed)
                refine.batch(ctx, db, pool, resumed)
            self.assertEqual(resumed['counts'], {'steps':20,'short':1})
            self.assertEqual(resumed['stats'][0]['visits'], 4)
            self.assertEqual(json.loads((z.out/'结果.json').read_text())['gain'], 0)
            with self.assertRaises(ValueError):
                refine.restore(db,'changed',[w])

    def test_repair_is_pinned_and_favors_multiple_tradeoffs(self):
        m = Move(5, 10, ['1,J']*3, 'merge')
        candidates = []
        for j in range(6):
            p = dict(entry=10-j*3, distance=0, drift=0, ld=0, pivot=12+5*j)
            parent = worker.parent_record(dict(move=m,phase=p,count=50+j,live=True), 1, 50)
            self.assertEqual(parent['survived'], 53+j)
            candidates.append(parent)
        chosen = worker.archive(candidates)
        self.assertEqual(len(chosen), 4)
        self.assertEqual(chosen[-1]['phase']['entry'], -5)
        self.assertFalse(worker.archive([dict(parent, phase=dict(p,pivot=48))]))
        H = ['1,R']*51
        H[17] = '1,F,23'
        root = chosen[0]
        self.assertTrue(m.seam <= root['left'] <= root['pivot'] < root['right'] <= 50+m.shift)
        for _ in range(2):
            children = list(worker.repairs(H, [root], 8, 42))
            self.assertEqual(len(children), 8)
            for child, _, _ in children:
                keys = child.apply(H)
                self.assertTrue(scoped(m.apply(H), keys, root['left'], root['right']))
                self.assertEqual(keys[17+m.shift], '1,F,23')
            root = worker.archive([dict(root, move=children[0][0].record())])[0]

    def test_start_room_is_part_of_benchmark(self):
        keys = ['1']*9
        old, new = trace(9, []), trace(8, [])
        q = dict(rooms=['a'],room_index=[0,0])
        self.assertEqual(verdict(keys, keys[:-1], old, new, 0, 9, q), (T,T))
        self.assertIsNone(verdict(keys, keys[:-1], old, dict(new,count=9), 0, 9, q))

    def test_batch_missing_answer_not_scored_as_death(self):
        sim = SimpleNamespace(ask=lambda q: dict(ok=True, results=[]))
        with patch.object(worker, 'ctx', SimpleNamespace(args=SimpleNamespace(ch='8B')), create=True):
            with self.assertRaises(RuntimeError):
                list(worker.replay(sim, [['1']], {}, 'short'))
