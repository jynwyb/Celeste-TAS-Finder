# 用 Celeste 原版引擎回放和验收

在独立的 Celeste 进程中重放输入。完整验收还要再启动只载入 CelesteTAS 的进程，直接读取改前和改后的 TAS。游戏、地图、模组和参考程序集均由使用者自行提供。

## 准备运行环境

在仓库根目录操作。需要 Linux x86-64、Python 3.10 或以上版本、NumPy、.NET 8 SDK，以及 util-linux 的 `unshare` 和允许非特权用户命名空间的内核（`unshare -r -m true` 应能成功；WSL2 默认可以）。回放进程在解包好的无窗口 Everest 根文件系统里用用户命名空间 + `chroot` 运行，不需要 Docker，也不连接 Docker 守护进程。工作目录必须在 Linux 文件系统里。

本次测试用 Celeste 1.4.0.0 FNA、Everest 6722、CelesteTAS 3.47.1 和 SpeedrunTool 3.29.7。请准备下列本地文件。

- 你自己游戏的 `Content/Maps` 目录。
- [CelesteTAS-EverestInterop](https://github.com/EverestAPI/CelesteTAS-EverestInterop) 的 `lib-stripped` 目录，内有 `Celeste.dll`、`FNA.dll` 和 `MMHOOK_Celeste.dll`。
- 两个模组的发布版 ZIP。安装脚本校验固定版本的 CelesteTAS 压缩包以及 SpeedrunTool 程序集。无音频环境没有 FMOD，安装程序仅在 SpeedrunTool 的本地副本中停用静音钩子的加载与卸载，并再次核对文件摘要。原始 ZIP 和游戏文件保持原样。
- 已解包的无窗口 Everest 运行目录。测试使用 amd64 镜像 `max480/everest@sha256:3555f76cd2a5549c1b80873269ba49032807a197cf4968068feac03ebf1417e3`。可在有 Docker 的机器上用 `docker create` 和 `docker export` 导出文件系统。请使用单独的可写目录，确认其中有可执行的 `home/ubuntu/celeste/Celeste`。运行搜索时无需 Docker。

用自己的路径替换下列示例。安装会停止当前仓库正在运行的回放进程并更新 `sim/`。等待已有搜索结束再执行。

```bash
python3 native/setup.py \
  --maps /path/to/Celeste/Content/Maps \
  --refs /path/to/CelesteTAS-EverestInterop/lib-stripped \
  --tas-mod /path/to/CelesteTAS.zip \
  --speedrun-tool /path/to/SpeedrunTool.zip \
  --rootfs /path/to/everest-rootfs
```

只跑练习题可直接返回[快速开始](../README.md#快速开始)。用自己的稿子时，还要准备对应的章首和地图。

```bash
export FINDER_TIMEOUT=900
sim/dist/celeste-sim starts ../CelesteTAS --only 1A
python3 prepare.py ../CelesteTAS --only 1A
python3 native/bench.py 1A --out /tmp/finder-bench-1A.json
```

`--rootfs` 会建立 `sim/rootfs` 指向那个目录的符号链接，`worker.sh` 和 `stock.py` 都通过它找运行时；不传时也可以用 `FINDER_ROOTFS` 环境变量指定。先用一章测试，去掉两处 `--only 1A` 可以准备所有入口。示例采用 [VampireFlower/CelesteTAS](https://github.com/VampireFlower/CelesteTAS) 的 `c1d0b28`。更换版本后先检查 `chapters.txt` 的入口行，尤其注意带 `Read` 的分段，再重新生成起点和地图。不同版本建议分开设置 `CELESTE_SIM_STARTS`、`FINDER_DATA` 和 `FINDER_WORK`，避免复用另一版参考轨迹。保留同一路径下的 `sim/boot/`，程序会复核其中起点脚本的 SHA-256。

## 回放及交叉核验

```bash
python3 native/stock.py ../CelesteTAS 1A.tas --out out/stock-1A --trace
python3 native/audit.py out/stock-1A --only 1A --out out/audit-1A.json
python3 native/bench.py 1A --out out/bench-1A.json
```

`stock.py` 的输出目录必须是新目录。它把原稿和依赖文件放到临时副本中，用 CelesteTAS 的同步检查模式运行。选用 `--trace` 会在输入副本开头加入 `ExportGameInfo`，便于逐帧对照。省略该选项可原样回放。只对可信输入使用独立同步检查，CelesteTAS 脚本可以执行模组命令。`audit.py` 对齐坐标、速度、房间和时钟。7A、7B 开头的自动动作可能在两次独立运行间相差整数像素，可用第二批独立导出的数据配合 `--repeat` 复核。第九章加载结尾场景后，同步检查器可能返回 `notFinished`。单独记录终点事件与计时，不能将该状态认作同步检查成功。

## 运行目录

`native/sandbox.sh` 在私有挂载、进程和网络命名空间中运行游戏。只挂载必要的模组和输入，存档使用临时目录。游戏日志写入解包目录。地图、程序集、模组和解包后的游戏文件均留在本地。

## 进程与缓存

`FINDER_WORKERS` 指共享的原版回放进程数，默认 1。多个进程通过文件锁共享回放槽位。需要隔离测试时可用 `FINDER_LANE` 固定一个编号为 0 到 15 的槽位。`FINDER_TIMEOUT` 控制等待时间，单位秒。测速度时先停掉其他任务，分别报告热启动回放和 C++ 搜索速度。

起点对应展开后的 TAS 前缀。检查点记录起点和按键前缀，常驻进程借助 SpeedrunTool 在内存中复用状态。更换模组、游戏或桥接代码后执行 `sim/dist/celeste-sim stop`，再重新构建并生成起点。任务结束后也可用此命令释放游戏进程。不要分发 `sim/` 中的地图、程序集、模组和游戏资源。
