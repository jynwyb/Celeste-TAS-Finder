"""Prepare AceBeam reference windows and their Lite track files."""
import json
import ext
from core import DATA, Sim, T, pack, rooms

AX = ('x', 'y', 'vx', 'vy')


def build(z, H, rh, j, left, right, forced, plan, dest, tag, through=False):
    ch, st = z.ch, z.start
    dest.mkdir()
    with Sim(st) as S0:
        mh = rooms(rh)
        Tm, F = rh['times'], [v if len(v) > 7 else v + [None] * (8 - len(v)) for v in rh['frames']]
        e = mh[j - 1][2] + 1 if j else 0
        last = j >= len(mh)
        ih = mh[j][0] if not last else min(len(H), len(Tm)) - 1
        name = mh[j - 1][1] if j else json.load(open(st)).get('level', {}).get('room')
        if last:
            ih = next(
                (v[0] - F[0][0] for v in rh.get('events') or [] if v[1] == 'heart' and v[0] - F[0][0] > e + 10), ih
            )  # 最后一间：碰到水晶之心就算到头，后面是过场
        maxd = max([f[6] for f in F[e : ih + 1] if f[6] is not None] or [1])
        nz = (
            lambda i, st='Normal': 0 < i < len(Tm) - 1 and Tm[i] > Tm[i - 1] and Tm[i + 1] > Tm[i] and F[i][5] == st
        )
        starts = [e]
        brk = {
            i
            for i in range(e + 1, ih)
            if (
                F[i][5] == 'Normal'
                and F[i - 1][5] in ('Dummy', 'IntroJump', 'IntroWalk', 'IntroWakeUp', 'IntroRespawn')
            )
            or (None not in (F[i][1], F[i - 1][1]) and abs(F[i][1] - F[i - 1][1]) + abs(F[i][2] - F[i - 1][2]) > 40)
        }  # 剧情刚完、人被挪走：前面的窗口过不来，马上另开一个
        while True:
            s0 = starts[-1]
            nx = None
            sb = False
            for i in range(s0, ih - 12):
                sb |= i in brk
                d = (Tm[i] - (Tm[s0 - 1] if s0 else 0)) / T
                if (
                    nz(i)
                    and (d >= z.stride or sb)
                    or d >= z.stride + 30
                    and F[i][5] in ('Climb', 'StarFly', 'Swim', 'Launch', 'RedDash', 'Dash')
                    and nz(i, F[i][5])
                ):
                    nx = i + 1
                    break  # 很久没有平常状态（羽毛里）就在别的状态里开
            if nx is None:
                break
            starts.append(nx)
        if forced:
            starts = sorted(set(forced))
        starts = [a for a in starts if left <= a < right]
        E2 = {x: ext.pushfrom(F, Tm, e, x) for x in starts}
        more = {e} | set(E2.values())
        R = S0.ask(
            {
                'batch': [
                    dict(
                        inputs=pack(H[:x]),
                        stop_on_death=False,
                        stop_on_room=False,
                        stop_on_cutscene=False,
                        rows='last',
                        player=True,
                    )
                    for x in sorted(set(starts) | more)
                ]
            }
        )['results']
        PL = {x: r.get('player') for x, r in zip(sorted(set(starts) | more), R)}
        X = ext.load(ch, st, H, False, tag)
        X['ch'] = ch
        X['sp'] = ext.spload(ch, st, H, e, ih, False, tag)
        PZ = ext.pauses(X, Tm)
        WN = []
        indices = []
        for a in starts:
            if not PL.get(a):
                continue
            b0 = Tm[a - 1] if a else 0
            Nx = round((Tm[ih] - b0) / T)
            hz = z.hor
            ex = Nx <= hz + 10 and not last
            N = Nx if ex else min(hz, Nx - 1)
            idx = []
            q = max(0, a - 1)
            # Even the final playable frame can be the first edge of a multi-room path.
            if N < (1 if through and ex else 8):
                continue
            for t in range(N + 1):
                while q + 1 <= ih and Tm[q + 1] <= b0 + t * T + 5:
                    q += 1
                idx.append(q)
            hx = F[ih]
            dx = dy = 0
            if ex:
                fe = F[mh[j][2]] if j < len(mh) and mh[j][2] else hx
                dx, dy = fe[1] - hx[1], fe[2] - hx[2]
            ax, sg = ('x', 1 if dx >= 0 else -1) if abs(dx) >= abs(dy) else ('y', 1 if dy > 0 else -1)
            rw = [[float(v or 0) for v in F[i][1:5]] for i in idx]
            rw[0] = (
                rw[0]
                if a
                else [float(PL[a]['Position'][k] + PL[a]['movementCounter'][k]) for k in (0, 1)]
                + [float(v) for v in PL[a]['Speed']]
            )
            en = F[mh[j][2]] if ex and j < len(mh) and mh[j][2] else hx
            WN.append(
                dict(
                    a=a,
                    n=N,
                    ax=ax,
                    sg=sg,
                    rows=rw,
                    ok=dict(zip(AX, [[int(round(float(v or 0)))] for v in en[1:5]])),
                    spec={g: abs(float(en[1 + i] or 0) - float(hx[1 + i] or 0)) > 0.51 for i, g in enumerate(AX)},
                    scale={
                        g: max(1.0, abs(float(hx[3 + i] or 0)) / 60) if g in 'xy' else 10.83 if g == 'vx' else 15.0
                        for i, g in enumerate(AX)
                    },
                    exitwin=ex,
                    taus=list(range(6, N + 1)),
                    pa=PL[a],
                )
            )
            e2 = E2[a] if PL.get(E2[a]) else e
            pr = ext.pre(Tm, e2, a)
            w2 = ext.wnd(X, max(0, e2 - 1))
            (
                e2 != e
                and WN[-1].update(
                    e=e2,
                    pe=PL[e2],
                    **({'wne': w2 or [0, 0, 0, 0]} if w2 or ext.wnd(X, max(0, e - 1)) else {}),
                    **({'the': X['theo'][max(0, e2 - 1)]} if X.get('theo', {}).get(max(0, e2 - 1)) else {}),
                )
            )
            ext.extra(X, idx, WN[-1], f'{dest}/k{len(WN)}.trk', pr)
            ext.keyinfo(WN[-1], idx, H, PZ, pr, e2)
            ext.sprow(X, idx, WN[-1], a, 18.0)
            indices.append(idx)
        J = dict(
            planner=4, frontierMiB=z.frontier_mib,
            map=f'{DATA}/{ch}.map',
            room=name,
            state=st,
            plan=str(plan),
            e=e,
            lead=1,
            maxd=maxd,
            core=ch[0] == '8',
            W=40000,
            sec=z.timeout,
            lanes=1,
            n_out=60,
            B=18.0,
            per=2,
            mode=2,
            al=0.15,
            cr=0.125,
            minp=14,
            M=8,
            m_out=500,
            mo=2.2,
            strat=0,
            pe=PL[e],
            wins=WN,
            **({'the': X['theo'][max(0, e - 1)]} if X.get('theo', {}).get(max(0, e - 1)) else {}),
            **({'wne': ext.wnd(X, max(0, e - 1))} if ext.wnd(X, max(0, e - 1)) else {}),
        )
        return J, indices
