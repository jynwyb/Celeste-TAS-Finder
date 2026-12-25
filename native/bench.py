#!/usr/bin/env python3
"""Warm RPC benchmark with independent restores and sampled prefixes."""
import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'finder'))
from core import CH, Sim, human, pack, req


def bench(sim, name, batch):
    start = time.perf_counter()
    result = sim.ask(dict(batch=batch))
    elapsed = time.perf_counter() - start
    if not result.get('ok') or len(result['results']) != len(batch):
        raise RuntimeError(str(result)[:200])
    if not all(r['ok'] for r in result['results']):
        raise RuntimeError('Batch returned a failed replay')
    frames = sum(r['count'] for r in result['results'])
    row = dict(name=name, requests=len(batch), requested_frames=frames, seconds=round(elapsed, 4),
               requests_per_second=round(len(batch) / elapsed, 1))
    print(json.dumps(row), flush=True)
    return row, result['results']


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('segment', choices=CH, default='1A', nargs='?')
    p.add_argument('--out', type=Path)
    args = p.parse_args()
    name = args.segment
    h = human(name)
    rows = []
    with Sim(CH[name]['start']) as sim:
        warm = sim.ask(req(h[:128], name))
        if not warm.get('ok'):
            raise RuntimeError(warm)
        for length in (16, 64, 256):
            queries = [req(h[:length-i%4], name, rows='last') for i in range(64)]
            rows.append(bench(sim, 'restore-' + str(length), queries)[0])
        points = [dict(inputs=pack(h[:i]), stop_on_death=False, stop_on_cutscene=False, stop_on_room=False,
                       rows='last', player=True) for i in range(0, min(len(h), 3072), 32)]
        stats, results = bench(sim, 'prefix-samples', points)
        rows.append(stats)
        for i in (0, 1, len(points)//2, len(points)-1):
            isolated = sim.ask(points[i])
            if isolated != results[i]:
                raise RuntimeError(f'Prefix {i} disagrees with independent replay')
        stats, results = bench(sim, 'chapter', [req(h, name, rows='last')])
        if not results[0].get('terminal'):
            raise RuntimeError('Chapter did not finish')
        rows.append(stats)
    if args.out:
        args.out.write_text(json.dumps(rows, indent=2) + '\n')


if __name__ == '__main__':
    main()
