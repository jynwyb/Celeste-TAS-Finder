"""Budgeted AB search and native confirmation for refine.py."""
import json
import subprocess
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import planners
import continuation
from core import FP, ROOT, T, Sim, expand, req
from rejoin import Move, align_wait, anchor_batch, identity, phase, verdict


@dataclass
class Window:
    job: dict
    idx: list
    exit_idx: int
    target: int | None  # reference next entered boundary
    checkpoint: str
    successor: int | None = None
    auxiliary: bool = False


@dataclass
class Context:
    H: list
    ref: dict
    windows: list
    args: object
    problem: dict | None


def initialize(context):
    global ctx
    # Ctrl-C reaches the coordinator only. Finish the current SQLite batch,
    # including its subprocesses, before the coordinator stops dispatching.
    import os
    os.setpgrp()
    ctx = context


def timing_moves(context, trial):
    w = context.windows[trial['index']]
    a = w.job['wins'][0]['a']
    b = min(context.args.hi, w.idx[-1] + 1, w.exit_idx)
    request = dict(op='timing', keys=context.H[a:b], seed=trial['options']['seed'], visit=trial['visit'])
    for start, width in planners.decisions([request])[0]:
        i = a + start
        if not a <= i < i + abs(width) <= b:
            raise ValueError('invalid timing extent')
        yield Move(i, i+abs(width), [] if width > 0 else [context.H[i]]*2, 'timing')


def generate(trial):
    path = trial.get('tree', [])
    for hops in range(len(path), -1, -1):
        result = _generate(trial, path[:hops])
        if result is not None:
            if hops < len(path):
                result[1]['tree_truncated'] = 1
            return result
    raise RuntimeError('missing search result')


def _generate(trial, path):
    branch = trial.get('branch')
    start = ctx.windows[trial['index']]
    target = branch['dest'] if branch else trial['index']
    window = ctx.windows[path[-1] if path else target]
    opts = trial['options']
    job = dict(window.job, **opts)
    job['wins'] = [dict(job['wins'][0], **opts)]
    if ctx.args.explore_pct:
        job['wins'][0]['probes'] = 1
    prefix = continuation.start(job, branch) if branch else None
    if path:
        job['prefix'] = continuation.prefix(ctx, trial['index'], path)
    with tempfile.TemporaryDirectory(prefix='ab-window-') as d:
        jobfile, sol = Path(d)/'job.json', Path(d)/'routes.jsonl'
        jobfile.write_text(json.dumps(job))
        p = subprocess.run([FP, jobfile, sol], cwd=ROOT, text=True, capture_output=True, timeout=ctx.args.timeout)
        if p.returncode:
            raise RuntimeError(f'fp exit {p.returncode}: {p.stderr[-600:]}')
        summaries = [json.loads(x) for x in p.stdout.splitlines() if x.startswith('{')]
        if len(summaries) != 1 or summaries[0].get('w') != 0:
            raise RuntimeError('missing fp window result')
        if 'err' in summaries[0]:
            # A shorter course is safe only if no search has started yet.
            if path and (summaries[0]['err'] == 4 or '模型不合' in p.stderr) and not planners.metrics(p.stderr):
                return None
            if branch and ('模型不合' in p.stderr or 'continuation outside calibrated prefix' in p.stderr):
                return [], dict(cross_mismatch=1, cross_trials=1, steps=0, raw=0)
            if '模型不合' in p.stderr:
                return [], dict(model_mismatch=1, steps=0, raw=0)
            raise RuntimeError(f'fp window error: {p.stderr[-600:]}')
        m = planners.checked(planners.metrics(p.stderr).get(0, {}), job, 0)
        if m['timeout']:
            raise TimeoutError('fp window timed out; reduce --max-steps or increase --timeout')
        raw = [json.loads(line) for line in sol.read_text().splitlines()]
    groups = []
    a = (start.job if path else job)['wins'][0]['a']
    for row in raw:
        if row['w'] != 0:
            raise ValueError('unexpected fp window')
        if 'tau' in row:
            if not 0 <= row['tau'] < len(window.idx):
                raise ValueError('bad merge index')
            b = window.idx[row['tau']] + 1
            move = Move(a, b, expand(row['inputs']), 'probe' if row.get('probe') else 'merge', row['off'])
        else:
            move = Move(a, window.exit_idx + 1, expand(row['inputs']), 'exit', row['gap'] + .25 * row['oth'])
        if a < move.b <= ctx.args.hi:
            if prefix:
                if move.b <= prefix.b:
                    continue
                move = Move(prefix.a, move.b, prefix.keys + move.keys,
                            'cross_probe' if row.get('probe') else 'cross', move.off)
            if path:
                move = Move(a, move.b, move.keys, 'tree_probe' if row.get('probe') else 'tree', move.off)
            groups.append((move, row['lead']))
    moves = planners.order('exports', [m for m, _ in groups],
        [dict(kind=m.kind, b=m.b, lead=lead, off=m.off) for m, lead in groups])
    metrics = dict(raw=len(raw), steps=m['steps'], tail_steps=m['tail_steps'], partial=int(bool(summaries[0]['good'])))
    if path:
        metrics.update(tree_trials=1, tree_steps=m['steps'], tree_exports=len(moves),
                       tree_hops=m['tree_hops'], tree_reached=m['tree_reached'], tree_crossings=m['tree_crossings'])
    if branch:
        metrics.update(cross_trials=1, cross_steps=m['steps'], cross_exports=len(moves))
    return moves, metrics


