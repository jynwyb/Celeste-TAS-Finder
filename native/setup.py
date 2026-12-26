#!/usr/bin/env python3
"""Install a private Finder runtime from local maps, mod zips and reference assemblies."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

from worker import HERE, RUN, SIM, shutdown

ROOT = HERE.parent
sys.path.insert(0, str(ROOT / 'finder'))
from decals import bin_path

TAS_ZIP = '6c9833e5abc452291652d35fbe5469ad2d38a1bc5e8566ecb0c7ac14a417cb95'
SRT_ORIGINAL = '7837f2b3fbc4e247f5ac69be384257d7ee8af55553cd3d8391cfa0be503be882'
SRT_HEADLESS = 'a3a73e3aeb9ea07cdfd6a0c8dd39692247ff1a54e92bfbd46d7f4f77ec979606'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def speedrun_tool(source, target):
    # MuteAudioUtils hooks FMOD, which is absent in headless Everest. In a
    # private, hash-pinned copy of v3.29.7, turn only its Load and Unload
    # methods into CIL "ret" (tiny header, one byte body). No game files or
    # CelesteTAS code are changed. Also accept that same prebuilt variant.
    with zipfile.ZipFile(source) as archive:
        dll = bytearray(archive.read('SpeedrunTool.dll'))
        if sha(dll) == SRT_ORIGINAL:
            for offset in (71112, 71146):
                dll[offset:offset+2] = bytes((0x06, 0x2a))
        if sha(dll) != SRT_HEADLESS:
            raise ValueError('Wrong SpeedrunTool build. See native/README.md for the supported version.')
        with zipfile.ZipFile(target, 'w') as out:
            for item in archive.infolist():
                data = dll if item.filename == 'SpeedrunTool.dll' else archive.read(item)
                out.writestr(item, data)


def stage(args, directory):
    maps = directory / 'maps'
    mods = directory / 'mods'
    refs = directory / 'ref'
    for d in (maps, mods, refs):
        d.mkdir()
    for row in (ROOT / 'chapters.txt').read_text().splitlines():
        fields = row.partition('#')[0].split()
        if not fields:
            continue
        src = Path(bin_path(args.maps, fields[4], fields[5]))
        if not (maps / src.name).exists():
            shutil.copyfile(src, maps / src.name)
    for file in ('Celeste.dll', 'FNA.dll', 'MMHOOK_Celeste.dll'):
        shutil.copyfile(args.refs / file, refs / file)
    if sha(args.tas_mod.read_bytes()) != TAS_ZIP:
        raise ValueError('Wrong CelesteTAS build. See native/README.md for the supported version.')
    shutil.copyfile(args.tas_mod, mods / 'CelesteTAS.zip')
    with zipfile.ZipFile(args.tas_mod) as z:
        for name in ('CelesteTAS-EverestInterop.dll','StudioCommunication.dll'):
            (refs / name).write_bytes(z.read('bin/' + name))
    speedrun_tool(args.speedrun_tool, mods / 'SpeedrunTool.zip')
    (directory / 'modsettings-Everest.celeste').write_text('ShowModOptionsInGame: false\n')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--maps', required=True, type=Path, help='Your vanilla Content/Maps directory')
    p.add_argument('--refs', required=True, type=Path, help='CelesteTAS-EverestInterop/lib-stripped')
    p.add_argument('--tas-mod', required=True, type=Path, help='CelesteTAS 3.47.1 zip')
    p.add_argument('--speedrun-tool', required=True, type=Path, help='SpeedrunTool 3.29.7 zip')
    p.add_argument('--rootfs', type=Path, help='Unpacked headless Everest root filesystem used by native/sandbox.sh')
    a = p.parse_args()
    if not (SIM / 'sdk/dotnet').exists() and not shutil.which('dotnet'):
        p.error('.NET 8 SDK is required')
    SIM.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=SIM) as tmp:
        stage(a, Path(tmp))
        for path in RUN.glob('[0-9]*'):
            if path.name.isdecimal():
                shutdown(int(path.name))
        for src in Path(tmp).rglob('*'):
            if src.is_file():
                dst = SIM / src.relative_to(tmp)
                dst.parent.mkdir(exist_ok=True)
                os.replace(src, dst)
    if a.rootfs:
        rootfs = a.rootfs.resolve()
        if not (rootfs / 'home/ubuntu/celeste/Celeste').is_file():
            p.error(f'{rootfs} is not an unpacked headless Everest root filesystem')
        link = SIM / 'rootfs'
        if link.is_symlink():
            link.unlink()
        elif link.exists():
            p.error(f'{link} exists and is not a symbolic link; remove it or pass it as --rootfs')
        link.symlink_to(rootfs)
    elif not (SIM / 'rootfs').exists() and not os.environ.get('FINDER_ROOTFS'):
        print('Warning: no runtime root filesystem; pass --rootfs or set FINDER_ROOTFS.', file=sys.stderr)
    subprocess.run([HERE / 'build.sh'], check=True)
    print('Installed. Next run sim/dist/celeste-sim starts <TAS directory>.')


if __name__ == '__main__':
    main()
