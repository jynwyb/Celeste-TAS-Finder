"""Translate the game's BinaryPacker map to Finder's world-coordinate format."""
from pathlib import Path

import decals


def entity(node, x, y):
    a = node['a']
    out = dict(type=node['n'], x=x+a.get('x', 0), y=y+a.get('y', 0),
               attrs={k: v for k, v in a.items() if k not in ('x','y','id','width','height')})
    for k in ('id','width','height'):
        if k in a:
            out[k] = a[k]
    nodes = [[x+p['a']['x'], y+p['a']['y']] for p in node['c'] if p['n']=='node']
    if nodes:
        out['nodes'] = nodes
    return out


def export(folder, sid, side):
    path = Path(decals.bin_path(folder, sid, side))
    root = decals.read_bin(path)
    sections = {s['n']: s['c'] for s in root['c']}
    rooms = []
    for level in sections['levels']:
        a = level['a']
        x, y = a['x'], a['y']
        room = dict(a, name=a['name'].removeprefix('lvl_'))
        groups = {s['n']: s for s in level['c']}
        for key in ('entities', 'triggers'):
            room[key] = [entity(e, x, y) for e in groups.get(key, {}).get('c', [])]
        text = groups.get('solids', {}).get('a', {}).get('innerText', '')
        room['solids'] = [''.join('.' if c == '0' else '#' for c in line) for line in text.splitlines()]
        rooms.append(room)
    filler = [[8*rect['a'][k] for k in ('x','y','w','h')] for rect in sections.get('Filler', ())]
    return dict(sid=sid, side=side, rooms=rooms, filler=filler)
