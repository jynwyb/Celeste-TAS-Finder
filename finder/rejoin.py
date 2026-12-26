"""Pure local rejoin operators. Absolute input *boundaries* are zero based.

A boundary b is after H[b-1]. Native event counts are therefore already
boundaries, but relative to the checkpoint. Times are never used to pick an
anchor. Local merit is only an allocation hint, not a full-route verdict.
"""
from dataclasses import dataclass
from hashlib import sha256
from math import hypot

from core import T, expand, pack
from planners import decisions


@dataclass(frozen=True)
class Move:
    a: int
    b: int
    keys: list
    kind: str
    off: float = 0.0

    @property
    def shift(self):
        return len(self.keys) - (self.b - self.a)

    @property
    def seam(self):
        return self.a + len(self.keys)

    def apply(self, H, start=0, end=None):
        if not 0 <= start <= self.a <= self.b <= (len(H) if end is None else end) <= len(H):
            raise ValueError('replacement outside reference')
        return H[start:self.a] + self.keys + H[self.b:end]

    def record(self):
        return dict(a=self.a, b=self.b, inputs=pack(self.keys), kind=self.kind, off=self.off)

    @classmethod
    def load(cls, r):
        return cls(r['a'], r['b'], expand(r['inputs']), r['kind'], r['off'])


def identity(keys):
    # Literal input sequence, not a projected state, endpoint or clock.
    return sha256('\n'.join(keys).encode()).hexdigest()


def route(answer, after=0):
    return [(k, name) for n, k, name in answer['events'] if n > after and k in ('room', 'entered', 'reenter')]


def matched_events(ref, replay, e):
    """Zip the common route prefix; never jump forward to a later same-name room."""
    def events(r, base):
        return (v for v in r['events'] if v[0] > base and v[1] in ('room', 'entered', 'reenter'))
    for old, new in zip(events(ref, e), events(replay, 0)):
        if old[1:] != new[1:] or old[1] == 'reenter':
            break
        yield old[1], old[0], new[0]


def gap(x, y):
    if min(len(x), len(y)) < 8 or None in x[1:8] or None in y[1:8]:
        return 1000.0
    return (hypot(x[1]-y[1], x[2]-y[2]) + hypot(x[3]-y[3], x[4]-y[4]) / 60
            + 3 * (x[5] != y[5]) + 2 * (x[6] != y[6]) + (x[7] != y[7]))


def phase(ref, x, e, move, continued_from=None):
    """Report signed event and fixed-suffix clock differences in IGT frames.

    Even a short trace which dies can have a valid, useful earlier event.
    The compared end boundary on H is determined by the copied suffix.
    """
    ge = ref['times'][e-1] if e else 0
    n = x['count']
    end = e + n - move.shift
    p = dict(entry=None, room=None, entry_gap=None, age=None, post=None, ld=None,
             drift=None, distance=None, pivot=None)
    if move.b <= end <= len(ref['times']) and end:
        p['ld'] = (ref['times'][end-1] - ge - x['time']) / T
        p['distance'] = gap(ref['frames'][end-1], x['frames'][-1])
    for kind, r, c in matched_events(ref, x, e):
        if not (1 <= c <= n and 1 <= r <= len(ref['times'])):
            raise ValueError('bad event boundary')
        diff = (ref['times'][r-1] - ge - x['times'][c-1]) / T
        # A continuation replays an already earned transition. Do not count
        # that entry again as a new success for every descendant.
        if continued_from is not None and r <= continued_from:
            if r == continued_from and kind == 'entered':
                p['carry'] = diff
            continue
        if kind == 'room':
            p['room'] = diff
        if kind == 'entered':
            p.update(entry=diff, entry_gap=gap(ref['frames'][r-1], x['frames'][c-1]),
                     drift=e + c - move.shift - r, age=n-c)
            if p['ld'] is not None:
                p['post'] = ((ref['times'][end-1] - ref['times'][r-1]) - (x['time'] - x['times'][c-1])) / T
            break
    # Earliest large discrepancy on the copied suffix, not just the last hazard.
    for k in range(move.b, min(end, len(ref['frames']))):
        if gap(ref['frames'][k], x['frames'][k + move.shift - e]) >= 3:
            p['pivot'] = k + move.shift
            break
    return p