def replay(sim, sequences, counts, stage, *, trace=False, player=False):
    """Time, events and input costs always come from unmodified native play."""
    for i in range(0, len(sequences), 16):
        part = sequences[i:i+16]
        asks = [req(k, ctx.args.ch, stop_on_death=True, death_cause=True, player=player,
                    **({} if trace else {'rows': 'last'})) for k in part]
        r = sim.ask({'batch': asks})
        if not r.get('ok') or len(r.get('results', [])) != len(asks):
            raise RuntimeError(f"native batch failed: {r.get('error')}")
        for keys, x in zip(part, r['results']):
            n = x.get('count')
            if (not x.get('ok') or x.get('error') or type(n) is not int or not 0 < n <= len(keys)
                    or x.get('stop') == 'error' or (x['stop'] == 'done' and n != len(keys))
                    or not isinstance(x.get('time'), int) or not x.get('times') or x['times'][-1] != x['time']
                    or not isinstance(x.get('events'), list) or any(not 1 <= v[0] <= n for v in x['events'])
                    or (trace and not (len(x['times']) == len(x['frames']) == n
                                       and x['frames'][0][0] == 1 and x['frames'][-1][0] == n))):
                raise RuntimeError(f"bad native reply: {n}/{len(keys)} {x.get('error')}")
            counts[stage] += 1
            counts[stage + '_inputs'] += n
            yield x


def live(x):
    return x['stop'] in ('done', 'cutscene') and not any(v[1] == 'death' for v in x['events'])


def rank(items, op='rank'):
    return planners.order(op, items, [dict(phase=i['phase'], off=i['move'].off,
        kind=i['move'].kind, finish=i.get('finish')) for i in items])


def rolling_parent(item, e, hi, stages, root=None, death=None):
    """Native evidence for a new site, or another attempt at the current one.

    left, pivot, right, gate and death use candidate input coordinates. The
    original seam and completed sites are immutable. Edits preserve length,
    so a chain has just one offset from the original timeline.
    """
    m = item['move']
    at = death if death is not None else (None if item['live'] else e+item['count'])
    p = dict(move=m.record(), phase=item['phase'], survived=(at or e+item['count'])-m.shift,
             first=m.b, seam=m.seam, end=hi+m.shift, death=at, chain=[], shift=m.shift)
    if root is None:
        return p
    p.update(first=root['first'], seam=root['seam'], chain=root['chain'])
    # The new obstruction must be real and beyond the old one. Just copying
    # more suffix in a longer short test is insufficient to advance.
    if death is None and item['log']['stop'] != 'death':
        at = None
    if (at is not None and len(p['chain'])+1 < stages and at <= p['end']
            and at >= max(root['gate']+8, root['right']+1)):
        p['chain'] = p['chain'] + [[root['left'],root['pivot'],root['right']]]
        p['seam'] = root['right']
    else:
        p.update({k:root[k] for k in ('left','pivot','right','gate')})
    return p


