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
import continuation
import portfolio
import refine_worker as worker
from rejoin import Move, T, align_wait, anchor_batch, matched_events, phase, scoped, verdict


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

    def test_align_before_boundary_only_for_identical_suffix(self):
        H = ['1,R']*10 + ['1']*40 + ['1,U']
        m = Move(3,7,['1,J']*3,'length')
        # Reference entry 45. Actual entry 42, two rows early after accounting for shift.
        p = dict(drift=-2, age=4, entry=2, ld=0)
        fixed = align_wait(H,m,p,46,30,6)
        self.assertEqual(fixed.apply(H), m.apply(H)[:42] + H[45:])
        self.assertTrue(scoped(H, fixed.apply(H), 3, 30))
        self.assertEqual((fixed.shift,fixed.b), (-3,30))
        self.assertIsNone(align_wait(H,m,p,46,30,1))
        self.assertIsNone(align_wait(H,m,dict(p,ld=2),46,30,6))
        for changed in [H[:33]+['1,J']+H[34:], ['1,P,N,T']*51, ['1,A:0:1']*51]:
            self.assertIsNone(align_wait(changed,m,p,46,30,6))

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
                return [dict(hits=[], rows=[], parents=[], waiting=[], counts={'short':len(m)}) for _,m,_,_,_ in jobs]
        with TemporaryDirectory() as tmp, sqlite3.connect(':memory:') as db:
            z = SimpleNamespace(out=Path(tmp), batch=2, seed=0, steps=5, max_steps=100, short=3, timing=0, full=2, lo=1, hi=3,
                                cross_rooms=0, explore_pct=0)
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
            parent = worker.rolling_parent(dict(move=m,phase=p,count=50+j,live=True), 1, 50, 5)
            self.assertEqual(parent['survived'], 53+j)
            candidates.append(parent)
        chosen = worker.archive(candidates)
        self.assertEqual(len(chosen), 4)
        self.assertEqual([r['phase']['entry'] for r in chosen],[10,7,4,1])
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


class FeedbackTest(unittest.TestCase):
    def test_siblings_charge_once_and_progress_resets(self):
        state = {}
        for visit in range(8):
            shift = -visit
            row = dict(entry=1, death_at=210+shift, shift=shift, hazard='A')
            portfolio.observe(state, dict(visit=visit, profile='ab'), gain=0, early=20, alive=20,
                              novelty=20, steps=100, entry=1, rows=[row]*20, hi=300)
            if visit == 0:
                self.assertEqual(state['penalty'], 0)
            self.assertLessEqual(state.get('repeats', 0), visit)
        self.assertLessEqual(len(state['hazards']), 6)
        self.assertGreater(state['penalty'], state['reward'])
        clean = dict(visits=8, reward=2)
        # Still explored even at maximum penalty.
        choices = portfolio.choose([state, clean], 8, 0, 100, 100)
        self.assertEqual(choices[0]['index'], 1)
        self.assertIn(0, [t['index'] for t in choices])
        self.assertTrue(portfolio.feedback(state, [dict(row, death_at=250+shift)], 300, False))
        self.assertEqual((state['penalty'], state['frontier']), (0, 250))

    def test_different_hazard_and_recovery(self):
        s = {}
        row = dict(entry=3, death_at=100, shift=0, hazard='spike')
        for hazard in ('spike', 'spinner', 'fire'):
            portfolio.feedback(s, [dict(row, hazard=hazard)], 125, False)
        self.assertEqual(s['penalty'], 0)
        portfolio.feedback(s, [row], 125, False)
        self.assertGreater(s['penalty'], 0)
        self.assertTrue(portfolio.feedback(s, [dict(entry=2, checkpoint_gain=0)], 125, False))
        self.assertEqual(s['penalty'], 0)
        self.assertFalse(portfolio.feedback(s, [dict(entry=2, checkpoint_gain=0)], 125, False))

    def test_short_deaths_do_not_outvote_successful_long_tests(self):
        s = {}
        death = dict(entry=None, death_at=10, shift=0, hazard='A')
        rows = [death]*10 + [dict(entry=0,full_stop='cutscene',checkpoint_gain=0)]*3
        for _ in range(4):
            portfolio.feedback(s,rows+[dict(death,full_stop='death')],100,False)
        self.assertEqual(s['penalty'],0)
        for _ in range(4):
            portfolio.feedback(s,rows+[dict(death,entry=1,full_stop='death')],100,False)
        self.assertGreater(s['penalty'],0)


