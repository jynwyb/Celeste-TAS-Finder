#!/usr/bin/env python3
"""Independent CelesteTAS sync check. Never load FinderBridge or SpeedrunTool."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from worker import SIM


def verify(repo, files, directory, trace=False):
    directory.mkdir(parents=True,exist_ok=False)
    staging=directory/'input'
    staging.mkdir()
    for src in repo.glob('*.tas'):
        shutil.copyfile(src,staging/src.name)
    manifest={}
    for filename in files:
        if not filename.endswith('.tas') or not filename.removesuffix('.tas').replace('-','').replace('_','').isalnum():
            raise ValueError(filename)
        p=staging/filename
        data=p.read_bytes()
        manifest[filename]=hashlib.sha256(data).hexdigest()
        if trace:
            p.write_bytes(f'ExportGameInfo, /verify/{p.stem}.tsv\n'.encode()+data.removeprefix(b'\xef\xbb\xbf'))
    (directory/'manifest.json').write_text(json.dumps(manifest,indent=2))
    (directory/'list.txt').write_text(''.join(f'/verify/input/{f}\n' for f in files))
    args=['docker','--host=unix:///var/run/docker.sock','run','--rm','--network','none',
          '--mount',f'type=bind,src={directory.resolve()},dst=/verify',
          '--mount',f'type=bind,src={SIM}/mods/CelesteTAS.zip,dst=/home/ubuntu/celeste/Mods/CelesteTAS.zip,readonly',
          '--mount',f'type=bind,src={SIM}/modsettings-Everest.celeste,dst=/tmp/finder/Saves/modsettings-Everest.celeste,readonly',
          '-e','EVEREST_SAVEPATH=/tmp/finder','-e','EVEREST_HEADLESS=1',
          os.getenv('FINDER_IMAGE','max480/everest@sha256:3555f76cd2a5549c1b80873269ba49032807a197cf4968068feac03ebf1417e3'),
          '--sync-check-file-list','/verify/list.txt','--sync-check-result','/verify/stock.json']
    with (directory/'game.log').open('wb') as log:
        subprocess.run(args,stdout=log,stderr=log,check=True)
    result=json.loads((directory/'stock.json').read_text())
    entries=result['entries']
    if not result['finished'] or [Path(e['file']).name for e in entries]!=files:
        raise RuntimeError('Stock sync check incomplete')
    for e in entries:
        print(Path(e['file']).name,e['status'])
    return all(e['status']=='success' for e in entries)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('repo',type=Path)
    p.add_argument('files',nargs='*',help='Entry TAS names inside the repo (default: 25 chapters)')
    p.add_argument('--out',type=Path,required=True,help='Fresh directory for results and disposable copies')
    p.add_argument('--trace',action='store_true',help='Also record a TSV of each playback')
    a=p.parse_args()
    files=a.files or [f'{n}{s}.tas' for n in range(1,9) for s in 'ABC']+['9.tas']
    raise SystemExit(not verify(a.repo,files,a.out,a.trace))
