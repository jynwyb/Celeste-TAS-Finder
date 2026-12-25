# 在同一个窗口比较搜索策略

先按 [README](../README.md) 编译 `cpp/fp` 并准备可用的模拟器、地图、起点和能放到章末的底稿。也可以使用[原版引擎后端](../native/README.md)。新版二进制和 Python 脚本需要一起更新。

## 用法

下面三个入口分别用于整章、指定输入段、跨房。一次只运行需要的一条。

```bash
python3 finder/find.py 1A --out out/1A-hybrid --min 15 --threads 2 --planner hybrid --steps 2000000
python3 finder/scan.py 1A --rooms 1 --hor 120 --planner astar --steps 2000000 --tag trial
python3 finder/chain.py 1A 1-2 --planner hybrid --steps 4000000 --tag pair
```

`--steps` 限制每个窗口内用于展开动作的轻量物理调用次数。冲刺冻结期间和暂停中的推进都计入。预算在动作中途耗尽时丢弃没完成的动作。校准、回接后试放原稿和完整模拟器验收另计。时间限制仍生效，不能把超时中断当成跑满了预算。各个搜索进程独立使用候选池，先用少量线程测量内存。

| 模式 | 作用 |
| --- | --- |
| `legacy` 或省略 | 沿用上游搜索及其束宽、时间限制 |
| `beam` | 按动作层数推进，奖励能接回底稿的状态，保留不同速度、接触方式和冲刺资源 |
| `astar` | 以经过时间、预估剩余时间和重复访问代价在有界优先队列中选择候选 |
| `hybrid` | 把束剪掉的候选交给优先队列。优先队列追到同一层时，其后继可以重新参加束内筛选 |

加权 A* 使用静态地形反向距离、剩余上升高度、速度和参考轨迹估计剩余时间。危险物只在估价时加代价，实际生死由物理模型判定。动态机关、时钟和速度保留会影响结果。分桶、有限队列、近似去重和加权评分都可能漏解，无法保证最优或通用成功率。新模式仍依赖上游的窗口校准、动作生成和候选回放。

## 复测同一个输入段

`--at` 使用展开后的输入下标，从 0 开始，计入冻结输入。选择自己底稿中实际存在的房间编号和下标。只导出一个房间时，目标目录里有任务、下标映射和机关轨迹。地图、起点和底稿仍通过原路径读取。

```bash
DUMPJ=out/example python3 finder/scan.py 3A --rooms 16 --at 2533 --hor 240 --width 5000 --M 10
python3 finder/routebench.py out/example/j.json out/compare --window 0 --steps 2000000 \
  --options '{"frontierMiB":80,"tc":0,"n_out":1200,"m_out":1200}'
python3 finder/routebench.py out/example/j.json out/one-way --window 0 --steps 2000000 \
  --planners hybrid --options '{"frontierMiB":80,"tc":0,"n_out":1200,"m_out":1200,"feedBack":0}'
```

这些下标取自一份 11367 帧的 3A 旧稿。底稿发生变化时请重新选点。每次对照使用新的输出目录。默认比较三种有步数预算的模式。在 `--planners` 里加 `legacy` 可额外观察上游结果，它不遵守步数预算。各模式的目录都保存实际任务、日志、候选及 `metrics.json`。基准工具只测轻量搜索，不能据此声称整章省帧。

- `steps = beam_steps + open_steps`。回接后试放的调用数为 `tail_steps`。对照时可设 `tc=0` 关掉这层预筛，正常搜索保留预筛。
- `beam_to_open` 和 `open_to_beam` 分别统计送入队列和被束重新选中的候选。每次移交都计数。
- `lineage.first_join` 标记首条导出回接的来源。−1 表示无回接，0 表示只经过束，1 表示经过队列，2 表示从队列回到束。出房候选单独统计。
- `--frontier-mib` 默认 192，范围 8 至 8192。它用于估算候选池大小，进程还需回溯记录、地形表、输出及其他内存。
- `--open-share` 默认 0.27，控制混合搜索分给队列的目标份额。队列为空、束提前结束或单批动作未完时实际份额会有变化。`--no-feedback` 关闭回流。
- `--terrain` 默认 0.68，取 0 至 1。取 0 时仅使用参考轨迹估价，适合检查地形项的贡献。

先看日志有没有校准失败，再看真实输入能否从章首放到相同终点。正式验收请用原版独立重放导出的 TAS，核对两个计时、死亡、过房顺序以及存退按键。多个回接候选可能最终汇入同一条路线。
