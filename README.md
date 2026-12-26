# Celeste TAS Finder · AceBeam (AB)

给一份能通关的 TAS，指定允许改动的区间，找出更快的按键。AB 可以用同一棵搜索树连续过房，按整段计时挑选接点。它也会降低反复死在同一处的窗口优先级，逐段修补后文。只接受章首回放无死亡、房间顺序和终点不变、区间外按键不变、章节和文件计时都缩短的结果。

## 快速开始

在仓库根目录用 Bash 运行。需要 Linux x86-64 或 WSL2、C++17、Python 3.10+ 和 NumPy。搜索前按[原生回放说明](native/README.md)准备自己的游戏、模组和 .NET 8 SDK。仓库不含游戏资源。

```bash
g++ -O3 -std=c++17 -ffp-contract=off -pthread cpp/fp.cpp -o cpp/fp
python3 -m unittest discover -s bench
```

用练习题 G03 试跑两批。第一条命令生成题目起点和缺少的地图。旧稿应为 7,318 帧。

```bash
export FINDER_TIMEOUT=900
python3 bench/native_starts.py --out sim/bench-starts G03
export CELESTE_SIM_STARTS="$PWD/sim/bench-starts/G03"
python3 bench/check.py --baseline-only G03
python3 finder/refine.py 8B --benchmark bench/practice/G03_8B_c-01/problem.json \
  --steps 100000 --max-steps 200000 --threads 2 --batch 2 --rounds 2 --out out/g03
python3 bench/check.py G03 out/g03/改稿.json --rooms
```

`结果.json` 记录实际节省的帧数。没有提速时，`改稿.json` 保留旧稿。再次运行相同搜索命令会从 `refine.sqlite3` 续跑。换起点、种子或配额时请用新目录。

## 优化自己的稿子

按[安装说明](native/README.md)准备对应章节的输入、起点和地图。下例只允许改展开后的第 300 到 599 号输入，从 0 编号。

```bash
unset CELESTE_SIM_STARTS
python3 finder/refine.py 1A --plan data/1A.json --frames 300-600 --min 20 --out out/my-1a
```

- 默认 `--cross-rooms 2` 最多跨过两道房间边界，沿原稿房间顺序共用一次搜索预算。设为 `0` 只搜本房。
- [搜索参数与续跑](docs/refine.md) · [练习题与验收](bench/README.md) · [等预算对照结果](docs/ab-benchmark.md)
- 只支持能无死亡、无存退放到章末的原稿。请勿将 AI 参与生成的改稿提交至人类 TAS 仓库。

代码沿用[上游 Finder](https://github.com/fluency753/Celeste-TAS-Finder) 的 [MIT 许可](LICENSE)。摇杆换算参考 [CelesteTAS](https://github.com/EverestAPI/CelesteTAS-EverestInterop)。题库中的 TAS 由[原作者](https://github.com/VampireFlower/CelesteTAS)创作，不在代码许可范围内。
