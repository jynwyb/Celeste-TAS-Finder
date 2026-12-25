"""Shared options and accounting for the optional bounded planners."""

import argparse
import json

PLANNERS = {'legacy': 0, 'beam': 1, 'astar': 2, 'hybrid': 3}


def bounded(kind, low, high):
    def parse(value):
        x = kind(value)
        if not low <= x <= high:
            raise argparse.ArgumentTypeError(f'expected a value in [{low}, {high}]')
        return x

    return parse


def add_options(parser):
    group = parser.add_argument_group('单窗口搜索器（默认沿用上游搜索）')
    group.add_argument('--planner', choices=PLANNERS)
    group.add_argument('--steps', type=bounded(int, 1, 10**12), help='每窗探索的物理调用上限，默认 2000000')
    group.add_argument('--frontier-mib', type=bounded(int, 8, 8192), help='每个搜索进程的候选池目标容量，默认 192 MiB')
    group.add_argument('--open-share', type=bounded(float, .01, .95), help='混合搜索中优先队列的目标份额，默认 0.27')
    group.add_argument('--terrain', type=bounded(float, 0, 1), help='地形距离在优先队列中的权重，默认 0.68')
    group.add_argument('--no-feedback', action='store_true', help='关闭优先队列回流，供对照试验使用')


def parse_args(parser, args=None):
    z = parser.parse_args(args)
    name = z.planner
    if name in (None, 'legacy') and (z.steps is not None or z.frontier_mib is not None):
        parser.error('--steps 和 --frontier-mib 需要 --planner beam、astar 或 hybrid')
    if name != 'hybrid' and (z.open_share is not None or z.no_feedback):
        parser.error('--open-share 和 --no-feedback 需要 --planner hybrid')
    if name not in ('hybrid', 'astar') and z.terrain is not None:
        parser.error('--terrain 需要 --planner hybrid 或 astar')
    return z


def flags(z):
    """Forward exactly the requested options. Also part of each resume key."""
    result = []
    for key in ('planner', 'steps', 'frontier_mib', 'open_share', 'terrain'):
        value = getattr(z, key, None)
        if value is not None:
            result.extend(['--' + key.replace('_', '-'), str(value)])
    if getattr(z, 'no_feedback', False):
        result.append('--no-feedback')
    return result


def configure(job, z):
    """Apply explicit CLI options after --x. Legacy callers may omit them all."""
    name = getattr(z, 'planner', None)
    if name:
        job['planner'] = PLANNERS[name]
    for key, field in [('steps', 'steps'), ('frontier_mib', 'frontierMiB'), ('open_share', 'openShare'),
                       ('terrain', 'terrain')]:
        value = getattr(z, key, None)
        if value is not None:
            job[field] = value
    if getattr(z, 'no_feedback', False):
        job['feedBack'] = 0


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
    return stats