def archive(parents):
    if not parents:
        return []
    rows = [dict(p, move=None, kind=p['move']['kind'], off=p['move']['off']) for p in parents]
    kept = []
    for i,pivot,lo,hi in planners.decisions([dict(op='parents', rows=rows)])[0]:
        p = dict(parents[i], pivot=pivot, left=lo, right=hi)
        if not p['seam'] <= lo <= pivot < hi <= p['end'] or hi-lo > 25:
            raise ValueError('invalid rolling repair site')
        p.setdefault('gate', p['death'] or max(hi, p['survived'] + p['shift']))
        kept.append(p)
    return kept


def repairs(H, parents, limit, seed):
    requests, inputs = [], []
    for i, p in enumerate(parents):
        m = Move.load(p['move'])
        keys, lo, hi = m.apply(H), p['left'], p['right']
        if not m.a <= p['first']+m.shift <= lo <= p['pivot'] < hi <= len(keys):
            raise ValueError('bad repair bounds')
        bound = p['first'] + m.shift
        for left, pivot, right in p['chain']:
            if not bound <= left <= pivot < right <= lo or right-left > 25:
                raise ValueError('invalid completed repair site')
            bound = right
        if bound != p['seam'] or m.shift != p['shift'] or hi > p['end'] or m.seam > hi:
            raise ValueError('inconsistent rolling repair coordinates')
        inputs.append((m, keys, lo, hi))
        requests.append(dict(op='repair', seed=seed+i, limit=limit, pivot=p['pivot']-lo+1,
            keys=[keys[lo-1] if lo else ''] + keys[lo:hi] + [keys[hi] if hi<len(keys) else '']))
    for i, edits in enumerate(planners.decisions(requests)):
        m, keys, lo, hi = inputs[i]
        for label, *changes in edits:
            segment = keys[m.a:hi]
            for index, row in changes:
                if not 0 <= index < hi-lo:
                    raise ValueError('invalid repair extent')
                segment[lo-m.a+index] = row
            yield Move(m.a, hi-m.shift, segment, 'repair', m.off), i, label


def record_death(log, replay, e):
    causes = replay.get('deathCauses') or []
    # A blank id can occur for environmental hazards. The scheduler also
    # matches the original suffix position, including for these deaths.
    log.update(death_at=e+replay['count'],
               hazard=json.dumps([replay.get('room'), causes[0][2:] if causes else []]))


