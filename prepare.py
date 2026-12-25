"""准备数据：把官方稿子换算成模拟器的按键，把地图导成 JSON，再从头放一遍看对不对。

用法：python3 prepare.py 官方仓库目录 [--only 8B,7A]

官方仓库是人类 TAS 仓库，自己克隆：git clone https://github.com/VampireFlower/CelesteTAS
结果放在 data/：章.json 是按键，章.map 是地图，tas/ 是摊开以后的稿子。官方稿子更新以后重新跑一遍就行。
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'finder'))
import decals
import tasfile
from core import CH, TOL, Sim, req, expand
from paths import CHAPTERS, DATA, MAPS, NATIVE, SIM


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('repo', help='官方仓库的目录')
    p.add_argument('--only', help='只准备这几段，例如 8B,7A')
    z = p.parse_args()
    if not os.path.exists(SIM):
        sys.exit(f'找不到模拟器 {SIM}。先设好环境变量 CELESTE_SIM，见 README')
    names = z.only.split(',') if z.only else list(CH)
    os.makedirs(f'{DATA}/tas', exist_ok=True)
    bad = 0
    for ch in names:
        c = CH[ch]
        name = os.path.basename(c['tas'])
        try:
            flat = tasfile.flatten(os.path.join(z.repo, name))
            if NATIVE:
                with open(c['start'], encoding='utf-8') as f:
                    start = json.load(f)
                sha = hashlib.sha256(('\n'.join(flat) + '\n').encode()).hexdigest()
                if (start.get('source') != sha or start.get('line') != int(c['line'])
                        or start.get('chapter') != ch):
                    raise ValueError(f'起点和稿子不匹配，请重新运行 {SIM} starts {z.repo} --only {ch}')
            with open(c['tas'], 'w', encoding='utf-8') as f:
                f.write('\n'.join(flat) + '\n')
            keys = tasfile.convert(c['tas'], int(c['line']), 'Precise' if ch == '6A' else 'Ignore')
        except (OSError, ValueError) as e:
            print(f'{ch:4} 换算不了：{e}')
            bad += 1
            continue
        with open(f'{DATA}/{ch}.json', 'w') as f:
            json.dump(dict(input_format='celeste_ai', inputs=keys), f)
        env = dict(os.environ, CELESTE_SIM_MAPS=MAPS, DOTNET_EnableDiagnostics='0')
        r = subprocess.run([SIM, 'map', c['sid'], '--side', c['side']], capture_output=True, text=True, env=env)
        if r.returncode:
            print(f'{ch:4} 导不出地图：{(r.stderr or r.stdout)[-200:]}')
            bad += 1
            continue
        with open(f'{DATA}/{ch}.map', 'w') as f:
            json.dump(
                decals.add(json.loads(r.stdout), decals.bin_path(MAPS, c['sid'], c['side'])), f, ensure_ascii=False
            )
        query = req(expand(keys), ch, rows='last')
        if NATIVE:
            query.update(finish=True, stop_on_death=True)
        try:
            with Sim(c['start']) as s:
                y = s.ask(query)
        except (RuntimeError, OSError) as e:
            print(f'{ch:4} 回放失败，{e}', flush=True)
            bad += 1
            continue
        if y.get('ok') is False:
            print(f"{ch:4} 回放失败，{y.get('error')}", flush=True)
            bad += 1
            continue
        dead = sum(e[1] == 'death' for e in y.get('events') or [])
        ok = not dead and y.get('stop') in ('cutscene', 'unsupported', 'save_quit')
        if NATIVE:
            expected = {m[1].lower(): int(m[3]) for line in tasfile.read_lines(os.path.join(z.repo, name))
                        if (m := tasfile.TIME.fullmatch(line.strip()))}
            actual = {k.lower(): y.get(k, -1) / 170000 for k in ('chapterTime', 'fileTime')}
            ok = (not dead and y.get('terminal') and y.get('count') == len(expand(keys))
                  and all(actual[k] == value for k, value in expected.items()))
            print(f"{ch:4} {'好了' if ok else '不对'}，章节 {actual['chaptertime']:g} 帧，"
                  f"文件 {actual['filetime']:g} 帧，停在 {y.get('room')}，死 {dead} 次"
                  + ('' if ok else f"，预期 {expected}，停止原因 {y.get('stop')}"), flush=True)
            bad += int(not ok)
            continue
        bad += not ok
        print(
            f"{ch:4} {'好了' if ok else '不对'}：{round((y.get('time') or 0) / 170000)} 帧，停在 {y.get('room')} 的 {y.get('detail')}，死 {dead} 次",
            flush=True,
        )
    sys.exit(bool(bad))


if __name__ == '__main__':
    main()
