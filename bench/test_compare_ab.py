"""Accounting checks for the paired practice runner."""
import json
import sqlite3
import unittest
import zlib
from pathlib import Path
from tempfile import TemporaryDirectory

from bench.compare_ab import ABLATIONS, QUOTAS, match_work, summarize, treatment


class CompareTest(unittest.TestCase):
    def test_same_two_cost_limits_exclude_a_late_win(self):
        a = dict(steps=90, tail_steps=10, native_inputs=130,
                 batches=[(50,80,0), (100,130,1)])
        b = dict(steps=90, tail_steps=40, native_inputs=100,
                 batches=[(90,70,2), (130,100,3)])
        match_work([a,b])
        self.assertEqual((a['matched_rounds'],a['matched_gain']), (1,0))
        self.assertEqual((b['matched_rounds'],b['matched_gain']), (1,2))

    def test_status_and_budget_come_from_committed_trials(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)/'G00'
            folder.mkdir()
            folder.with_suffix('.log').write_text('real\t1m2.125s\n')
            budget = dict(QUOTAS, seed=3, steps=100, batch=1, rounds=1)
            metrics = dict(steps=90,tail_steps=30)
            counts = dict(short=3,full=2,short_inputs=10,full_inputs=50)
            trial = dict(index=0,visit=0,options=dict(seed=3,steps=100))
            rows = [dict(stage='short', kind='cross_probe', entry=None, carry=1,
                         full_stop='death',full_count=100,shift=-1),
                    dict(stage='repair',repair_stage=2,kind='repair',entry=1,
                         full_stop='death',full_count=101,shift=0)]
            blob = zlib.compress(json.dumps(dict(metrics=metrics,counts=counts,trial=trial,
                                                  rows=rows,hits=[])).encode())
            db = sqlite3.connect(folder/'refine.sqlite3')
            db.execute('create table trials(round,slot,detail)')
            db.execute('insert into trials values(0,0,?)', (blob,))
            db.commit()
            db.close()
            settings = dict(QUOTAS, batch=1, seed=3, steps=100, repair_stages=5, **treatment('ab'))
            summary = dict(algorithm='ab',rounds=1,settings=settings,counts=counts|metrics,gain=0,file_gain=0)
            (folder/'结果.json').write_text(json.dumps(summary))
            row = summarize(folder,'ab',budget)
            self.assertEqual(row['batches'], [(120,60,0)])
            self.assertEqual(row['seconds'], 62.125)
            self.assertEqual(row['leading_full'],2)
            self.assertEqual(row['repeated_deaths'],1)
            self.assertEqual(row['rolled'],1)
            for arm in ABLATIONS[:-1]:
                with self.assertRaises(ValueError):
                    summarize(folder,arm,budget)
            for change in (dict(seed=2),dict(full=1),dict(rounds=2),dict(steps=110)):
                with self.assertRaises(ValueError):
                    summarize(folder,'ab',budget|change)
