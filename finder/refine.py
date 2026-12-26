"""长预算原稿片段优化。只搜索短窗口，原生验证接回点，保留可续跑的整批结果。"""
import argparse
import fcntl
import hashlib
import json
import os
import signal
import sqlite3
import sys
import tempfile
import time
import zlib
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import planners
import portfolio
import continuation
import refine_worker as worker
from benchmark import baseline_mismatches, reference_end
from core import CH, DATA, FP, NATIVE, SIM, Sim, T, ckpt, expand, pack, req, rooms
from rejoin import Move, identity, verdict


def cli(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('ch', help='章，如 8B')
    src = p.add_mutually_exclusive_group()
    src.add_argument('--benchmark', type=Path, help='题库 problem.json；只读旧稿')
    src.add_argument('--plan', type=Path, help='原稿 JSON；默认 data/章.json')
    p.add_argument('--start', help='原生起点 JSON')
    p.add_argument('--frames', help='可修改输入区间 lo-hi，左闭右开；题库只允许缩小范围')
    p.add_argument('--at', help='只在指定的原稿输入下标开窗，逗号分隔')
    p.add_argument('--out', type=Path, required=True, help='专用输出目录；相同配置自动续跑')
    p.add_argument('--min', type=planners.bounded(float, .001, 100000), default=10, help='每次启动的搜索分钟数（批次边界停）')
    p.add_argument('--rounds', type=planners.bounded(int, 1, 10**9), help='本次最多追加多少批')
    p.add_argument('--seed', type=planners.bounded(int, -10**15, 10**15), default=0)
    p.add_argument('--no-resync', action='store_true', help='关闭连续相同输入的等待对齐')
    p.add_argument('--relay', action='store_true', help='兼容旧版，在原生回放提前进房后另起窗口续搜')
    for name, default, low, high, helptext in [
        ('threads', 4, 1, 128, '并发搜索进程上限'), ('batch', 8, 1, 128, '每批窗口数，允许同窗多种子'),
        ('stride', 45, 1, 500, '参考窗间距 IGT'), ('hor', 150, 8, 600, '单窗目标 IGT 长度'),
        ('steps', 200000, 1, 10**12, '初始每窗探索步数'), ('max-steps', 4000000, 1, 10**12, '深化上限'),
        ('frontier-mib', 128, 8, 8192, '每进程状态池目标 MiB，不是 RSS 上限'),
        ('short', 16, 1, 512, '每窗新导出短测配额'), ('timing', 3, 0, 256, '独立原稿时长扰动配额'),
        ('anchors', 8, 0, 256, '额外接回短测配额'),
        ('radius', 6, 0, 24, '接回点最大输入偏移'), ('repair', 8, 0, 256, '每次试验所有修补共用的短测配额'),
        ('repair-stages', 5, 1, 16, '单条分支允许依次修补的区间数'),
        ('cross-rooms', 2, 0, 8, '同一棵树最多连续过房次数，0 只搜本房'),
        ('explore-pct', 20, 0, 50, '给偏离原稿的候选预留的短测百分比，0 关闭'),
        ('full', 6, 1, 256, '每窗长测配额'), ('lookahead', 420, 16, 2048, '复制原稿的短测前视输入数'),
        ('timeout', 300, 1, 86400, '单窗 fp 超时秒数；超时整批不提交'),
    ]:
        p.add_argument('--'+name, type=planners.bounded(int, low, high), default=default,
                       help=f'{helptext}，默认 {default}')
    z = p.parse_args(argv)
    if z.steps > z.max_steps or not (z.frames or z.benchmark):
        p.error('需要 --frames 或 --benchmark，且 --steps 不超过 --max-steps')
    if not NATIVE:
        p.error('本模式需要原生 Celeste 后端')
    if os.getenv('TRACE'):
        p.error('不能在 TRACE 下生成窗口')
    z.start = str(Path(z.start or CH[z.ch]['start']).resolve())
    z.out = z.out.resolve()
    return z


def inputs(z):
    problem = json.loads(z.benchmark.read_bytes()) if z.benchmark else None
    if problem:
        if problem['chapter'] != z.ch:
            raise ValueError('题库章节不匹配')
        path = z.benchmark.parent / problem['old_inputs']
    else:
        path = z.plan or Path(DATA)/(z.ch+'.json')
    data = json.loads(path.read_bytes())
    H = expand(data['inputs'] if isinstance(data, dict) else data)
    left, right = problem['frames'] if problem else (0, len(H))
    z.lo, z.hi = map(int, z.frames.split('-')) if z.frames else (left, right)
    if not 0 <= left <= z.lo < z.hi <= right <= len(H):
        raise ValueError('可改范围越界')
    if z.at and not all(z.lo <= int(k) < z.hi for k in z.at.split(',')):
        raise ValueError('--at 超出可修改范围')
    with Sim(z.start) as s:
        ref = s.ask(req(H, z.ch, death_cause=True, stop_on_death=True))
    if (not ref.get('ok') or ref.get('error') or not ref.get('terminal') or ref.get('stop') != 'cutscene'
            or any(v[1] in ('death', 'reenter') for v in ref['events'])
            or any(type(ref.get(k)) is not int for k in ('time', 'chapterTime', 'fileDelta'))
            or not 0 < ref['count'] == len(ref['times']) == len(ref['frames']) <= len(H)
            or ref['times'][-1] != ref['time'] or ref['frames'][0][0] != 1 or ref['frames'][-1][0] != ref['count']):
        raise ValueError('需要无死亡、无存退且能到达原生章末的原稿')
    if problem:
        end = reference_end(z.ch, [ref['stop'], ref['detail']], ref)
        first = json.loads(Path(z.start).read_bytes())['level']['room']
        errors = baseline_mismatches(problem, ref['time']/T, end, None, [first]+[m[1] for m in rooms(ref)])
        if errors:
            raise ValueError('旧稿基准校验失败：'+'；'.join(errors))
    return H, ref, problem


def windows(z, H, ref, tmp, tag):
    import scan
    plan = tmp/'original.json'
    plan.write_text(json.dumps(dict(input_format='celeste_ai', inputs=pack(H))))
    mh = rooms(ref)
    requested = {int(k) for k in z.at.split(',')} if z.at else set()
    needed = {}
    result = []
    for j in range(len(mh)+1):
        if j and mh[j-1][2] is None:
            continue
        e = mh[j-1][2]+1 if j else 0
        ih = mh[j][0] if j < len(mh) else ref['count']-1
        target = mh[j][2]+1 if j < len(mh) and mh[j][2] is not None else None
        through = bool(z.cross_rooms and not z.relay and target is not None and target < z.hi)
        left, right = max(z.lo, e), min(z.hi, ih + int(through))
        if left >= right:
            continue
        starts = [k for k in requested if left <= k < right]
        if e in needed and left == e:
            starts.append(e)
        if z.at and not starts:
            continue
        # Include the left edge of a narrow authorized segment even if it lies
        # between scan's ordinary room-relative starts.
        if not z.at and left > e:
            starts = [left]
            for a in range(left+1, right):
                if ref['times'][a-1]-ref['times'][starts[-1]-1] >= z.stride*T:
                    starts.append(a)
        dest = tmp/f'room-{j}'
        job, indices = scan.build(z, H, ref, j, left, right, starts, plan, dest, tag, through)
        cp = ckpt(z.start, H[:e], str(dest/'base.json')) if e else z.start
        for w, idx in zip(job['wins'], indices, strict=True):
            # An out-of-scope merge must not occupy one of fp's export slots.
            w['taus'] = [t for t in w['taus'] if idx[t] < z.hi]
            auxiliary = bool(requested and w['a'] not in requested)
            result.append(worker.Window(dict(job, wins=[w]), idx, ih, target, cp, auxiliary=auxiliary))
            if requested and through and w['exitwin']:
                hops = needed[e] if auxiliary else z.cross_rooms
                if hops:
                    needed[target] = max(needed.get(target, 0), hops-1)
    if not result:
        raise ValueError('范围内无可用窗口，请检查起点、过渡段或 --at')
    continuation.link(result)
    return result


def fingerprint(z, H, ref, problem):
    # Process count, time limit and path names do not change dispatch order.
    ignore = {'min','rounds','threads','out','plan','start','benchmark','frames'}
    options = {k:v for k,v in vars(z).items() if k not in ignore}
    files = [Path(z.start), Path(FP), Path(DATA)/(z.ch+'.map'), Path(SIM), HERE.parent/'bench'/'rules.py',
             *sorted(HERE.glob('*.py')), HERE.parent/'native'/'worker.py', HERE.parent/'native'/'worker.sh',
             *sorted((HERE.parent/'sim'/'mods').glob('*.zip'))]
    hashes = [(f.name, hashlib.sha256(f.read_bytes()).hexdigest()) for f in files]
    flags = {k: os.getenv(k) for k in ('CK0', 'PZ0', 'TF', 'SKCMP', 'CASCMP')}
    key = [options, identity(H), problem, ref['events'], ref['times'], ref['frames'],
           ref['time'], ref['chapterTime'], ref['fileDelta'], ref['stop'], ref['detail'], hashes, flags]
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()


def atomic(path, data):
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False, encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def restore(db, key, windows):
    db.executescript('''CREATE TABLE IF NOT EXISTS progress(id INTEGER PRIMARY KEY, state TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS seen(hash TEXT PRIMARY KEY) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS trials(round INTEGER, slot INTEGER, detail BLOB, PRIMARY KEY(round,slot));''')
    row = db.execute('SELECT state FROM progress WHERE id=1').fetchone()
    layout = [[w.job['room'], w.job['wins'][0]['a'], w.idx[-1]] for w in windows]
    if row:
        state = json.loads(row[0])
        if state['key'] != key or state['layout'] != layout:
            raise ValueError('原稿、地图、起点、模拟器、程序或搜索配置已变，请使用新输出目录')
        return state
    state = dict(key=key, layout=layout, rounds=0, stats=[{} for w in windows],
                 parents=[[] for w in windows], waiting=[[] for w in windows],
                 crossings={}, recent_repairs={}, counts={}, best=None)
    db.execute('INSERT INTO progress VALUES(1,?)', (json.dumps(state),))
    db.commit()
    return state


def publish(ctx, state):
    best = state['best']
    ks = Move.load(best['move']).apply(ctx.H) if best else ctx.H
    private = ('parents', 'waiting', 'recent_repairs', 'crossings')
    summary = {k:v for k,v in state.items() if k not in private}
    summary['waiting_sizes'] = list(map(len, state['waiting']))
    summary['auxiliary'] = [i for i, w in enumerate(ctx.windows) if w.auxiliary]
    names = ('seed','batch','steps','max_steps','short','timing','anchors','repair','full',
             'repair_stages','cross_rooms','relay','explore_pct','no_resync')
    summary['settings'] = {k:vars(ctx.args)[k] for k in names if k in vars(ctx.args)}
    summary.update(algorithm='ab', gain=best['gain'] if best else 0,
                   old_clock=ctx.ref['time']/T,
                   file_gain=best['file_gain'] if best else 0, inputs_sha256=identity(ks),
                   bounds=[ctx.args.lo, ctx.args.hi], elite_sizes=list(map(len,state['parents'])))
    atomic(ctx.args.out/'改稿.json', dict(input_format='celeste_ai', inputs=pack(ks)))
    atomic(ctx.args.out/'结果.json', summary)


def verify_saved(ctx, state):
    hit = state['best']
    if not hit:
        return
    z = ctx.args
    keys = Move.load(hit['move']).apply(ctx.H)
    with Sim(z.start) as origin:
        y = origin.ask(req(keys, z.ch, stop_on_death=True, death_cause=True))
    gains = verdict(ctx.H, keys, ctx.ref, y, z.lo, z.hi, ctx.problem)
    if not gains or min(gains) < T or (gains[0]/T, gains[1]/T) != (hit['gain'], hit['file_gain']):
        raise RuntimeError('续跑最佳稿复验失败')


def proposals(moves, quota, percent, accept):
    """Always prefer strict joins. Either group can use unfilled slots."""
    strict = (m for m in moves if not m.kind.endswith('probe'))
    probes = (m for m in moves if m.kind.endswith('probe')) if percent else ()
    selected = []
    for candidates, limit in ((strict,quota-quota*percent//100), (probes,quota), (strict,quota)):
        if len(selected) >= limit:
            continue
        for m in candidates:
            if accept(m):
                selected.append(m)
                if len(selected) >= limit:
                    break
    return selected


def batch(ctx, db, pool, state):
    z = ctx.args
    active = [i for i, stat in enumerate(state['stats'])
              if not stat.get('mismatch') and not ctx.windows[i].auxiliary]
    if not active:
        raise RuntimeError('所有窗口模型不合，请更换起点或检查模型')
    trials = portfolio.choose([state['stats'][i] for i in active], z.batch, z.seed, z.steps, z.max_steps)
    for t in trials:
        t['index'] = active[t['index']]
        if z.cross_rooms:
            if z.relay:
                roots = state['crossings'].get(str(t['index']), [])
                continuation.schedule(t, roots, state['stats'])
            elif path := continuation.tree(ctx, t['index']):
                t['tree'] = path
    generated = list(pool.map(worker.generate, trials))
    tasks = []
    # Single writer, exact input dedup, deterministic ownership even with races.
    # Commit dedup, elite archive, scores and all logs in the SAME transaction.
    original = identity(ctx.H)
    def accept(m):
        key = identity(m.apply(ctx.H))
        return key != original and db.execute('INSERT OR IGNORE INTO seen VALUES(?)', (key,)).rowcount

    with db:
        for t, (moves, metrics) in zip(trials, generated, strict=True):
            if 'tree' in t:
                t['tree'] = t['tree'][:metrics.get('tree_hops', 0)]
            selected = proposals(moves, z.short, z.explore_pct, accept)
            if z.timing:
                selected.extend(proposals(worker.timing_moves(ctx, t), z.timing, 0, accept))
            i = t['index']
            waiting = state['waiting'][i]
            # For a single full slot, alternate fresh work with deferred work.
            drain = z.full > 1 or t['visit'] % 2 == 1 or not selected
            deferred = waiting.pop(0) if waiting and drain else None
            recent = state['recent_repairs'].get(str(i), [])
            tasks.append((t, selected, state['parents'][i], deferred, recent))
        results = list(pool.map(worker.evaluate, tasks))
        totals = Counter(state['counts'])
        for slot, (t, (_, metrics), result) in enumerate(zip(trials, generated, results, strict=True)):
            i = t['index']
            c = Counter(result['counts'])
            c.update(metrics)
            totals.update(c)
            hit = max(result['hits'], key=lambda v:(v['gain'], v['file_gain']), default=None)
            if hit and (not state['best'] or (hit['gain'],hit['file_gain']) >
                        (state['best']['gain'],state['best']['file_gain'])):
                state['best'] = hit
            entry = max((r['entry'] or 0 for r in result['rows'] if r['stage'] == 'short'), default=0)
            portfolio.observe(state['stats'][i], t, gain=hit['gain'] if hit else 0, early=c['early'],
                              alive=c['alive'], novelty=c['short'], steps=c['steps'], entry=entry,
                              rows=result['rows'], hi=z.hi)
            if c['model_mismatch']:
                state['stats'][i]['mismatch'] = True
            roots = result.pop('crossings', [])
            if roots:
                entries = state['crossings']
                entries[str(i)] = continuation.retain(entries.get(str(i), []) + roots)
            state['parents'][i] = worker.archive(state['parents'][i] + result.pop('parents'))
            keys = result.pop('repair_keys', [])
            if keys:
                recent = state['recent_repairs'].setdefault(str(i), [])
                recent.extend(keys)
                del recent[:-256]
            queue = state['waiting'][i]
            queue.extend(result.pop('waiting'))
            # Protect one FIFO slot and resample the rest by evidence, not age.
            if len(queue) > 2*z.full:
                queue[1:] = planners.order('rank', queue[1:], [dict(phase=r['phase'], off=r['move']['off'])
                    for r in queue[1:]])[:2*z.full-1]
            detail = dict(trial=t, metrics=metrics, **result)
            db.execute('INSERT INTO trials VALUES(?,?,?)', (state['rounds'], slot, zlib.compress(json.dumps(detail).encode())))
        state.update(rounds=state['rounds']+1, counts=dict(totals))
        db.execute('UPDATE progress SET state=? WHERE id=1', (json.dumps(state),))
    publish(ctx, state)
    best = state['best']
    print(f"批 {state['rounds']} | Lite {totals['steps']:,} | 新短测 {totals['short']} | 提前进房 {totals['early']} | "
          f"回接 {totals['anchor']} | 修补 {totals['repair']} | 长测 {totals['full']} | "
          f"章末 {totals['finished']} | 最佳 +{best['gain'] if best else 0:g}", flush=True)


def main():
    z = cli()
    z.out.mkdir(parents=True, exist_ok=True)
    dbpath = z.out/'refine.sqlite3'
    with (z.out/'.refine.lock').open('a') as lock, tempfile.TemporaryDirectory(prefix='ab-refine-') as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if dbpath.is_symlink() or (not dbpath.exists() and any(p.name != '.refine.lock' for p in z.out.iterdir())):
            raise ValueError('请用空目录启动新搜索，避免覆盖旧文件')
        if dbpath.exists() and any((z.out/name).exists() for name in ('结果.json', '改稿.json')):
            with closing(sqlite3.connect(dbpath)) as old:
                if not old.execute('SELECT 1 FROM progress WHERE id=1').fetchone():
                    raise ValueError('现有输出缺少恢复记录，拒绝覆盖')
        H, ref, problem = inputs(z)
        key = fingerprint(z, H, ref, problem)
        ws = windows(z, H, ref, Path(tmp), 'refine-'+key[:16])
        ctx = worker.Context(H, ref, ws, z, problem)
        with closing(sqlite3.connect(dbpath)) as db:
            state = restore(db, key, ws)
            verify_saved(ctx, state)
            publish(ctx, state)
            print(f"{z.ch} [{z.lo},{z.hi}) | 原稿 {ref['time']/T:g} | {sum(not w.auxiliary for w in ws)} 窗 | "
                  f"已完成 {state['rounds']} 批 | {min(z.threads,z.batch)} 进程", flush=True)
            deadline = time.monotonic() + z.min*60
            stop = [False]
            def finish(*_):
                stop[0] = True
            signal.signal(signal.SIGTERM, finish)
            signal.signal(signal.SIGINT, finish)
            with ProcessPoolExecutor(min(z.threads, z.batch), initializer=worker.initialize, initargs=(ctx,)) as pool:
                for _ in range(z.rounds or 10**9):
                    if stop[0] or time.monotonic() >= deadline:
                        break
                    batch(ctx, db, pool, state)
                    if all(w.auxiliary or s.get('mismatch') for w, s in zip(ws, state['stats'])):
                        print('所有窗口 Lite 均不合，仅有原生探针结果；停止重复投放，请更换起点或检查模型。', flush=True)
                        break


if __name__ == '__main__':
    main()
