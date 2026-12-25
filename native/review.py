#!/usr/bin/env python3
"""Rebuild a Finder result as a TAS, check both clocks and independently run the pair."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
from itertools import groupby

from cli import boot
import core
import tas
import tasfile
import stock


def timing(ticks):
    frames, r = divmod(ticks, core.T)
    if r:
        raise ValueError('Non-integral timing')
    minutes, rest = divmod(frames*17, 60000)
    seconds, ms = divmod(rest, 1000)
    return f'{minutes}:{seconds:02d}.{ms:03d}({frames})'


def physical(frame):
    # Convert the same composite key bindings as Bridge.Key. Refuse to
    # manufacture analog angles from rounded coordinates.
    raw = frame.split(',')[1:]
    keys = set(raw)
    out = set()
    for k in raw:
        if k in ('J','K','G','Z','V','L','R','U','D','X','N') or k.startswith('A:'):
            out.add(k)
        elif k in ('P','Y'):
            out.add({'P':'S','Y':'C'}[k])
        elif k == 'C':
            if 'J' not in keys:
                out.add('O')
        elif k == 'T':
            if not keys.intersection(('N','X')):
                out.add('N')
        elif not (k == 'B' and keys.intersection(('X','Y'))):
            raise ValueError(f'Cannot express {k} as CelesteTAS input')
    return tuple(sorted(out))


def raw_keys(frame, sticks):
    k = physical(frame)
    buttons = [a for a in k if not a.startswith('A:')]
    analog = [a for a in k if a.startswith('A:')]
    for a in analog:
        if a not in sticks:
            raise ValueError(f'No lossless source angle for {a}')
        buttons.extend(sticks[a])
    return ','.join(buttons)


def restore_line(s):
    # flatten puts console / Unsafe / Add directives into comments. Do not
    # enable other commands from user comments.
    if s.startswith('#! ') and re.fullmatch(
            r'console (?:load|hard|rmx2|hearts) \d+|Unsafe|Add \d+', s[3:], re.I):
        return s[3:]
    return s


def render(flat, doc, before, after, edits):
    indices = doc['locations']
    if len(indices) != len(before):
        raise ValueError('TAS source and plan have different lengths')
    source = {}
    sticks = {}
    for i, (number, offset) in enumerate(indices):
        source.setdefault(number, []).append(i)
        if 'A:' in before[i] and offset == 0:
            parts = [p.strip() for p in flat[number-1].partition('#')[0].split(',')]
            for j, token in enumerate(parts):
                if token.upper() == 'F':
                    stick = ['F']
                    for value in parts[j+1:j+3]:
                        if not re.fullmatch(r'[-+.0-9eE]+', value):
                            break
                        stick.append(value)
                    sticks[next(k for k in before[i].split(',') if k.startswith('A:'))] = stick
    insert = {}
    deleted = set()
    pos = 0
    assembled = []
    for edit in edits:
        a,b = edit['原稿下标']
        w = core.expand(edit['新按键'])
        if not (pos <= a < len(before) and a <= b <= len(before)):
            raise ValueError('Overlapping or out-of-range edit')
        if core.expand(edit['旧按键']) != before[a:b]:
            raise ValueError('Source controls do not match the edit')
        assembled.extend(before[pos:a]+w)
        pos = b
        if a in insert:
            raise ValueError('Overlapping insertion')
        insert[a] = [raw_keys(k, sticks) for k in w]
        deleted.update(range(a,b))
    if assembled+before[pos:] != after:
        raise ValueError('Edit list does not reproduce the output plan')
    output=[]
    for number,s in enumerate(flat,1):
        locations=source.get(number,[])
        if not any(i in insert or i in deleted for i in locations):
            output.append(restore_line(s))
            continue
        text, _, comment = s.partition('#')
        if (not tasfile.FRAME.fullmatch(text.strip()) or
                int(text.split(',')[0]) != len(locations) or
                locations[-1]-locations[0]+1 != len(locations)):
            raise ValueError(f'Edit crosses a macro on line {number}. Preserve it or review manually.')
        old=text.partition(',')[2].strip()
        items=[]
        for i in locations:
            items.extend(insert.get(i,[]))
            if i not in deleted:
                items.append(old)
        if comment:
            output.append('#'+comment)
        for key, group in groupby(items):
            output.append(f"{len(list(group)):4d}" + (','+key if key else ''))
    return output


def replay(sim, name, controls):
    y=sim.ask(core.req(controls,name,stop_on_death=True,rows='last',finish=True,death_cause=True))
    if not y.get('terminal') or y.get('deathCauses') or y['count']!=len(controls):
        raise ValueError('Failed full playback: '+str(y)[:350])
    route=[]
    menu=[]
    for step, kind, detail in y['events']:
        if kind in ('room','entered','exit','reenter','heart'):
            route.append([kind,detail])
        if kind == 'reenter':
            pause=next((i for i in range(step-1,-1,-1) if 'P' in controls[i].split(',')),None)
            if pause is None:
                raise ValueError('Unmatched menu re-entry')
            menu.append(controls[max(0,pause-1):step+2])
    return dict(chapter=y['chapterTime']//core.T,file=y['fileTime']//core.T,
                end=[y['room'],y['stop'],y['detail']],route=route,menu=menu)


def audit_pair(name, before, after):
    with core.Sim(core.CH[name]['start']) as sim:
        a=replay(sim,name,before)
        b=replay(sim,name,after)
    valid=all(a[k]==b[k] for k in ('menu','route','end'))
    savings={k:a[k]-b[k] for k in ('chapter','file')}
    better=valid and min(savings.values())>=0 and max(savings.values())>0
    return dict(segment=name,before=a,after=b,savings=savings,same_route_and_menus=valid,faster=better)


def load_plan(path):
    x=json.loads(path.read_bytes())
    return core.expand(x['inputs'] if isinstance(x,dict) else x)


def review(repo, output, dest):
    result=json.loads((output/'结果.json').read_bytes())
    name=result['章']
    cfg=core.CH[name]
    original=repo / Path(cfg['tas']).name
    flat=tasfile.flatten(original)
    first=int(cfg['line'])
    start=json.loads(Path(cfg['start']).read_bytes())
    prefix=boot(flat[:first-1],any(s.strip().lower()=='saveandquitreenter' for s in flat[first-1:]))
    if prefix != start['id']:
        raise ValueError('The supplied TAS does not lead to this start')
    before,after=[load_plan(output/f'{t}.json') for t in ('原稿','改稿')]
    dest.mkdir(parents=True,exist_ok=False)
    source=dest/'source'
    source.mkdir()
    for file in repo.glob('*.tas'):
        shutil.copyfile(file,source/file.name)
    shutil.copyfile(original,source/'before.tas')
    staged=source/'flattened.tas'
    staged.write_text('\n'.join(flat)+'\n')
    if core.tasplan(staged,name)!=before:
        raise ValueError('Use the exact TAS used to start Finder')
    mode='Ignore'
    for s in flat[:first-1]:
        if match:=tas._ANALOG_MODE.fullmatch(s.strip()):
            mode=match[1]
    document=tas.load(staged,first,None,mode)
    lines=render(flat,document,before,after,result['改动'])
    staged.unlink()
    candidate=source/'after.tas'
    candidate.write_text('\n'.join(lines)+'\n')
    rebuilt=core.tasplan(candidate,name)
    if not rebuilt or list(map(physical,rebuilt))!=list(map(physical,after)):
        raise ValueError('TAS did not round trip exactly to the plan')
    check=audit_pair(name,before,rebuilt)
    check['source_sha256']=hashlib.sha256(original.read_bytes()).hexdigest()
    if not check['same_route_and_menus']:
        raise ValueError('Candidate changed route, terminal, or save/quit controls')
    # A flattened Read section can contain timing from another entry file.
    # Only keep the timing annotations belonging to this chapter.
    labels=[m[1] for s in tasfile.read_lines(original) if (m:=tasfile.TIME.fullmatch(s.strip()))]
    lines=['' if tasfile.TIME.fullmatch(s.strip()) else s for s in lines]
    for label in labels:
        kind=label.lower().removesuffix('time')
        lines.append(f"{label}: "+timing(check['after'][kind]*core.T))
    candidate.write_text('\n'.join(lines).rstrip()+'\n')
    print(name,check['savings'],flush=True)
    (dest/'review.json').write_text(json.dumps(check,indent=2)+'\n')
    check['stock']=stock.verify(source,['before.tas','after.tas'],dest/'stock',trace=False)
    check['accepted']=check['stock'] and check['faster']
    (dest/'review.json').write_text(json.dumps(check,indent=2)+'\n')
    print('Accepted:',check['accepted'])
    return check


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repo',type=Path)
    parser.add_argument('result',type=Path)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    raise SystemExit(not review(args.repo,args.result,args.out)['accepted'])