class RollingTest(unittest.TestCase):
    def test_new_obstacle_or_stay_pinned(self):
        H = ['1,R']*120
        def candidate(m, count, live=False):
            return dict(move=m, phase=dict(entry=1, drift=0, ld=1, distance=2, pivot=None),
                        live=live, count=count, log={'stop':'done' if live else 'death'})
        m = Move(10, 16, ['1,J']*4, 'merge')
        first = worker.rolling_parent(candidate(m, 35), 5, 98, 2)
        root = worker.archive([first])[0]
        child = next(worker.repairs(H, [root], 6, 11))[0]
        for count, live, limit in [(39,False,2), (70,True,2), (70,False,1)]:
            p = worker.rolling_parent(candidate(child,count,live), 5, 98, limit, root)
            self.assertEqual((p['pivot'],p['chain']), (root['pivot'],[]))
        p = worker.rolling_parent(candidate(child,70), 5, 98, 2, root)
        second = worker.archive([json.loads(json.dumps(p))])[0]
        self.assertGreaterEqual(second['left'], root['right'])
        self.assertEqual(len(second['chain']), 1)
        for edit, _, _ in worker.repairs(H, [second], 6, 42):
            self.assertEqual(edit.shift, -2)
            self.assertTrue(scoped(child.apply(H), edit.apply(H), second['left'], second['right']))
            self.assertTrue(scoped(H, edit.apply(H), 10, 98))
        bad = dict(second, chain=[[8, 9, second['left']+1]])
        with self.assertRaises(ValueError):
            list(worker.repairs(H, [bad], 6, 42))

    def test_two_waves_share_quota_and_verify_from_start(self):
        H = ['1,R']*100
        args = SimpleNamespace(ch='8B', lo=5, hi=95, repair_stages=3, repair=8,
                               full=2, lookahead=120, anchors=0, radius=6, no_resync=False, start='origin')
        win = worker.Window(dict(e=0), [], 99, None, 'checkpoint')
        ctx = worker.Context(H, trace(100, []), [win], args, None)
        trial = dict(index=0, visit=0, options={'seed':15})
        waves = []
        def play(sim, sequences, counts, stage, **kw):
            if not sequences:
                return
            waves.append(stage)
            for seq in sequences:
                counts[stage] += 1
                self.assertTrue(scoped(H, seq, 5, 95))
                if stage=='short' or (stage=='repair' and waves.count('repair')==1):
                    n = 30 if stage=='short' else 70
                    yield dict(trace(n, [[n,'death','A']]), terminal=False,stop='death')
                else:
                    yield trace(len(seq), [])
        with patch.object(worker, 'ctx', ctx, create=True), patch.object(worker, 'replay', play), \
                patch.object(worker, 'Sim') as sim:
            result = worker.evaluate((trial, [Move(8,10,['1,J'],'merge')], [], None, []))
        counts = result['counts']
        self.assertEqual(counts['repair'], 8)
        self.assertEqual(counts['repair_stage_1'] + counts['repair_stage_2'], 8)
        self.assertGreater(counts['repair_stage_2'], 0)
        self.assertEqual(counts['full'], 2)
        self.assertEqual(counts['verify'], counts['wins'])
        self.assertGreater(counts['wins'], 0)
        self.assertEqual(sim.call_args.args[0], 'origin')
        self.assertTrue(result['waiting'])
        for r in result['waiting']:
            self.assertEqual(1+len(r['root']['chain']), r['log']['repair_stage'])
        # A deferred long replay must retain the original pinned interval.
        deferred = json.loads(json.dumps(result['waiting'][0]))
        def late_failure(sim, sequences, counts, stage, **kw):
            for seq in sequences:
                self.assertEqual(stage, 'full')
                yield dict(trace(90, [[90,'death','A']]), terminal=False,stop='death')
        with patch.object(worker, 'ctx', ctx, create=True), patch.object(worker, 'replay', late_failure), \
                patch.object(worker, 'Sim'):
            resumed = worker.evaluate((trial, [], [], deferred, []))
        self.assertTrue(resumed['parents'])
        self.assertTrue(all(p['left'] >= deferred['root']['right'] for p in resumed['parents']))


