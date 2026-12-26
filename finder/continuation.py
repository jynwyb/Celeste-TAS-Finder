"""Link consecutive room windows for AB or the legacy native relay."""
from core import T
from rejoin import Move, matched_events, gap


def link(windows):
    by_start = {w.job['e']: i for i,w in enumerate(windows)
                if w.job['wins'][0]['a'] == w.job['e']}
    for w in windows:
        w.successor = by_start.get(w.target)


def tree(ctx, index):
    """Destinations in order. An intermediate window must cover the actual exit."""
    path = []
    for _ in range(ctx.args.cross_rooms):
        w = ctx.windows[index]
        if w.successor is None or not w.job['wins'][0]['exitwin']:
            break
        dest = ctx.windows[w.successor]
        if not w.exit_idx < w.target < ctx.args.hi or dest.job['e'] != w.target:
            break
        goal = dest.job['wins'][0]
        if not goal['taus'] and not (goal['exitwin'] and dest.exit_idx < ctx.args.hi):
            break
        ticks, rem = divmod(ctx.ref['times'][w.target-1] - ctx.ref['times'][w.exit_idx], T)
        if rem or ticks < 0 or goal['a'] != w.target:
            break
        index = w.successor
        path.append(index)
    return path


def prefix(ctx, index, path):
    """Only the last window supplies goals. Earlier windows calibrate their own maps."""
    jobs = []
    for next_index in path:
        w = ctx.windows[index]
        dest = ctx.windows[next_index]
        delta = ctx.ref['times'][w.target-1] - ctx.ref['times'][w.exit_idx]
        jobs.append(dict(w.job, nextRoom=dest.job['room'], exitEnd=w.exit_idx+1, entryEnd=w.target,
                         transitionIGT=delta // T))
        index = next_index
    return jobs


def valid_player(replay):
    player = replay.get('player')
    return (replay['stop'] == 'done' and not replay.get('transitioning')
            and player and player.get('StateMachine.State') in (0,1,2)
            and (player.get('Engine.FreezeTimer') or 0) <= 1e-6)


def capture(ctx, w, move, replay, e, hops):
    """Observe a real common transition, never infer it from an input offset."""
    if w.successor is None or not valid_player(replay):
        return None
    dest = ctx.windows[w.successor]
    if replay['room'] != dest.job['room']:
        return None
    c = next((c for kind,r,c in matched_events(ctx.ref, replay, e)
              if kind=='entered' and r==w.target), None)
    if c is None or e+c < move.seam:
        return None
    cursor = e + replay['count']
    end = cursor - move.shift
    if not move.b <= end <= ctx.args.hi:
        return None
    t, rem = divmod(replay['time']-replay['times'][c-1], T)
    if rem or t < 0 or t+8 >= len(dest.idx):
        return None
    ref_i = dest.idx[t]
    if ref_i < w.target-1 or ref_i >= ctx.args.hi:
        return None
    ge = ctx.ref['times'][e-1] if e else 0
    bank, rem = divmod(ctx.ref['times'][ref_i]-ge-replay['time'], T)
    if bank < 1 or rem:
        return None
    keys = move.apply(ctx.H, move.a, end)
    prefix = Move(move.a, ref_i+1, keys, 'cross')
    if not keys or prefix.seam != cursor:
        return None
    return dict(dest=w.successor, hops=hops+1, stage=0, bank=bank, prefix=prefix.record(),
                offset=t, player=replay['player'], distance=gap(ctx.ref['frames'][ref_i], replay['frames'][-1]))


def milestone(ctx, branch, move, end):
    """A later calibrated boundary in this same room. No additional native call."""
    if branch.get('stage', 0)+1 >= ctx.args.repair_stages:
        return None
    current = ctx.windows[branch['dest']]
    # Give a new action a few inputs to take effect. Never truncate the move.
    lower = max(move.b+4, branch['prefix']['b']+32)
    upper = min(end, ctx.args.hi, current.exit_idx)
    if lower > upper:
        return None
    # Prefer a fresh reference window at the new position, to restore horizon.
    for i in range(len(ctx.windows)-1, branch['dest']-1, -1):
        w = ctx.windows[i]
        if w.job['e'] != current.job['e'] or w.job['wins'][0]['a'] > lower:
            continue
        for t,k in enumerate(w.idx[:-8]):
            if lower <= k+1 <= upper:
                return i,t,k+1
    return None


def advance(ctx, branch, point, move, replay, phase, e):
    """Advance on native evidence only. A later time alone cannot certify a win."""
    i,t,end = point
    w = ctx.windows[i]
    if (not valid_player(replay) or replay['room'] != w.job['room']
            or (phase.get('carry') or 0) <= 0 or e+replay['count'] != end+move.shift
            or (phase['ld'] or 0) < 1 or phase['distance'] is None or phase['distance']>48):
        return None
    prefix = Move(move.a, end, move.apply(ctx.H,move.a,end), 'cross')
    return dict(dest=i, hops=branch['hops'], stage=branch.get('stage', 0)+1,
                bank=int(phase['ld']), prefix=prefix.record(), offset=t,
                player=replay['player'], distance=phase['distance'])


def retain(roots):
    """Bound the per-window queue, keeping different speeds, clocks and starts."""
    def key(r):
        p = r['player']
        return (r['dest'], r['offset'], r['bank'], tuple(p['Position']),
                tuple(p.get('movementCounter', ())), tuple(p['Speed']),
                tuple(p.get('lastLiftSpeed', ())), p.get('liftSpeedTimer'),
                p.get('dashCooldownTimer'), p['Dashes'], p['StateMachine.State'])
    seen = set()
    result = []
    for r in sorted(roots, key=lambda r: (-r['hops'], -r.get('stage',0), r['distance'] - min(12,r['bank']))):
        label = key(r)
        if label not in seen:
            result.append(r)
            seen.add(label)
        if len(result) == 6:
            break
    return result


def schedule(trial, roots, stats):
    """Replace a regular trial rather than increasing the physical step cap."""
    if trial['visit'] % 3 != 2:
        return
    eligible = [r for r in roots if not stats[r['dest']].get('mismatch')]
    if not eligible:
        return
    # Revisit the most promising live prefix as new entries replace the queue.
    turn = trial['visit']//3
    branch = eligible[0 if turn%2==0 else (turn//2+1)%len(eligible)]
    trial['branch'] = branch
    # Give back up to four saved frames, leaving one frame for the final gain.
    cost = min(4, branch['bank']-1)
    trial['options'].update(lead=-cost, gains=cost+4, gl=0, spsh=branch['bank'])


def start(job, branch):
    prefix = Move.load(branch['prefix'])
    w = job['wins'][0]
    if prefix.b < w['a']:
        raise ValueError('invalid continuation window')
    w['continuation'] = dict(player=branch['player'], offset=branch['offset'],
                             previous=prefix.keys[-1].partition(',')[2])
    w['taus'] = [t for t in w['taus'] if t>=branch['offset']+8]
    return prefix
