"""Run paired, fixed-budget practice searches and audit their saved trial logs."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
import tempfile
import zlib
from collections import Counter
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]
PROBLEMS = {p.parent.name.split('_')[0]: p for p in sorted((ROOT/'bench/practice').glob('G*/problem.json'))}
ARCHIVE = '6c7147d00cd2ff7b1e8890216111bbcca37d5a32'
ARMS = ('baseline', 'ab')
ABLATIONS = ('baseline', 'local', 'sync', 'strict', 'ab')
QUOTAS = dict(short=16, timing=3, anchors=8, repair=12, full=6)


def treatment(arm):
    # Add a single feature at each step after the pair of P0 fixes.
    if arm not in ABLATIONS:
        raise ValueError(f'unknown arm: {arm}')
    return dict(cross_rooms=2 if arm in ('strict', 'ab') else 0,
                explore_pct=20 if arm=='ab' else 0, no_resync=arm=='local')


def config(args):
    return dict(seed=args.seed, batch=args.batch, threads=args.threads, rounds=args.rounds,
                steps=args.steps, **{'max-steps': args.steps}, **QUOTAS)


def native_inputs(counts):
    return sum(v for k,v in counts.items() if k.endswith('_inputs'))


def match_work(rows):
    """Compare whole committed batches under common Lite and native input ceilings."""
    lite = min(r['steps']+r['tail_steps'] for r in rows)
    native = min(r['native_inputs'] for r in rows)
    for row in rows:
        batches = row.pop('batches')
        within = [gain for steps,inputs,gain in batches if steps<=lite and inputs<=native]
        row.update(matched_rounds=len(within), matched_gain=within[-1] if within else 0)


def build_baseline(directory):
    """Run the frozen AB implementation against the exact same native setup."""
    rev = subprocess.run(['git', 'archive', ARCHIVE, 'finder', 'cpp'], cwd=ROOT,
                         capture_output=True)
    if rev.returncode:
        raise RuntimeError(f'Archived AB requires Git history including {ARCHIVE}. '
                           'Use a full clone or run --arm ab to test current AB only.')
    subprocess.run(['tar', '-xf', '-'], cwd=directory, input=rev.stdout, check=True)
    for name in ('sim','data','bench','chapters.txt','native'):
        (directory/name).symlink_to(ROOT/name)
    subprocess.run(['g++','-O3','-std=c++17','-ffp-contract=off','-pthread',
                    'cpp/fp.cpp','-o','cpp/fp'], cwd=directory, check=True)


def run(args, arm, name, env, root):
    problem = PROBLEMS[name]
    ch = json.loads(problem.read_bytes())['chapter']
    path = args.out/arm/name
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, 'finder/refine.py', ch, '--benchmark', str(problem),
           '--min', '180', '--out', str(path)]
    for key, v in config(args).items():
        cmd.extend(['--'+key,str(v)])
    if arm != 'baseline':
        policy = treatment(arm)
        cmd.extend(['--cross-rooms', str(policy['cross_rooms']), '--explore-pct', str(policy['explore_pct'])])
        if policy['no_resync']:
            cmd.append('--no-resync')
    env = dict(env, FPBIN=str(root/'cpp/fp'))
    if path.exists():
        raise FileExistsError(f'Use an empty output location for each search: {path}')
    with path.with_suffix('.log').open('x') as log:
        start = time.monotonic()
        subprocess.run(cmd, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
        print(f'real\t{time.monotonic()-start:.3f}s', file=log)


def summarize(path, arm, budget):
    """Aggregate only committed trials. A repeated test still counts against the budget."""
    summary = json.loads((path/'结果.json').read_bytes())
    if summary['rounds'] != budget['rounds'] or ('settings' in summary) != (arm != 'baseline'):
        raise ValueError(f'incomplete or wrong variant: {path}')
    if arm != 'baseline':
        wanted = {k.replace('-','_'):v for k,v in budget.items() if k not in ('rounds','threads')}
        wanted.update(repair_stages=5, **treatment(arm))
        if summary.get('algorithm') != 'ab' or any(summary['settings'].get(k)!=v for k,v in wanted.items()):
            raise ValueError(f'unexpected budget or treatment: {path}')
    totals, metrics = Counter(), Counter()
    last_visit = Counter()
    locations, batches = [], []
    best = (0,0)
    with closing(sqlite3.connect((path/'refine.sqlite3').as_uri()+'?mode=ro', uri=True)) as db:
        for n, (rnd, slot, blob) in enumerate(db.execute(
                'select round,slot,detail from trials order by round,slot')):
            row = json.loads(zlib.decompress(blob))
            trial, met, c = row['trial'], row['metrics'], row['counts']
            idx = trial['index']
            if ((rnd,slot) != divmod(n, budget['batch']) or trial['visit'] != last_visit[idx]
                    or trial['options']['seed'] != (budget['seed']+last_visit[idx]+10**15)%(2*10**15+1)-10**15
                    or trial['options']['steps'] != budget['steps'] or met['steps'] > budget['steps']):
                raise ValueError(f'trial mismatch: {path} {rnd} {slot}')
            last_visit[idx] += 1
            used = Counter(c)
            if (used['short'] > budget['short']+budget['timing'] or used['anchor'] > budget['anchors']
                    or used['repair'] > budget['repair'] or used['full'] > budget['full']):
                raise ValueError(f'quota exceeded: {path} {rnd} {slot}')
            totals.update(c)
            totals.update(met)
            for hit in row['hits']:
                best=max(best,(hit['gain'],hit['file_gain']))
            if slot+1==budget['batch']:
                batches.append((totals['steps']+totals['tail_steps'],native_inputs(totals),best[0]))
            for r in row['rows']:
                if r['stage']=='repair' and r.get('repair_stage',1)>1:
                    metrics['rolled'] += 1
                if 'full_stop' not in r:
                    continue
                metrics['full'] += 1
                if r['kind'].startswith('cross'):
                    metrics['cross_full'] += 1
                    metrics['cross_finished'] += 'checkpoint_gain' in r
                if (r.get('carry', r['entry']) or 0)>0:
                    metrics['leading_full'] += 1
                    if r['full_stop']=='death':
                        locations.append(r['full_count']-r['shift'])
                    if 'checkpoint_gain' in r:
                        metrics['leading_finished'] += 1
    if (best != (summary['gain'],summary['file_gain'])
            or sum(last_visit.values()) != budget['rounds']*budget['batch']
            or metrics['full'] != totals['full'] or totals != Counter(summary['counts'])):
        raise ValueError(f'inconsistent saved totals: {path}')
    times = re.findall(r'^real\s+(?:(\d+)m)?([\d.]+)s', path.with_suffix('.log').read_text(), re.M)
    seconds = sum(int(m or 0)*60+float(s) for m,s in times)
    if not seconds:
        raise ValueError(f'missing elapsed time: {path}')
    # Count all but the first death in every fixed 12-input band, in the
    # original input coordinates. This metric also works with old AB logs.
    repeats = len(locations)-len({p//12 for p in locations})
    return dict(task=path.name, variant=arm, seed=budget['seed'], gain=summary['gain'],
                file_gain=summary['file_gain'], steps=totals['steps'], tail_steps=totals['tail_steps'],
                native_inputs=native_inputs(totals), batches=batches,
                short=totals['short'], early=totals['early'], repair=totals['repair'], rolled=metrics['rolled'],
                cross_trials=totals['cross_trials'], cross_steps=totals['cross_steps'],
                cross_short=totals['cross_short'], cross_full=metrics['cross_full'],
                cross_finished=metrics['cross_finished'], cross_mismatches=totals['cross_mismatch'],
                cross_advanced=totals['cross_advanced'], probe_short=totals['probe_short'], resync=totals['resync'],
                full=totals['full'], finished=totals['finished'], leading_full=metrics['leading_full'],
                leading_finished=metrics['leading_finished'], leading_deaths=len(locations),
                repeated_deaths=repeats, wins=totals['wins'], verified=totals['verify'],
                mismatches=totals['model_mismatch'], seconds=round(seconds,3))


def check(path, env, result):
    cmd = [sys.executable, 'bench/check.py', path.name, str(path/'改稿.json')]
    p = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
    path.with_suffix('.check').write_text(p.stdout+p.stderr)
    if p.returncode or f"比旧稿快 {result['gain']:g} 帧" not in p.stdout:
        raise ValueError(f'check failed: {path}\n{p.stdout}\n{p.stderr}')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out', type=Path, required=True)
    group = p.add_mutually_exclusive_group()
    group.add_argument('--arm', choices=ABLATIONS, help='run just one arm')
    group.add_argument('--ablations', action='store_true', help='also isolate alignment and relaxed joins')
    p.add_argument('--report-only', action='store_true', help='read existing results and check them')
    p.add_argument('--seed', type=int, default=1729)
    p.add_argument('--batch', type=int, default=16)
    p.add_argument('--threads', type=int, default=16)
    p.add_argument('--rounds', type=int, default=12)
    p.add_argument('--steps', type=int, default=250000)
    p.add_argument('tasks', nargs='*', help='defaults to all practice tasks G01–G10')
    args = p.parse_args()
    args.out = args.out.resolve()
    tasks = args.tasks or list(PROBLEMS)
    if not tasks or not set(tasks)<=PROBLEMS.keys() or len(tasks)!=len(set(tasks)):
        p.error('expected unique practice task IDs')
    arms = (args.arm,) if args.arm else ABLATIONS if args.ablations else ARMS
    with tempfile.TemporaryDirectory(prefix='ab-control-') as tmp:
        baseline = Path(tmp)
        if not args.report_only and 'baseline' in arms:
            build_baseline(baseline)
        compare(args, arms, tasks, baseline)


def compare(args, arms, tasks, baseline):
    rows = []
    for i,name in enumerate(tasks):
        env = dict(os.environ, CELESTE_SIM_STARTS=str(ROOT/'sim/bench-starts'/name),
                   FINDER_WORK=str(args.out/'work'/name), OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1')
        layouts = []
        for arm in arms[::1 if i%2==0 else -1]:
            path = args.out/arm/name
            if not args.report_only:
                print(f'Starting {name} {arm}', flush=True)
                run(args,arm,name,env,baseline if arm=='baseline' else ROOT)
            row = summarize(path, arm, config(args))
            layouts.append(json.loads((path/'结果.json').read_bytes())['layout'])
            check(path, env, row)
            rows.append(row)
            print(f"{name} {arm} gain={row['gain']:g} steps={row['steps']} "
                  f"leading={row['leading_finished']}/{row['leading_full']}", flush=True)
        if any(layout!=layouts[0] for layout in layouts):
            raise ValueError(f'window layouts differ on {name}')
        match_work(rows[-len(layouts):])
    suffix = args.arm or 'paired'
    with (args.out/f'{suffix}.csv').open('w', newline='') as f:
        writer = csv.DictWriter(f, list(rows[0]), lineterminator='\n')
        writer.writeheader()
        writer.writerows(sorted(rows,key=lambda r:(r['task'],ABLATIONS.index(r['variant']))))
    if not args.report_only:
        hashes = {arm:hashlib.sha256(((baseline if arm=='baseline' else ROOT)/'cpp/fp').read_bytes()).hexdigest()
                  for arm in arms}
        stamp = dict(config(args), tasks=tasks, arms=arms, archive=ARCHIVE,
                     workers=os.environ.get('FINDER_WORKERS','1'), fp=hashes)
        (args.out/f'{suffix}.json').write_text(json.dumps(stamp,indent=2)+'\n')


if __name__ == '__main__':
    main()
