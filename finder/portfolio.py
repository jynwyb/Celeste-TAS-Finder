"""Deterministic budget allocation for independent bounded fp windows."""

from collections import Counter

_PROFILES = (
    ('ab', {'planner': 4}),
    ('ab-light', {'planner': 4, 'weight': 1.1}),
    ('ab-heavy', {'planner': 4, 'weight': 2.4}),
    # Give setups without an immediate nominal lead their own export budget.
    ('ab-bridge', {'planner': 4, 'lead': 0, 'gains': 3, 'weight': 1.35}),
    ('ab-stretch', {'planner': 4, 'lead': 2, 'gains': 5, 'weight': 1.9}),
)


def choose(stats, size, seed, base_steps, max_steps):
    """Plan one batch; reserve visits locally, never in durable statistics."""
    if not stats or size < 1 or not 1 <= base_steps <= max_steps <= 10**12 or abs(seed) > 10**15:
        raise ValueError('invalid window count, batch size or fp budget/seed')
    visits = [s.get('visits', 0) for s in stats]
    scores = [max(0, s.get('reward', 0) - s.get('penalty', 0)) for s in stats]
    total = sum(visits)
    trials = []
    for slot in range(total, total + size):
        # Cover every window first. Then even a losing arm gets a round-robin
        # slot every 4N jobs (not physical calls), independent of batch boundaries.
        if 0 in visits:
            i = visits.index(0)
        elif (slot - len(stats)) % 4 == 3:
            i = ((slot - len(stats)) // 4) % len(stats)
        else:
            i = max(range(len(stats)), key=lambda j: (scores[j], -visits[j], -stats[j].get('steps', 0)))
        v = visits[i]
        profile, options = _PROFILES[v % len(_PROFILES)]
        steps = min(max_steps, base_steps << min(40, (v + 1) // 2))
        trial_seed = (seed + v + 10**15) % (2 * 10**15 + 1) - 10**15
        trials.append(dict(index=i, visit=v, profile=profile,
                           options=dict(options, seed=trial_seed, steps=steps)))
        visits[i] += 1
        scores[i] //= 2
    return trials


def feedback(stat, rows, hi, improved):
    """Charge one failure per trial, even for twenty siblings at the same obstacle.

    Use input boundaries on the original suffix, never raw candidate frame counts.
    Until there are leading candidates, use other deaths as weaker evidence.
    """
    deaths, long_deaths = [], []
    finished = False
    long_tests = 0
    for r in rows:
        long_tests += 'full_stop' in r
        leading = (r['entry'] if r['entry'] is not None else r.get('carry', 0)) > 0
        if leading and 'checkpoint_gain' in r:
            finished = True
        if 'death_at' in r:
            deaths.append((leading, r['death_at'] - r['shift'], r['hazard']))
            if r.get('full_stop') == 'death':
                long_deaths.append(deaths[-1])
    leading_deaths = [d for d in deaths if d[0]]
    if leading_deaths:
        deaths = leading_deaths
    elif long_tests:
        # A window whose long replays usually finish must not be penalized
        # just because many speculative short repairs hit the same obstacle.
        deaths = long_deaths if 2*len(long_deaths) > long_tests else []

    # Surviving a new section with a lead earns another burst of repair effort.
    # Reaching the end repeatedly with the same tie is not new progress.
    beyond = max((min(hi, pos) for _, pos, _ in leading_deaths), default=0)
    frontier = stat.get('frontier', 0)
    progress = beyond >= frontier + 8 or (finished and not stat.get('converted'))
    if progress:
        stat['frontier'] = max(beyond, frontier)
    if finished:
        stat['converted'] = stat.get('converted', 0) + 1

    sites = stat.setdefault('hazards', [])
    if improved or progress:
        sites.clear()
        stat['penalty'] = 0
    if not deaths or finished or improved:
        stat['penalty'] = max(0, stat.get('penalty', 0) - 2)
        return progress

    # Match the most frequent failure to recent visits, tolerating small timing
    # shifts. Sites from stale visits age out of the bounded history.
    (ahead, pos, hazard), _ = Counter(deaths).most_common(1)[0]
    copies = sum(a == ahead and h == hazard and abs(t - pos) <= 8 for a,t,h in deaths)
    repeated = sum(a == ahead and h == hazard and abs(t - pos) <= 8 for a,t,h in sites)
    sites.append([ahead, pos, hazard])
    del sites[:-6]
    if repeated and 2 * copies >= len(deaths):
        stat['repeats'] = stat.get('repeats', 0) + 1
        stat['penalty'] = min(10, (2 if ahead else 1) * repeated + int(pos > hi))
    else:
        stat['penalty'] = max(0, stat.get('penalty', 0) - 1)
    return progress


def observe(stat, trial, *, gain, early, alive, novelty, steps, entry, rows, hi):
    """Commit one trial in dispatch order. Count actual Lite calls, not caps."""
    if trial['visit'] != stat.get('visits', 0):
        raise ValueError('out-of-order trial')
    delta = gain - max(stat.get('best_gain', 0), 0)
    # Never reward sheer volume; a fresh early event outranks a mere transition.
    signal = (4 if early else 2 if alive else 1) if novelty else 0
    new_entry = entry is not None and novelty and entry > stat.get('best_entry', 0)
    if new_entry:
        signal = 6 + min(4, entry - stat.get('best_entry', 0))
        stat['best_entry'] = entry
    if feedback(stat, rows, hi, new_entry or delta > 0):
        signal = max(signal, 6)
    if delta > 0:
        signal = 16 + min(delta, 8)
    stat.update(visits=trial['visit'] + 1, best_gain=max(stat.get('best_gain', 0), gain),
                reward=stat.get('reward', 0) // 2 + signal, last_profile=trial['profile'])
    for name, count in (('steps', steps), ('early', early), ('alive', alive), ('novelty', novelty)):
        stat[name] = stat.get(name, 0) + count