class RoomTreeTest(unittest.TestCase):
    def setUp(self):
        def window(room, entry, start, end, target):
            win = dict(a=start, exitwin=bool(target), taus=list(range(6, end-start)))
            job = dict(room=room, e=entry, planner=4, wins=[win])
            return worker.Window(job, list(range(start-1, end)), end-1, target, room, auxiliary=entry > 0)
        ws = [window('A',0,5,20,25), window('B',25,25,40,45), window('C',45,45,70,None)]
        ref = trace(80, [[20,'room','B'],[25,'entered','B'],[40,'room','C'],[45,'entered','C']])
        # A frozen input is still exported but has no IGT cost.
        ref['times'][20:] = [t-T for t in ref['times'][20:]]
        args = SimpleNamespace(hi=70, cross_rooms=2, timeout=30, explore_pct=20)
        self.ctx = worker.Context(['1,L']*80, ref, ws, args, None)
        continuation.link(ws)
        self.trial = dict(index=0, tree=[1,2], options=dict(steps=15, seed=3))

    def test_tree_limit_and_editable_targets(self):
        c = self.ctx
        for cap, expected in [(0,[]), (1,[1]), (2,[1,2]), (8,[1,2])]:
            c.args.cross_rooms = cap
            self.assertEqual(continuation.tree(c, 0), expected)
        c.args.hi = 45
        self.assertEqual(continuation.tree(c, 0), [1])
        c.args.hi = 70
        c.windows[2].job['wins'][0]['taus'] = []
        self.assertEqual(continuation.tree(c, 0), [1])
        c.windows[0].job['wins'][0]['exitwin'] = False
        self.assertEqual(continuation.tree(c, 0), [])

    def test_one_job_keeps_origin_and_uses_last_room_join(self):
        calls = []
        def run(argv, **kwargs):
            job = json.loads(argv[1].read_text())
            calls.append(job)
            self.assertEqual(job['room'], 'C')
            self.assertEqual([(p['room'],p['nextRoom'],p['exitEnd'],p['entryEnd'],p['transitionIGT'])
                              for p in job['prefix']], [('A','B',20,25,4),('B','C',40,45,5)])
            argv[2].write_text(json.dumps(dict(w=0, tau=6, off=.25, lead=1, inputs=['45,R'])))
            return self.reply(2)
        with patch.object(worker, 'ctx', self.ctx, create=True), patch.object(worker.subprocess, 'run', run):
            moves, counts = worker.generate(self.trial)
        self.assertEqual(len(calls), 1)
        self.assertEqual(moves, [Move(5,51,['1,R']*45,'tree',.25)])
        self.assertEqual((counts['steps'],counts['tree_steps'],counts['tree_hops']), (15,15,2))

    @staticmethod
    def reply(hops):
        row = dict(window=0, planner=4, limit=15, steps=15, beam_steps=11, open_steps=4, tail_steps=2,
                   timeout=False, tree_hops=hops, tree_reached=hops, tree_crossings=5)
        return SimpleNamespace(returncode=0, stdout='{"w":0,"good":0}', stderr='[route] '+json.dumps(row))

    def test_single_and_truncated_jobs_keep_single_room_semantics(self):
        for path in ([], [1,2]):
            def run(argv, **kwargs):
                job = json.loads(argv[1].read_text())
                if 'prefix' in job:
                    return SimpleNamespace(returncode=0, stdout='{"w":0,"err":4}', stderr='')
                argv[2].write_text(json.dumps(dict(w=0, tau=6, off=.25, lead=1, inputs=['5,R'])))
                return self.reply(0)
            with patch.object(worker, 'ctx', self.ctx, create=True), patch.object(worker.subprocess, 'run', run):
                moves, counts = worker.generate(dict(self.trial, tree=path))
            self.assertEqual(moves, [Move(5,11,['1,R']*5,'merge',.25)])
            self.assertNotIn('tree_trials', counts)
            self.assertEqual(bool(counts.get('tree_truncated')), bool(path))

    def test_relay_keeps_its_verified_prefix(self):
        prefix = Move(5,25,['1,L']*19,'cross')
        branch = dict(dest=1, offset=0, prefix=prefix.record(), player={})
        def run(argv, **kwargs):
            job = json.loads(argv[1].read_text())
            self.assertNotIn('prefix', job)
            self.assertEqual(job['wins'][0]['continuation']['previous'], 'L')
            argv[2].write_text(json.dumps(dict(w=0, tau=8, off=.25, lead=1, inputs=['7,R'])))
            return self.reply(0)
        with patch.object(worker, 'ctx', self.ctx, create=True), patch.object(worker.subprocess, 'run', run):
            moves, counts = worker.generate(dict(self.trial, tree=[], branch=branch))
        self.assertEqual(moves, [Move(5,33,prefix.keys+['1,R']*7,'cross',.25)])
        self.assertEqual(counts['cross_trials'], 1)
        self.assertNotIn('tree_trials', counts)

    def test_realized_gain_can_outweigh_late_entry(self):
        def candidate(entered, gain):
            p = dict(entry=None, carry=entered, ld=gain, drift=None, distance=0, tree_hops=1)
            return dict(move=Move(5,51,['1,R']*45,'tree'), phase=p)
        late = candidate(-1, 2)
        early = candidate(2, 1)
        self.assertEqual(worker.rank([early, late]), [late, early])
        # The legacy relay still guards its previously verified head start.
        for row in (early, late):
            del row['phase']['tree_hops']
        self.assertEqual(worker.rank([late, early]), [early, late])

    def test_only_calibration_can_retry_a_shorter_course(self):
        def run(argv, **kwargs):
            job = json.loads(argv[1].read_text())
            if len(job['prefix']) == 2:
                return SimpleNamespace(returncode=0, stdout='{"w":0,"err":4}', stderr='')
            self.assertEqual(job['room'], 'B')
            argv[2].write_text('')
            return self.reply(1)
        with patch.object(worker, 'ctx', self.ctx, create=True), patch.object(worker.subprocess, 'run', run):
            moves, counts = worker.generate(self.trial)
        self.assertEqual((moves, counts['tree_hops'], counts['steps'], counts['tree_truncated']), ([],1,15,1))
        for reply in (self.reply(0), self.reply(2)):
            if json.loads(reply.stderr[8:])['tree_hops']:
                reply.stdout = '{"w":0,"err":4}'
            with patch.object(worker, 'ctx', self.ctx, create=True), \
                    patch.object(worker.subprocess, 'run', return_value=reply) as run:
                with self.assertRaises(RuntimeError):
                    worker.generate(self.trial)
                run.assert_called_once()


