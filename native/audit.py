#!/usr/bin/env python3
"""Compare actual Finder JSON replays against independent CelesteTAS ExportGameInfo traces."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'finder'))
import core
import tasfile


def read_trace(path):
    with path.open(encoding='utf-8-sig') as f:
        if not f.readline().startswith('Line\tInputs\tFrames\tTime\tPosition\tSpeed\tState'):
            raise ValueError(f'Unexpected game trace header in {path}')
        return {int(row[2]):row for line in f if (row:=line.rstrip('\n').split('\t')) and len(row)>=4}


def position(row):
    return [float(a) for k in (4,5) for a in row[k].split(',')]


def control_jitter(trace, other):
    # Only allow a positional offset in an uninterrupted hands-off sequence
    # which also varied between two independent executions of the original.
    volatile=set()
    varying=0
    if other is None:
        return volatile,varying
    if trace.keys()!=other.keys():
        raise ValueError('The two reference replays have different frame indices')
    for i,row in trace.items():
        b=other[i]
        if row[:9]==b[:9]:
            continue
        if (len(row)<9 or len(b)<9 or row[:4]!=b[:4] or row[5:9]!=b[5:9]
                or 'NoControl' not in row[7]
                or any(abs(x-y)>2.000001 for x,y in zip(position(row),position(b)))):
            raise ValueError(f'Reference replays disagree on controlled state or time at {i}')
        varying+=1
        if i in volatile:
            continue
        volatile.add(i)
        for direction in (-1,1):
            j=i+direction
            while j in trace and len(trace[j])>=9 and 'NoControl' in trace[j][7]:
                volatile.add(j)
                j+=direction
    return volatile,varying


def compare(start, result, trace, other=None):
    # In Finder a SaveAndQuitReenter command contains only the 31 wipe inputs.
    # CelesteTAS also indexes the menu. Recover the boundary from the reference.
    base=start['level']['frame']
    origin=start['level']['time']
    events={}
    for step,event,detail in result['events']:
        events.setdefault(step,[]).append(event)
    compared=missing=0
    volatile,stock_variation=control_jitter(trace,other)
    jitter=set()
    max_controlled=[0.0]*4
    mismatches={}
    maxima=[0.0]*4
    manual=False

    def difference(key, expected, actual):
        desc=mismatches.setdefault(key,dict(count=0,first=dict(input=step,frame=ref,expected=expected,actual=actual)))
        desc['count']+=1

    if len(result['frames'])!=result['count'] or len(result['times'])!=result['count']:
        raise ValueError('Incomplete replay rows')
    for row,ticks in zip(result['frames'],result['times']):
        step=row[0]
        ev=events.get(step,[])
        if 'exit' in ev:
            manual=True
        ref=step+base
        if 'reenter' in ev:
            if manual:
                origin=-result['times'][step-2]
                manual=False
            else:
                if trace[ref][3]!='LevelExit':
                    difference('exit','LevelExit',trace[ref][3])
                while ref in trace and trace[ref][3]!='LevelLoader' and ref<=step+base+256:
                    ref+=1
                if ref not in trace or trace[ref][3]!='LevelLoader':
                    raise ValueError('Missing re-entry loader')
                base=ref-step
        stock=trace.get(ref)
        if stock is None or len(stock)<9:
            missing+=1
            continue
        tm=re.search(r'\((\d+)\)$',stock[3])
        if tm and int(tm[1])*core.T != origin+ticks:
            difference('time',int(tm[1]),(origin+ticks)/core.T)
        if len(row)<8:
            if 'Dead' not in stock[7]:
                difference('missing_player',stock[6],None)
            continue
        compared+=1
        vec=position(stock)
        for i,key in enumerate(('x','y','vx','vy')):
            value=row[1+i]
            # System.Text.Json emits the shortest round-trippable float32.
            if i>=2:
                value=struct.unpack('<f',struct.pack('<f',value))[0]
            error=abs(value-vec[i])
            maxima[i]=max(maxima[i],error)
            if 'NoControl' not in stock[7]:
                max_controlled[i]=max(max_controlled[i],error)
            if error>1e-7:
                if i<2 and ref in volatile and error<=2.000001 and abs(error-round(error))<1e-7:
                    jitter.add(step)
                else:
                    difference(key,vec[i],value)
        if stock[6].removeprefix('St')!=row[5]:
            difference('state',stock[6],row[5])
    return dict(compared=compared,no_reference=missing,max_errors=maxima,
                max_controlled_errors=max_controlled,uncontrolled_offsets=len(jitter),
                stock_uncontrolled_offsets=stock_variation,mismatches=mismatches)


def check(name, directory, repeat=None):
    c=core.CH[name]
    start=json.loads(Path(c['start']).read_bytes())
    tas=Path(c['tas'])
    src=directory/'input'/tas.name
    trace=src.stem+'.tsv'
    reference=read_trace(directory/trace)
    other=None
    if repeat and (repeat/trace).exists():
        if (repeat/'input'/tas.name).read_bytes()!=src.read_bytes():
            raise ValueError('Different stock input in repeat run')
        other=read_trace(repeat/trace)
    # Only the trace command was prepended. Compare the expanded source,
    # including Read dependencies, with the manifest of the Finder start.
    flat=tasfile.flatten(src)
    if not flat[0].startswith('#! ExportGameInfo') or hashlib.sha256(
            ('\n'.join(flat[1:])+'\n').encode()).hexdigest()!=start['source']:
        raise ValueError('Different TAS source in trace or start')
    if hashlib.sha256(tas.read_bytes()).hexdigest()!=start['source']:
        raise ValueError('Stale prepared TAS source')
    expected={}
    for line in tasfile.read_lines(src):
        if match:=tasfile.TIME.fullmatch(line.strip()):
            expected[match[1]]=int(match[3])
    keys=core.human(name)
    t=time.monotonic()
    with core.Sim(c['start']) as sim:
        r=sim.ask(core.req(keys,name,stop_on_death=True,death_cause=True,finish=True))
    elapsed=round(time.monotonic()-t,3)
    if not r.get('ok'):
        raise RuntimeError(r)
    clocks={k:r[k]/core.T for k in ('chapterTime','fileTime') if k in r}
    actual={k[:1].upper()+k[1:]:v for k,v in clocks.items()}
    match=bool(expected) and all(actual.get(k)==v for k,v in expected.items())
    stats=compare(start,r,reference,other)
    result=dict(segment=name,filename=tas.name,inputs=r['count'],room=r['room'],stop=r['stop'],
                detail=r['detail'],terminal=r.get('terminal'),causes=r['deathCauses'],
                expected=expected,actual=actual,matched=match,seconds=elapsed,**stats)
    result['ok']=r['count']==len(keys) and not stats['mismatches'] and stats['compared']>0 and not result['causes'] and match and bool(r.get('terminal'))
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('traces',type=Path,help='native/stock.py --trace output directory')
    p.add_argument('--repeat',type=Path,help='Second independent stock trace to measure automatic movement')
    p.add_argument('--only',help='Comma-separated segment names')
    p.add_argument('--out',type=Path,required=True)
    a=p.parse_args()
    results=[]
    for name in a.only.split(',') if a.only else core.CH:
        try:
            result=check(name,a.traces,a.repeat)
            print(name,result['inputs'],result['compared'],result['stop'],result['actual'],
                  'OK' if result['ok'] else 'FAIL', ' '.join(k+'='+str(v['count']) for k,v in result['mismatches'].items()),flush=True)
        except Exception as e:
            print(name,repr(e),flush=True)
            result=dict(segment=name,ok=False,error=str(e))
        results.append(result)
        a.out.write_text(json.dumps(results,indent=2)+'\n')
    raise SystemExit(not all(item['ok'] for item in results))


if __name__=='__main__':
    main()
