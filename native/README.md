# 用 Celeste 原版引擎回放和验收

Finder 用 C++ 探索按键，在独立的 Celeste 进程中重放候选。完整验收还要再启动只载入 CelesteTAS 的进程，直接读取改前和改后的 TAS。游戏、地图、模组和参考程序集均由使用者自行提供。

## 准备运行环境

在仓库根目录操作。需要 Linux x86-64、Python 3.10 或以上版本、NumPy、支持 C++17 的 g++、.NET 8 SDK，以及能访问本地 Docker 守护进程的权限。工作目录必须能由 Docker 直接挂载。使用 WSL 时请在 Linux 文件系统里运行，并检查 `/var/run/docker.sock`。

本次测试用 Celeste 1.4.0.0 FNA、Everest 6722、CelesteTAS 3.47.1 和 SpeedrunTool 3.29.7。请准备下列本地文件。

- 你自己游戏的 `Content/Maps` 目录。
- [CelesteTAS-EverestInterop](https://github.com/EverestAPI/CelesteTAS-EverestInterop) 的 `lib-stripped` 目录，内有 `Celeste.dll`、`FNA.dll` 和 `MMHOOK_Celeste.dll`。
- 两个模组的发布版 ZIP。安装脚本校验固定版本的 CelesteTAS 压缩包以及 SpeedrunTool 程序集。无音频环境没有 FMOD，安装程序仅在 SpeedrunTool 的本地副本中停用静音钩子的加载与卸载，并再次核对文件摘要。原始 ZIP 和游戏文件保持原样。
- 可使用的无窗口 Everest 容器。默认镜像的完整摘要见 `native/worker.sh` 与 `native/stock.py`，也可以把 `FINDER_IMAGE` 设为你自己的兼容镜像。容器运行时断网，单独存档，不挂载玩家存档目录。

用自己的路径替换下列示例。安装会停止当前仓库正在运行的回放进程并更新 `sim/`。等待已有搜索结束再执行。

```bash
python3 native/setup.py \
  --maps /path/to/Celeste/Content/Maps \
  --refs /path/to/CelesteTAS-EverestInterop/lib-stripped \
  --tas-mod /path/to/CelesteTAS.zip \
  --speedrun-tool /path/to/SpeedrunTool.zip

g++ -O3 -march=native -std=c++17 -pthread -o cpp/fp cpp/fp.cpp
export FINDER_TIMEOUT=900
sim/dist/celeste-sim starts ../CelesteTAS --only 1A
python3 prepare.py ../CelesteTAS --only 1A
python3 finder/find.py 1A --out out/native-1A --min 15 --threads 1
```

先用一章测试，去掉两处 `--only 1A` 可以准备所有入口。示例采用 [VampireFlower/CelesteTAS](https://github.com/VampireFlower/CelesteTAS) 的 `c1d0b28`。更换版本后先检查 `chapters.txt` 的入口行，尤其注意带 `Read` 的分段，再重新生成起点和地图。不同版本建议分开设置 `CELESTE_SIM_STARTS`、`FINDER_DATA` 和 `FINDER_WORK`，避免复用另一版参考轨迹。保留同一路径下的 `sim/boot/`，程序会复核其中起点脚本的 SHA-256。

## 回放及交叉核验

```bash
python3 native/stock.py ../CelesteTAS 1A.tas --out out/stock-1A --trace
python3 native/audit.py out/stock-1A --only 1A --out out/audit-1A.json
python3 native/bench.py 1A --out out/bench-1A.json
```

`stock.py` 的输出目录必须是新目录。它把原稿和依赖文件放到临时副本中，用 CelesteTAS 的同步检查模式运行。选用 `--trace` 会在输入副本开头加入 `ExportGameInfo`，便于逐帧对照。省略该选项可原样回放。只对可信输入使用独立同步检查，CelesteTAS 脚本可以执行模组命令。`audit.py` 对齐坐标、速度、房间和时钟。7A、7B 开头的自动动作可能在两次独立运行间相差整数像素，可用第二批独立导出的数据配合 `--repeat` 复核。第九章加载结尾场景后，同步检查器可能返回 `notFinished`。单独记录终点事件与计时，不能将该状态认作同步检查成功。

Finder 如有改动，用独立目录验收。

```bash
python3 native/review.py ../CelesteTAS out/native-1A --out out/review-1A
```

检查 `review.json` 的 `accepted`、改前改后的 `chapter` 和 `file`、以及独立回放结果。审核会重新展开候选按键，核对实际按键序列、存退附近的输入、过房顺序及终点，并要求两个计时均不变慢且至少一个变快。局部提前、预估收益和单独的房间出口都不能代替完整验收。章节计时与文件计时按游戏计时器每帧 17 毫秒换算。物理引擎每步约 1/60 秒，冻结与暂停对两个时钟及实体的影响不同。

## 进程与缓存

`FINDER_WORKERS` 指共享的原版回放进程数，默认 1。`--threads` 控制 Finder 的搜索并行度。多个进程通过文件锁共享回放槽位。需要隔离测试时可用 `FINDER_LANE` 固定一个编号为 0 到 15 的槽位。`FINDER_TIMEOUT` 控制等待时间，单位秒。测速度时先停掉其他任务，分别报告热启动回放和 C++ 搜索速度。

起点对应展开后的 TAS 前缀。检查点记录起点和按键前缀，常驻进程借助 SpeedrunTool 在内存中复用状态。更换模组、游戏或桥接代码后执行 `sim/dist/celeste-sim stop`，再重新构建并生成起点。任务结束后也可用此命令释放容器。不要分发 `sim/` 中的地图、程序集、模组和游戏资源。
