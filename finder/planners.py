import argparse
import json
import subprocess
from core import FP, ROOT


def bounded(kind, low, high):
    def parse(value):
        x = kind(value)
        if not low <= x <= high:
            raise argparse.ArgumentTypeError(f'expected a value in [{low}, {high}]')
        return x

    return parse


def metrics(log):
    stats = {}
    for line in log.splitlines():
        if line.startswith('[route] '):
            entry = json.loads(line[8:])
            index = entry['window']
            if index in stats or not (entry['steps'] == entry['beam_steps'] + entry['open_steps'] <= entry['limit']):
                raise ValueError(f'inconsistent search metrics for window {index}')
            stats[index] = entry
        elif line.startswith('[lineage] '):
            entry = json.loads(line[10:])
            stats[entry['window']]['lineage'] = entry
    return stats


def checked(stats, job, index):
    """An older binary ignores the option. Do not report that as a benchmark."""
    window = job['wins'][index] if 'wins' in job else job
    mode = window.get('planner', job.get('planner', 0))
    if stats.get('planner', 0) != mode or (mode and stats['limit'] != window.get('steps', job.get('steps', 2000000))):
        raise RuntimeError('fp 未执行指定搜索器或预算，请重新编译并检查 FPBIN')
    if job.get('prefix') and stats.get('tree_hops') != len(job['prefix']):
        raise RuntimeError('fp 未执行指定的连续跨房搜索，请重新编译并检查 FPBIN')
    return stats


def decisions(requests):
    """One fp process per batch, one null-terminated result per request."""
    if not requests:
        return []
    data = ''.join(json.dumps(q, allow_nan=False)+'\n' for q in requests)
    proc = subprocess.run([FP, '--policy'], input=data, text=True, stdout=subprocess.PIPE,
                          cwd=ROOT, check=True, timeout=60)
    groups = [[]]
    for line in proc.stdout.splitlines():
        row = json.loads(line)
        if row is None:
            groups.append([])
        else:
            groups[-1].append(row)
    if len(groups) != len(requests)+1 or groups[-1]:
        raise RuntimeError('incomplete fp policy response')
    return groups[:-1]


def order(op, items, rows):
    if len(items) < 2:
        return items
    (ids,) = decisions([dict(op=op, rows=rows)])[0]
    if sorted(ids) != list(range(len(items))):
        raise ValueError('invalid fp permutation')
    return [items[i] for i in ids]
