"""Deterministic budget allocation for independent bounded fp windows."""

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
    scores = [s.get('reward', 0) for s in stats]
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


def observe(stat, trial, *, gain, early, alive, novelty, steps, entry=None):
    """Commit one trial in dispatch order. Count actual Lite calls, not caps."""
    if trial['visit'] != stat.get('visits', 0):
        raise ValueError('out-of-order trial')
    delta = gain - max(stat.get('best_gain', 0), 0)
    # Never reward sheer volume; a fresh early event outranks a mere transition.
    signal = (4 if early else 2 if alive else 1) if novelty else 0
    if entry is not None and novelty and entry > stat.get('best_entry', 0):
        signal = 6 + min(4, entry - stat.get('best_entry', 0))
        stat['best_entry'] = entry
    if delta > 0:
        signal = 16 + min(delta, 8)
    stat.update(visits=trial['visit'] + 1, best_gain=max(stat.get('best_gain', 0), gain),
                reward=stat.get('reward', 0) // 2 + signal, last_profile=trial['profile'])
    for name, count in (('steps', steps), ('early', early), ('alive', alive), ('novelty', novelty)):
        stat[name] = stat.get(name, 0) + count