class ContinuationTest(unittest.TestCase):
    def setUp(self):
        self.w = worker.Window(dict(e=0,wins=[dict(a=5)]), [], 19, 25, 'original')
        self.dest = worker.Window(dict(e=25,room='B',wins=[dict(a=25)]), list(range(24,70)), 70, 75, 'B')
        self.ctx = worker.Context(['1,L']*90, trace(90, [[20,'room','B'],[25,'entered','B']]),
                                  [self.w,self.dest], SimpleNamespace(hi=72), None)
        continuation.link(self.ctx.windows)
        self.move = Move(5, 12, ['1,J']*4, 'merge')
        self.replay = dict(trace(26, [[17,'room','B'],[22,'entered','B']]), room='B',
                           player={'StateMachine.State':0, 'Speed':[1,0], 'Position':[26,1], 'Dashes':1},
                           stop='done', terminal=False)

    def test_cross_room_uses_replayed_prefix_and_leaves_one_frame(self):
        branch = continuation.capture(self.ctx, self.w, self.move, self.replay, 0, 0)
        self.assertEqual((branch['bank'],branch['offset'],branch['dest']), (3,4,1))
        trial = dict(options=dict(steps=100,seed=7),visit=2)
        continuation.schedule(trial,[branch],[{},{}])
        self.assertEqual(trial['options']['lead'], -2)
        self.assertEqual(trial['options']['steps'],100)
        job = dict(e=25,wins=[dict(a=25,taus=list(range(6,46)))])
        prefix = continuation.start(job,branch)
        self.assertEqual(prefix.keys, self.move.apply(self.ctx.H)[5:26])
        self.assertEqual((prefix.a,prefix.b,prefix.seam), (5,29,26))
        self.assertEqual(job['wins'][0]['continuation']['previous'], 'L')
        self.assertGreaterEqual(min(job['wins'][0]['taus']),12)
        self.assertEqual(continuation.retain([branch]*10),[branch])

    def test_no_handoff_with_wrong_room_unknown_clock_or_outside(self):
        for bad in (dict(room='A'), dict(transitioning=True), dict(player=None),
                    dict(events=[[17,'room','C'],[22,'entered','B']]),
                    dict(stop='death'),dict(time=self.replay['time']+1)):
            self.assertIsNone(continuation.capture(self.ctx,self.w,self.move,
                                                  dict(self.replay,**bad),0,0))
        self.ctx.args.hi=28
        self.assertIsNone(continuation.capture(self.ctx,self.w,self.move,self.replay,0,0))
        continuation.link([self.w])
        self.assertIsNone(self.w.successor)

    def test_only_a_new_transition_counts_as_another_lead(self):
        p = phase(self.ctx.ref, self.replay, 0, self.move, continued_from=25)
        self.assertEqual(p['carry'], 3)
        self.assertIsNone(p['entry'])
        ref = trace(90, self.ctx.ref['events'] + [[35,'room','C'], [40,'entered','C']])
        replay = trace(44, self.replay['events'] + [[34,'room','C'], [39,'entered','C']])
        p = phase(ref, replay, 0, self.move, continued_from=25)
        self.assertEqual((p['carry'],p['entry']), (3,1))

    def test_intermediate_prefix_requires_observed_live_progress(self):
        self.ctx.args.repair_stages=3
        branch = continuation.capture(self.ctx,self.w,self.move,self.replay,0,0)
        later = worker.Window(dict(e=25,room='B',wins=[dict(a=55)]),list(range(54,71)),70,75,'B')
        self.ctx.windows.append(later)
        move = Move(5,44,['1,J']*36,'cross')
        point = continuation.milestone(self.ctx,branch,move,70)
        self.assertEqual(point,(2,6,61))
        replay = dict(self.replay | trace(58,self.replay['events']), stop='done',terminal=False)
        p = phase(self.ctx.ref, replay, 0, move, continued_from=25)
        advanced = continuation.advance(self.ctx,branch,point,move,replay,p,0)
        self.assertEqual((advanced['hops'],advanced['stage'],advanced['bank']), (1,1,3))
        prefix = Move.load(advanced['prefix'])
        self.assertEqual(prefix.apply(self.ctx.H),move.apply(self.ctx.H))
        self.assertIsNone(continuation.advance(self.ctx,branch,point,move,dict(replay,stop='death'),p,0))
        self.assertIsNone(continuation.advance(self.ctx,branch,point,move,replay,dict(p,ld=0),0))
        self.assertIsNone(continuation.milestone(self.ctx,branch,move,60))
        self.assertIsNone(continuation.milestone(self.ctx,dict(branch,stage=2),move,70))

    def test_probe_quota_and_refill(self):
        strict = [Move(1,i+2,['1,L'],'merge') for i in range(12)]
        probes = [Move(2,i+3,['1,R'],'cross_probe') for i in range(12)]
        accept = lambda m: m.b != 4
        chosen = refine.proposals(probes+strict,10,20,accept)
        self.assertEqual(sum(m.kind=='merge' for m in chosen), 8)
        self.assertEqual(len(chosen), 10)
        self.assertTrue(all(accept(m) for m in chosen))
        self.assertEqual(refine.proposals(strict,10,20,accept), [m for m in strict if accept(m)][:10])
        self.assertEqual(len(refine.proposals(strict[:2]+probes,10,20,accept)),10)
        self.assertEqual(refine.proposals(strict+probes,10,0,accept), [m for m in strict if accept(m)][:10])