def anchor_batch(H, ref, pairs, e, hi, radius):
    """Send only observed event boundaries and a small seam neighborhood."""
    requests, moves = [], []
    for move, x in pairs:
        if radius <= 0 or e + x['count'] < move.seam:
            continue
        k = move.seam - e - 1
        low = max(move.a + 1, move.b - radius)
        high = min(hi, len(ref['frames']), move.b + radius) if k >= 0 else 0
        for n, kind, _ in ref['events']:
            if kind in ('room', 'entered', 'reenter'):
                if n <= move.b:
                    low = max(low, n)
                else:
                    high = min(high, n - 1)
                    break
        requests.append(dict(op='anchors', b=move.b, seam=move.seam, hi=hi, radius=radius,
            events=[(kind,r,e+c-move.shift) for kind,r,c in matched_events(ref,x,e)],
            low=low, high=high, gaps=[gap(x['frames'][k],ref['frames'][i-1]) for i in range(low,high+1)]))
        moves.append(move)
    for m, edits in zip(moves, decisions(requests), strict=True):
        for kind, b, old in edits:
            if not (m.a < b <= hi and m.b <= old <= hi and abs(old-b) <= radius):
                raise ValueError('invalid fp anchor')
            yield Move(m.a, b, m.keys + H[m.b:old], kind, m.off)


def scoped(H, keys, lo, hi):
    return (0 <= lo <= hi <= len(H) and len(keys) >= lo + len(H) - hi
            and keys[:lo] == H[:lo] and keys[hi + len(keys)-len(H):] == H[hi:])


def align_wait(H, move, p, observed_end, hi, radius):
    """Recover an early transition lost to an unchanged run of held inputs.

    The ideal splice skips -drift rows just before the matched entry. Slide
    that splice back into the permitted region only when the resulting input
    stream is identical. Never remove a command, a tap, or an analog row.
    """
    drift = p['drift']
    if (not (p['entry'] or 0) > 0 or p['ld'] is None or p['ld'] >= p['entry']
            or drift is None or not -radius <= drift < 0 or p['age'] is None):
        return None
    entry = observed_end - p['age'] - move.shift - drift
    b = min(entry, hi)
    start = b + drift
    if not move.b < start < b <= entry <= len(H):
        return None
    held = H[start-1]
    if (held not in ('1','1,L','1,R','1,U','1,D','1,G')
            or any(row != held for row in H[start:entry])):
        return None
    return Move(move.a, b, move.keys + H[move.b:start], 'sync', move.off)


def verdict(H, keys, ref, answer, lo, hi, problem=None):
    """Authoritative, chapter-start-only acceptance; return signed ticks or None."""
    if not scoped(H, keys, lo, hi) or answer.get('ok') is not True or answer.get('error'):
        return None
    if (not answer.get('terminal') or (answer['stop'], answer['detail']) != (ref['stop'], ref['detail'])
            or type(answer.get('count')) is not int or not 0 < answer['count'] <= len(keys)
            or not isinstance(answer.get('events'), list)
            or any(type(answer.get(k)) is not int for k in ('time', 'chapterTime', 'fileDelta'))):
        return None
    if any(v[1] == 'death' for v in answer['events']) or route(ref) != route(answer):
        return None
    if problem:
        # A fixed-array suffix alone does not prove the in-game region ended
        # at that boundary. Check the actual room transitions as the judge does.
        from bench import rules
        def recording(ks, y):
            first = problem['rooms'][0] if problem.get('room_index', [None])[0] == 0 else None
            return {'按键': pack(ks), '房间': [[0, first, 0]] +
                    [[n-1, name, None] for n, kind, name in y['events'] if kind == 'room']}
        if rules.broken(rules.outside(recording(H, ref), recording(keys, answer), problem['rooms'])):
            return None
    gain = ref['time'] - answer['time']
    if ref['chapterTime'] - answer['chapterTime'] != gain:
        return None
    return gain, ref['fileDelta'] - answer['fileDelta']
