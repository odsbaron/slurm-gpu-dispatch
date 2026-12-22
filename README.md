# Slurm GPU Dispatch

[![Dispatch tests](https://github.com/odsbaron/slurm-gpu-dispatch/actions/workflows/ci.yml/badge.svg)](https://github.com/odsbaron/slurm-gpu-dispatch/actions/workflows/ci.yml)

面向共享 Slurm 集群的单机 GPU 提交工具。准备好任务，选定一种规格，只向 Slurm 提交一次。资源获批后，计算节点直接运行你的 Bash 启动脚本。等待期间，提交端可以离线。

适用于固定卡数训练、支持多种并行度的任务、独立参数扫描以及能从持久化检查点恢复的任务。工具遵守集群现有的队列、优先级和配额。**只有 `submit` 并确认实验 ID 才会申请资源。**

[调度设计与实施计划](docs/PLAN.md) · [配置、运维与故障恢复](docs/OPERATIONS.md) · [示例](examples/) · [测试](tests/)

## 快速开始

需要 uv、Python 3.12、Perl 5.16+ 及其标准模块、Bash 和常见 Unix 工具。Python 包没有第三方运行依赖。先用合成数据试跑，无须 GPU 或 Slurm。

```bash
git clone https://github.com/odsbaron/slurm-gpu-dispatch.git
cd slurm-gpu-dispatch
uv sync --locked --python 3.12
uv run gpu-dispatch doctor
uv run gpu-dispatch plan examples/fixed.json
uv run gpu-dispatch plan examples/adaptive.json --sample examples/sample.json
uv run gpu-dispatch replay examples/adaptive.json --history examples/history.jsonl
```

示例的候选顺序为 `[6,4,2,1]`。一台节点剩下 7 张卡和 96 个 CPU，组内仅剩 2 张卡配额。第二条预览会选 2 张卡。

| 单机申请 | CPU 数 | 可容纳的节点数 | 结论 |
|---|---:|---:|---|
| 6 卡 | 72 | 1 | `QUOTA` |
| 4 卡 | 48 | 1 | `QUOTA` |
| **2 卡** | **24** | **1** | **首个满足的规格** |
| 1 卡 | 12 | 1 | 满足，偏好较低 |

如果程序必须一次拿到 6 张卡，写成 `[6]`。脚本不会擅自降低并行度。如果所有规格都不满足，默认只为你的第一选择排队。观测是当时的估算，Slurm 最终决定能否启动。

## 四种使用方式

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

## 从预览到运行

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

```bash
umask 077
"$tool" observe "$cfg" >> "$HOME/gpu-jobs/history.jsonl"
"$tool" replay "$cfg" --history "$HOME/gpu-jobs/history.jsonl"
```

`observe` 每次只采一份。按站点允许的频率运行，已有统一监测时优先复用。不要把 `submit` 放入轮询循环。快照包含集群配置范围和剩余容量，请保留在本地。

## 代码组织与开发

```text
src/slurm_gpu_dispatch/
├── __init__.py
├── __main__.py     # 支持 python -m slurm_gpu_dispatch
├── cli.py          # 命令行入口
├── profiles.py     # 私有配置的读取与创建
├── backend.py      # 运行环境检查与调度器调用
├── deploy.py       # 从 Git 提交部署到登录节点
└── runtime/        # Perl 调度器、Slurm 执行脚本和安装脚本
tests/              # 单元测试、模拟队列、安装与回退测试
examples/           # 合成配置、历史快照和示例任务
docs/               # 实施计划和运维说明
```

命令 `gpu-dispatch` 由 [pyproject.toml](pyproject.toml) 注册。旧的根目录脚本调用已合并到该命令。登录节点原有的 `~/.local/bin/gpu-dispatch` 路径不变。

```bash
uv run python -m unittest discover -s tests
prove -v tests
uv build
bash tests/wheel.sh
```

## 兼容范围

- 针对一个集群、一个分区、单节点同型号 GPU、一个前台启动器设计。在线估算依赖 `scontrol show nodes -d -o` 的类型化 `GresUsed` 及 `scontrol show assoc_mgr flags=qos` 的 `GrpTRES` 文本格式。部分站点会限制这些查询，详见[兼容性说明](docs/OPERATIONS.md)。
- 本地测试用隔离的 Slurm 替身覆盖成功、失败、断线、并发和重启路径。首次上线请按计划在自己的测试队列验证一项小作业。
- 仓库只包含通用脚本与合成样例。没有 SSH 密钥、真实作业记录、登录脚本或定时提交服务。
