"""Prepare per-problem starts and missing Lite maps using local game files."""

import argparse
import json
from pathlib import Path
import sys

from check import paths, problems, read, tasfile
import decals

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'native'))
from cli import FORMAT, boot
from maps import export
from worker import call


SIDES = {'Normal': 'A', 'BSide': 'B', 'CSide': 'C'}


def make_start(directory, out):
    q = read(directory / 'problem.json')
    # Practice runs should not require a separate, current TAS checkout.
    target = Path(paths.DATA) / (q['chapter'] + '.map')
    if not target.exists():
        source = (paths.MAPS, q['map_sid'], q['map_side'])
        world = decals.add(export(*source), decals.bin_path(*source))
        with target.open('x', encoding='utf-8') as f:
            json.dump(world, f, ensure_ascii=False)
    flat = tasfile.flatten(directory / q['old_tas'])
    line = q['start_line']
    has_quit = any(s.strip().lower() == 'saveandquitreenter' for s in flat[line - 1:])
    key = boot(flat[:line - 1], has_quit)
    reply = call({'id': key, 'info': True})
    if not reply.get('ok'):
        raise RuntimeError(f"{q['id']} 起点加载失败：{reply}")
    level = reply['info']
    if level['sid'] != q['map_sid'] or SIDES.get(level['side']) != q['map_side']:
        raise RuntimeError(f"{q['id']} 起点章节不符：{level['sid']} {level['side']}")
    path = out / q['id'] / Path(q['start']).name
    path.parent.mkdir(parents=True, exist_ok=True)
    spec = dict(format=FORMAT, id=key, level=level, chapter=q['chapter'], line=line)
    path.write_text(json.dumps(spec, indent=2) + '\n', encoding='utf-8')
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('ids', nargs='*')
    args = parser.parse_args()
    found = problems()
    for name in args.ids or found:
        if name not in found:
            parser.error(f'未知题号：{name}')
    for name in args.ids or found:
        print(name, make_start(found[name], args.out.resolve()), flush=True)


if __name__ == '__main__':
    main()