def evaluate(task):
    trial, moves, previous, deferred, recent = task
    H, ref, args = ctx.H, ctx.ref, ctx.args
    w = ctx.windows[trial['index']]
    e = w.job['e']
    hi = min(args.hi, len(ref['times']))  # Possible unused inputs after the terminal.
    ge = ref['times'][e-1] if e else 0
    seed = trial['options']['seed']
    branch = trial.get('branch')
    search_window = ctx.windows[branch['dest']] if branch else w
    if trial.get('tree'):
        search_window = ctx.windows[trial['tree'][-1]]
    hops = branch['hops'] if branch else 0
    can_cross = search_window.successor is not None and args.relay and hops < args.cross_rooms
    crossings = []
    counts = Counter()
    attempted = {identity(H)}
    rows, parents, hits = [], list(previous), []
    repair_keys = []

    def fresh(move):
        if not args.lo <= move.a <= move.b <= args.hi:
            raise ValueError('proposal outside authorized interval')
        key = identity(move.apply(H))
        if key in attempted:
            return False
        attempted.add(key)
        return True

    def short(sim, batch, stage, roots=None):
        sequences, points = [], []
        sample = can_cross and stage != 'repair'
        for m in batch:
            # Aim past the actual transition with a little slack for late entries.
            end = min(len(H), len(ref['times']), m.b + args.lookahead)
            target = search_window.target if m.kind.startswith(('cross', 'tree')) else w.target
            if target is not None and target > m.b:
                age = (12, 0, 6, 1)[trial['visit']%4] if sample else 12
                end = min(end, target + age)
            point = None
            if stage=='short' and m.kind.startswith('cross'):
                point = continuation.milestone(ctx, branch, m, end)
                if point is not None:
                    end = point[2]
            points.append(point)
            sequences.append(m.apply(H, e, end))
        items = []
        replies = replay(sim, sequences, counts, stage, trace=True, player=sample or any(points))
        for i, (m, x) in enumerate(zip(batch, replies, strict=True)):
            start = search_window.job['e'] if m.kind.startswith(('cross', 'tree')) else None
            if roots is not None:
                start = roots[i]['phase'].get('continued_from')
            if stage=='anchor' and (branch or trial.get('tree')) and m.b > search_window.job['e']:
                start = search_window.job['e']
            p = phase(ref, x, e, m, start)
            if start is not None:
                p['continued_from'] = start
                depth = roots[i]['phase'].get('tree_hops') if roots is not None else len(trial.get('tree', []))
                if depth:
                    p['tree_hops'] = depth
            item = dict(move=m, phase=p, count=x['count'], live=live(x),
                        finish=(ref['time']-ge-x['time'])/T if x.get('terminal') and live(x) else None)
            if stage == 'short':
                item['trace'] = x
                entry = p.get('carry') if p.get('tree_hops') and p['entry'] is None else p['entry']
                counts['alive'] += entry is not None
                counts['early'] += entry is not None and entry > 0
            item['log'] = dict(kind=m.kind, a=m.a, b=m.b, shift=m.shift, stage=stage,
                               stop=x['stop'], **p)
            if x['stop'] == 'death':
                record_death(item['log'], x, e)
            if sample and (p['entry'] or 0)>0 and (not branch or start is not None):
                branch_point = continuation.capture(ctx,search_window,m,x,e,hops)
                if branch_point:
                    crossings.append(branch_point)
                    counts['cross_samples'] += 1
            if m.kind.endswith('probe'):
                counts['probe_short'] += 1
            if m.kind.startswith('tree'):
                counts['tree_short'] += 1
                counts['tree_entered'] += p.get('carry') is not None
            if m.kind.startswith('cross'):
                counts['cross_short'] += 1
                item['log']['hops'] = hops
                item['log']['cross_stage'] = branch.get('stage',0)
                if points[i] is not None:
                    advanced = continuation.advance(ctx,branch,points[i],m,x,p,e)
                    if advanced:
                        crossings.append(advanced)
                        counts['cross_advanced'] += 1
            rows.append(item['log'])
            items.append(item)
        return items

    def remember(item, death=None):
        parents.append(rolling_parent(item, e, hi, args.repair_stages, item.get('root'), death))

    def repair_wave(sim, quota, wave):
        seeds = archive(parents)
        attempts, groups = [], []
        # A second wave can use the first wave's native results. Only charge
        # and remember edits actually replayed, not the whole proposal pool.
        for child, i, label in repairs(H, seeds, args.repair, seed + wave*65537):
            attempts.append((child, i, label))
            groups.append(str(i))
        chosen = []
        for child, i, label in planners.order('groups', attempts, groups):
            if len(chosen) >= quota:
                break
            if fresh(child):
                chosen.append((child, seeds[i], label))
        items = short(sim, [m for m,_,_ in chosen], 'repair', [root for _,root,_ in chosen])
        for item, (m, root, label) in zip(items, chosen, strict=True):
            item['root'] = root
            item['log'].update(operator=label, pivot=root['pivot'])
            depth = len(root['chain']) + 1
            item['log'].update(repair_stage=depth, wave=wave, left=root['left'], right=root['right'])
            counts[f'repair_stage_{depth}'] += 1
            repair_keys.append(identity(m.apply(H)))
            remember(item)
        return items

    def resync(sim, items):
        # Include anchor descendants. Their first observed lead may occur
        # after the authorized interval ends. Charge the ordinary repair quota.
        chosen = []
        for item in items:
            m = align_wait(H, item['move'], item['phase'], e+item['count'], hi, args.radius)
            if m and fresh(m):
                chosen.append(m)
                if len(chosen) == min(2, args.repair):
                    break
        tested = short(sim, chosen, 'repair')
        for item in tested:
            item['log'].update(operator='sync', repair_stage=1)
            counts['repair_stage_1'] += 1
            counts['resync'] += 1
            repair_keys.append(identity(item['move'].apply(H)))
            remember(item)
        return tested

    with Sim(w.checkpoint) as sim:
        primary = short(sim, [m for m in moves if fresh(m)], 'short')
        pairs = [(i['move'],i.pop('trace')) for i in rank(primary)]
        variants = list(anchor_batch(H, ref, pairs, e, args.hi, args.radius)) if args.anchors else []
        del pairs
        ranked = planners.order('groups', variants, [v.kind for v in variants])
        variants = []
        for v in ranked:
            if len(variants) == args.anchors:
                break
            if fresh(v):
                variants.append(v)
        pool = primary + short(sim, variants, 'anchor')
        if args.repair:
            for item in pool:
                remember(item)
            attempted.update(recent)
            if args.radius and not args.no_resync:
                pool.extend(resync(sim, pool))
            if counts['repair'] < args.repair:
                pool.extend(repair_wave(sim, (args.repair-counts['repair']+1)//2, 0))
            if counts['repair'] < args.repair:
                pool.extend(repair_wave(sim, args.repair-counts['repair'], 1))
        ordered = rank([i for i in pool if i['live']], 'full')
        selected = []
        if deferred:
            m = Move.load(deferred['move'])
            if not args.lo <= m.a <= m.b <= args.hi:
                raise ValueError('deferred proposal outside authorized interval')
            log = dict(deferred['log'], stage='deferred', from_visit=deferred['visit'])
            rows.append(log)
            selected.append(dict(move=m, count=deferred['count'], phase=deferred['phase'], log=log,
                                 root=deferred.get('root')))
            ordered = [v for v in ordered if v['move'].apply(H) != m.apply(H)]
            counts['deferred'] += 1
        slots = args.full - len(selected)
        selected.extend(ordered[:slots])
        waiting = [dict(move=v['move'].record(), phase=v['phase'], count=v['count'],
                        log=v['log'], visit=trial['visit']) for v in ordered[slots:slots+2*args.full]]
        for entry, item in zip(waiting, ordered[slots:]):
            if 'root' in item:
                entry['root'] = {k:item['root'][k] for k in
                                 ('first','seam','chain','left','pivot','right','gate')}
        seq = [item['move'].apply(H, e) for item in selected]
        for item, y in zip(selected, replay(sim, seq, counts, 'full')):
            m = item['move']
            log = item['log']
            log.update(full_stop=y['stop'], full_count=e+y['count'])
            if y['stop'] == 'death':
                counts['dead'] += 1
                record_death(log, y, e)
                if args.repair and (m.kind != 'repair' or item.get('root') is not None):
                    remember(item, e+y['count'])
                continue
            if not live(y) or not y.get('terminal') or (ref['stop'],ref['detail']) != (y['stop'], y['detail']):
                continue
            gain = ref['time'] - ge - y['time']
            log['checkpoint_gain'] = gain/T
            counts['finished'] += 1
            if gain < T:
                continue
            # A result is never accepted from an accelerated checkpoint.
            keys = m.apply(H)
            with Sim(args.start) as origin:
                verified = next(replay(origin, [keys], counts, 'verify'))
            gains = verdict(H, keys, ref, verified, args.lo, args.hi, ctx.problem)
            if gains and gains[0] == gain and min(gains) >= T:
                counts['wins'] += 1
                log['verified_gain'] = gains[0]/T
                hits.append(dict(gain=gain/T, file_gain=gains[1]/T, move=m.record(), trial=trial))
            else:
                counts['rejected'] += 1
    return dict(counts=dict(counts), rows=rows, hits=hits, waiting=waiting, repair_keys=repair_keys,
                crossings=continuation.retain(crossings),
                parents=archive(parents) if args.repair else [])
