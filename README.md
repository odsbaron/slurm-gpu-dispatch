# Slurm GPU Dispatch

[![Dispatch tests](https://github.com/odsbaron/slurm-gpu-dispatch/actions/workflows/ci.yml/badge.svg)](https://github.com/odsbaron/slurm-gpu-dispatch/actions/workflows/ci.yml)

在共享 Slurm 集群上运行单机 GPU 任务。已有交互作业时，直接把任务排到原作业里。需要新卡时，选择一种批作业模板提交给 Slurm。

**[用户指南 · 从选择队列到查看日志](docs/QUICKSTART.md)**　|　**[AI Agent 指南 · 命令、授权和状态判断](AGENTS.md)**

| 你现在的情况 | 从这里开始 | 执行 `submit` 的结果 |
|---|---|---|
| 已经有四卡交互作业 | [复用运行中的卡](docs/QUICKSTART.md#1-选择队列) | 放入原作业的队列，不申请新卡 |
| 六卡交互作业还在排队 | [配置等待程序](docs/REUSE.md#启动执行器) | 提前入队，获卡且执行器就绪后自动运行 |
| 需要新申请资源 | [选择普通模板](#四种普通批作业模板) | 向 Slurm 提交一个新请求 |

首次使用请先[部署工具](docs/DEPLOY.md)。`gpu4`、`gpu6` 是示例配置名，按[绑定指南](docs/REUSE.md)关联到自己的作业。**复用时请核对 `mode=REUSE` 和 `new_allocation=false`。**

## 离线演示

使用 uv 和 Python 3.12 即可在本机预览以下合成示例，无须 GPU 或 Slurm。

```bash
git clone https://github.com/odsbaron/slurm-gpu-dispatch.git
cd slurm-gpu-dispatch
uv sync --locked --python 3.12
uv run --locked gpu-dispatch doctor
uv run --locked gpu-dispatch plan examples/reuse.json
uv run --locked gpu-dispatch plan examples/adaptive.json --sample examples/sample.json
```

[复用示例](examples/reuse.json)显示 `gpus=4` 和 `new_allocation=false`。离线预览只读取配置，无法证明原作业还在运行。

[弹性示例](examples/adaptive.json)的候选顺序为 `[6,4,2,1]`。一台节点剩下 7 张卡和 96 个 CPU，组内仅剩 2 张卡配额。第二条预览会选 2 张卡。

| 单机申请 | CPU 数 | 可容纳的节点数 | 结论 |
|---|---:|---:|---|
| 6 卡 | 72 | 1 | `QUOTA` |
| 4 卡 | 48 | 1 | `QUOTA` |
| **2 卡** | **24** | **1** | **首个满足的规格** |
| 1 卡 | 12 | 1 | 满足，偏好较低 |

如果程序必须一次拿到 6 张卡，写成 `[6]`。脚本不会擅自降低并行度。如果所有规格都不满足，默认只为你的第一选择排队。观测是当时的估算，Slurm 最终决定能否启动。

## 四种普通批作业模板

| 任务 | 配置模板 | 实际行为 |
|---|---|---|
| 固定规格 | [fixed.json](examples/fixed.json) | 单节点 6 卡，按请求排队 |
| 弹性选择 | [adaptive.json](examples/adaptive.json) | 提交时按偏好选一次，排队后规格固定 |
| 参数扫描 | [array.json](examples/array.json) | 一次提交 24 个数组元素，最多同时运行 3 个 |
| 可抢占任务 | [restartable.json](examples/restartable.json) | 显式申请重新入队，任务自行保存和恢复进度 |

## 部署到登录节点

目标需已安装 uv、uv 管理的 Python 3.12 和 Slurm 客户端。把 `my-cluster` 换成 SSH 别名，从仓库运行以下命令。

```bash
uv run --locked gpu-dispatch deploy my-cluster
ssh my-cluster '~/.local/bin/gpu-dispatch doctor --slurm'
```

安装只传输 Git 当前提交中的运行文件，不包含私有配置、观测记录和本机虚拟环境。集群端离线建环境，通过检查后切换版本。部署命令不会申请 GPU。[部署、配置和回退步骤](docs/DEPLOY.md)

## 提交普通批作业

以下示例在已部署的登录节点运行。目录、账号、GPU 型号、QoS、时限和资源数字均为示例。**不要直接把仓库里的模板当作真实配置。**

1. 将自己的配置和启动脚本放在仓库外。计算节点要能访问相同的任务路径和 `$HOME`。编辑配置时，把 `task` 改成启动脚本的真实绝对路径，为本次实验设定唯一 `run_id`。
2. 用 `plan` 核对参数，再用 `check` 只读核查集群、配额、已有作业和文件。若看到 `BLOCKED`，先查清原因。检查通过仅代表可以尝试排队。
3. 确认任务和资源预算后，用同一个 ID 提交一次。后续由 Slurm 调度。用 `status` 查看当前排队原因和计算节点留下的退出记录。

```bash
umask 077
tool="$HOME/.local/bin/gpu-dispatch"
examples="$HOME/.local/share/slurm-gpu-dispatch/current/examples"
mkdir -p "$HOME/gpu-jobs"
cp "$examples/fixed.json" "$HOME/gpu-jobs/run.json"
cp "$examples/task.sh" "$HOME/gpu-jobs/task.sh"
# 先编辑上述两个文件。把 run_id 设为自己的唯一标识。
cfg="$HOME/gpu-jobs/run.json"
"$tool" plan "$cfg"
"$tool" check "$cfg"
```

下列第一条命令会真实申请资源。假设已把配置中的 `run_id` 改为 `trial-001`。

```bash
"$tool" submit "$cfg" --confirm trial-001
"$tool" status "$cfg"
```

启动脚本运行时，环境变量 `DISPATCH_GPUS` 给出选中的卡数，`DISPATCH_SLOT` 给出数组索引，`DISPATCH_CHECKPOINT_DIR` 指向该元素的持久化目录。示例只运行一次 GPU 信息查询。实际并行进程数、数据切分、环境加载和恢复逻辑由任务负责。

## 观测与回放

在登录节点使用上面的普通批作业配置 `$cfg`。本机也可以直接运行 `uv run --locked gpu-dispatch replay examples/adaptive.json --history examples/history.jsonl` 回放合成数据。

```bash
umask 077
"$tool" observe "$cfg" >> "$HOME/gpu-jobs/history.jsonl"
"$tool" replay "$cfg" --history "$HOME/gpu-jobs/history.jsonl"
```

`observe` 每次只采一份。按站点允许的频率运行，已有统一监测时优先复用。不要把 `submit` 放入轮询循环。快照包含集群配置范围和剩余容量，请保留在本地。

## 代码组织与开发

[调度设计与实施计划](docs/PLAN.md) · [配置、运维与故障恢复](docs/OPERATIONS.md) · [示例](examples/) · [测试](tests/)

```text
src/slurm_gpu_dispatch/
├── __init__.py
├── __main__.py     # 支持 python -m slurm_gpu_dispatch
├── cli.py          # 命令行入口
├── profiles.py     # 私有配置的读取与创建
├── config.py       # 任务参数和类型校验
├── planner.py      # 单节点规格选择和历史回放
├── slurm.py        # 解析节点、配额与队列，构造 Slurm 请求
├── scheduler.py    # 预检、排队决策和环境检查
├── registry.py     # 提交登记、去重和状态核对
├── reuse.py        # 绑定原作业、复用队列和状态
├── agent.py        # 计算节点串行执行器
├── attach.py       # 可选的 tmux 空闲会话连接
├── worker.py       # 计算节点启动、断点目录和退出记录
├── deploy.py       # 从 Git 提交部署到登录节点
└── runtime/        # Slurm 启动入口与 Linux 安装脚本
tests/              # 单元测试、模拟队列、安装与回退测试
examples/           # 合成配置、历史快照和示例任务
docs/               # 实施计划和运维说明
```

命令 `gpu-dispatch` 由 [pyproject.toml](pyproject.toml) 注册。旧的根目录脚本调用已合并到该命令。登录节点原有的 `~/.local/bin/gpu-dispatch` 路径不变。

```bash
uv sync --locked --python 3.12
uv run --locked python -m unittest discover -s tests -v
uv build --offline
bash tests/wheel.sh
```

## 从 0.3 升级

已有 JSON 配置、提交登记、队列名称和状态文件可以继续使用。在登录节点运行 `~/.local/bin/gpu-dispatch --version` 确认新版本。计算节点通过共享路径启动提交时的 uv 环境和随作业保存的 `worker.py`，无需联网安装。保留排队中或可重启作业引用的旧版本环境，直到这些作业结束。原有 Bash 启动脚本无需改写。

## 兼容范围

- 针对一个集群、一个分区、单节点同型号 GPU、一个前台启动器设计。在线估算依赖 `scontrol show nodes -d -o` 的类型化 `GresUsed` 及 `scontrol show assoc_mgr flags=qos` 的 `GrpTRES` 文本格式。部分站点会限制这些查询，详见[兼容性说明](docs/OPERATIONS.md)。
- 本地测试用隔离的 Slurm 替身覆盖成功、失败、断线、并发和重启路径。首次上线请按计划在自己的测试队列验证一项小作业。
- 仓库只包含通用脚本与合成样例。没有 SSH 密钥、真实作业记录、登录脚本或定时提交服务。
