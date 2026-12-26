# Celeste TAS Finder · AceBeam (AB)

固定窗口 AB 基线。沿原稿搜索，修补第一处接缝，最后用原生引擎从章首回放两项计时。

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

`结果.json` 记录实际节省的帧数。没有提速时，`改稿.json` 保留旧稿。再次运行相同搜索命令会从 `refine.sqlite3` 续跑。换算法、起点或预算配置时请用新目录。

## 优化自己的稿子

按[安装说明](native/README.md)准备对应章节的输入、起点和地图。下例只允许改展开后的第 300 到 599 号输入，从 0 编号。

```bash
unset CELESTE_SIM_STARTS
python3 finder/refine.py 1A --plan data/1A.json --frames 300-600 --min 20 --out out/my-1a
```

[搜索入口](finder/refine.py) · [练习题与验收](bench/README.md)
