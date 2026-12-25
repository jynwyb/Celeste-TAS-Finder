#!/usr/bin/env python3
"""celeste-sim compatible adapter for Finder, backed by a headless Celeste worker."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

NATIVE = Path(__file__).resolve().parent
sys.path[:0] = [str(NATIVE), str(NATIVE.parent/'finder')]
import worker
from worker import SIM

FORMAT = 'finder-everest-start/1'


def boot(lines, has_quit=False):
    # Only accept a small declarative input language. Do not execute arbitrary
    # commands from a TAS (filesystem access, Lua, Invoke, etc.).
    out = []
    for raw in lines:
        s = raw.strip().removeprefix('#! ').split('#',1)[0].strip()
        if not s or re.fullmatch(r'Add \d+', s, re.I):
            continue  # libTAS export metadata
        if not re.fullmatch(r'console (?:load|hard|rmx2|hearts) \d+|Unsafe|SaveAndQuitReenter|'
                            r'AnalogMode[, ]+\w+|(?:End)?StunPause|SkipInput(?:,\d+)*|'
                            r'\d+(?:,\s*(?:[LRUDJKXCZVGHSQNOF]|[-+.0-9]+))*',s,re.I):
            raise ValueError(f'Unsupported boot instruction {s!r}')
        out.append(s)
    tail = 'SaveAndQuitReenter\n1\n' if has_quit else ''
    data=('\n'.join(out)+'\n9998\n'+tail).encode()
    key=hashlib.sha256(data).hexdigest()
    target=SIM/'boot'/f'{key}.tas'
    target.parent.mkdir(exist_ok=True)
    if not target.exists():
        target.write_bytes(data)
    return key


def starts(args):
    import tasfile
    import core
    folder=Path(core.STARTS)
    folder.mkdir(exist_ok=True,parents=True)
    for ch in args.only.split(',') if args.only else core.CH:
        c=core.CH[ch]
        flat=tasfile.flatten(Path(args.repo)/Path(c['tas']).name)
        line=int(c['line'])
        prefix=boot(flat[:line-1], any(s.strip().lower()=='saveandquitreenter' for s in flat[line-1:]))
        result=worker.call(dict(id=prefix,info=True))
        if not result.get('ok'):
            raise RuntimeError(f"{ch}: {result}")
        info=result['info']
        side={'Normal':'A','BSide':'B','CSide':'C'}.get(info['side'])
        if info['sid']!=c['sid'] or side!=c['side']:
            raise RuntimeError(f"{ch}: unexpected start {info['sid']} {side}")
        spec=dict(format=FORMAT, id=prefix, level=info, chapter=ch, line=line,
                  source=hashlib.sha256(('\n'.join(flat)+'\n').encode()).hexdigest())
        Path(c['start']).write_text(json.dumps(spec,indent=2)+'\n')
        print(ch,prefix[:9],info['room'],info['frame'],flush=True)


def parse_state(path):
    obj=json.loads(Path(path).read_bytes())
    parts=[]
    while obj.get('format')=='celeste-sim-checkpoint/1':
        parts.append(obj['inputs'])
        obj=obj['base']
    if obj.get('format')!=FORMAT or not re.fullmatch('[a-f0-9]{64}',obj['id']):
        raise ValueError('Expected a Finder Everest start or checkpoint')
    key=obj['id']
    if hashlib.sha256((SIM/'boot'/f'{key}.tas').read_bytes()).hexdigest()!=key:
        raise ValueError('Start script hash mismatch')
    return obj,[s for part in reversed(parts) for s in part]


def serve():
    state=None
    for line in sys.stdin.buffer:
        try:
            q=json.loads(line)
            if 'state' in q:
                state=None
                state,prefix=parse_state(q['state'])
                result=dict(ok=True,info=state['level'])
            else:
                if not state:
                    raise ValueError('Load a start first')
                batch=q.get('batch',[q])
                if not isinstance(batch,list) or not all(isinstance(x.get('inputs'),list) for x in batch):
                    raise ValueError('Expected a list of input strings')
                result=worker.call(dict(id=state['id'],prefix=prefix,batch=batch))
                if 'batch' not in q and result['ok']:
                    result=result['results'][0]
        except Exception as e:
            result=dict(ok=False,error=str(e))
        print(json.dumps(result,separators=(',',':'),allow_nan=False),flush=True)


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    sub=cli.add_subparsers(dest='mode',required=True)
    m=sub.add_parser('map')
    m.add_argument('sid')
    m.add_argument('--side',choices='ABC',default='A')
    p=sub.add_parser('starts')
    p.add_argument('repo')
    p.add_argument('--only')
    sub.add_parser('serve')
    sub.add_parser('stop')
    args=cli.parse_args()
    if args.mode=='map':
        from maps import export
        print(json.dumps(export(os.environ.get('CELESTE_SIM_MAPS',str(SIM/'maps')),args.sid,args.side)))
    elif args.mode=='starts':
        starts(args)
    elif args.mode=='stop':
        for p in worker.RUN.glob('[0-9]*'):
            if p.name.isdecimal():
                worker.shutdown(int(p.name))
    else:
        serve()


if __name__=='__main__':
    main()
