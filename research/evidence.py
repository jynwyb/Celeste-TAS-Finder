#!/usr/bin/env python3
"""Export the exact scripts accepted by both the engine and stock CelesteTAS.

The sync-check manifest must bind each TAS to its uninstrumented bytes. Validate
the raw replays, timer values, transition sequence and every existing S&Q.
"""
import argparse
import difflib
import hashlib
import json
import re
import shutil
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

TICK = 170000
CLOCK = re.compile(r'^(ChapterTime|FileTime):\s*(\d+:\d+\.\d+)\((\d+)\)',re.M)


def read_json(path):
    return json.loads(Path(path).read_bytes())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def clock(ticks):
    frames, remainder = divmod(ticks,TICK)
    if remainder:
        raise ValueError('Fractional timer step')
    m, residue = divmod(frames*17,60000)
    return {'frames':frames, 'time':f'{m}:{residue//1000:02}.{residue%1000:03}'}


def sync_check(path, folder, name):
    result = read_json(folder/'stock.json')
    checks = [q for q in result['entries'] if Path(q['file']).name == name+'.tas']
    if not result['finished'] or len(checks)!=1 or checks[0]['status']!='success':
        raise ValueError(f'No completed sync check for {name}')
    if read_json(folder/'manifest.json')[name+'.tas'] != digest(path):
        raise ValueError('Raw TAS does not match the independent replay manifest')
    return checks[0]


def validate(path, folder, name, run):
    check = sync_check(path, folder, name)
    if not run.get('ok') or not run.get('terminal') or run.get('deathCauses')!=[]:
        raise ValueError('Incomplete engine replay or death detected')
    clocks = {k:clock(run[k]) for k in ('chapterTime','fileTime')}
    header = CLOCK.findall(path.read_text(encoding='utf-8-sig'))
    if len(header)!=1:
        raise ValueError(f'Expected a single declared time in {path}')
    key,t,n = header[0]
    value = clocks[key[0].lower()+key[1:]]
    if (t,int(n))!=(value['time'],value['frames']):
        raise ValueError('TAS timer is different from measured timer')
    trace = (folder/(name+'.tsv')).read_text(encoding='utf-8-sig').splitlines()
    last = next(line for line in reversed(trace) if re.match(r'^\d+:\d+\.\d+\(\d+\)$',line.split('\t')[3]))
    if key=='ChapterTime' and last.split('\t')[3]!=f'{t}({n})':
        raise ValueError('Independent replay trace reports another chapter time')
    return dict(filename=path.name,sha256=digest(path),inputs=run['count'],**clocks,
                stop=run['stop'],detail=run['detail'],terminal=run['terminal'],room=run['room'],
                deaths=run['deathCauses'],events=run['events'],sync=check,lastTimedRow=last)


def menu(text):
    return [text[max(0,i-3):i+5] for i,s in enumerate(text) if s.strip().lower()=='saveandquitreenter']


def compare(before,after):
    if [e[1:] for e in before['events']]!=[e[1:] for e in after['events']]:
        raise ValueError('Inconsistent rooms or transitions')
    if any(before[key]!=after[key] for key in ('stop','detail','room')):
        raise ValueError('Endings are different')
    delta = {k:before[k]['frames']-after[k]['frames'] for k in ('chapterTime','fileTime')}
    if min(delta.values())<0 or max(delta.values())<1:
        raise ValueError('No strict improvement without a regression')
    return delta


def package(spec):
    dest = Path(spec['out'])
    dest.mkdir(parents=True,exist_ok=True)
    raw = []
    records = {}
    traces = {}
    for key in ('before','after'):
        item = spec[key]
        path, folder = Path(item['file']),Path(item['stock'])
        result = read_json(item['native'])
        if 'id' in item:
            result = result[str(item['id'])]
        records[key] = validate(path,folder,item['stem'],result)
        if 'untouched' in item:
            clean = Path(item['untouched'])
            staged = clean/'input'/(item['stem']+'.tas')
            if staged.read_bytes()!=path.read_bytes():
                raise ValueError('Unmodified sync check must use the original bytes')
            records[key]['unmodifiedSync'] = sync_check(path,clean,item['stem'])
        records[key]['filename']=item['name']
        raw.append(path.read_text(encoding='utf-8-sig').splitlines(True))
        shutil.copyfile(path,dest/item['name'])
        traces[key] = folder/(item['stem']+'.tsv')
    if menu(raw[0])!=menu(raw[1]):
        raise ValueError('SaveAndQuitReenter or surrounding commands changed')
    result = {'chapter':spec['chapter'],'savings':compare(records['before'],records['after']),
              'menus':len(menu(raw[0])),'sameEvents':True,
              'sameEnding':True,'sameMenuInputs':True,'files':records}
    print(result['chapter'],result['savings'],result['menus'])
    if 'official' in spec:
        item=spec['official']
        shutil.copyfile(item['file'],dest/item['name'])
        result['community'] = dict(sha256=digest(dest/item['name']),source=item['url'])
    (dest/'replays.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    patch = difflib.unified_diff(*raw,fromfile=spec['before']['name'],tofile=spec['after']['name'])
    (dest/'changes.diff').write_text(''.join(patch),encoding='utf-8')
    shutil.copyfile(spec['notes'],dest/'README.md')
    artifacts = [v['name'] for k,v in spec.items() if k in ('before','after','official')]
    artifacts += ['README.md','replays.json','changes.diff']
    if 'receipt' in spec:
        receipt = read_json(spec['receipt'])
        receipt = receipt.get('item',receipt)
        if (receipt['chapter']!=spec['chapter'] or
                receipt['frames']!=result['savings']['chapterTime'] or
                receipt['text'].strip()!=''.join(raw[1]).strip()):
            raise ValueError('Submission receipt does not match the packaged improvement')
        # Keep only the published attribution and submission metadata.
        allowed = ('id','chapter','rooms','by','how','sent','frames','stage','rev')
        public = {k:receipt[k] for k in allowed}
        (dest/'receipt.json').write_text(json.dumps(public,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        artifacts.append('receipt.json')
    archive=dest.with_suffix('.zip')
    with ZipFile(archive,'w',ZIP_DEFLATED,compresslevel=6) as bundle:
        for f in artifacts:
            bundle.write(dest/f,f)
        for key,p in traces.items():
            bundle.write(p,'traces/'+key+'.tsv')
    with ZipFile(archive) as bundle:
        if bundle.testzip() is not None:
            raise ValueError('Corrupt ZIP')
        for key,item in records.items():
            h = hashlib.sha256(bundle.read(item['filename'])).hexdigest()
            if h!=item['sha256']:
                raise ValueError('Packaged TAS bytes differ')
    return archive


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('spec',type=Path)
    print(package(read_json(p.parse_args().spec)))
