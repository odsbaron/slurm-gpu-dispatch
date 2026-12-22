# 第一次用 GPU Dispatch 跑任务

**手里有卡就用原作业，正在排队也能先放任务。** 下文用四卡和六卡各一个交互作业举例。你只需要选其中一个。每组按顺序跑任务，两组可以同时工作。

| 你想做什么 | 从哪里开始 |
|---|---|
| 在本机试一下，不连接集群 | [离线演示](../README.md#离线演示) |
| 第一次安装或还没绑定作业 | [安装](DEPLOY.md) → [绑定作业并启动执行器](REUSE.md) |
| 已有四卡，或者六卡还在排队 | [选择队列](#1-选择队列) |
| 已提交，想看进度和日志 | [查看进度](#4-查看进度) |
| 确实需要新申请 GPU | [普通批作业](#需要新申请-gpu-时) |

## 1 选择队列

先用自己的 SSH 别名登录集群。下面的命令都在**登录节点**执行。`gpu4` 和 `gpu6` 是私有配置名，安装工具后需要自己绑定。只运行已配置队列对应的 `pool` 命令。

```bash
tool="$HOME/.local/bin/gpu-dispatch"
"$tool" profiles
"$tool" pool gpu4
"$tool" pool gpu6
```

核对 `parent.job_id` 是你的原作业号，再看下面两种常见情况。

| 队列 | 看到什么 | 接下来会发生什么 |
|---|---|---|
| 四卡 `gpu4` | `parent.state=RUNNING`，`agent.state=IDLE` | 执行器已就绪，领取任务前会检查 GPU 是否有人在用 |
| 六卡 `gpu6` | `parent.state=PENDING`，`watcher.state=WAITING_ALLOCATION` | 可提前入队。获卡后，等待程序在原会话出现空闲提示符时启动执行器 |

如果还没有执行器或等待程序，先看[启动步骤](REUSE.md#启动执行器)。保持原 tmux 会话存活。等待自动连接时，按 `Ctrl+B` 再按 `D` 分离，不要输入 `exit`。

## 2 准备任务

把下面的路径换成集群共享目录里的 Bash 启动脚本。脚本在原目录运行，应在前台等待训练结束。多卡训练由脚本读取 `DISPATCH_GPUS` 设置进程数，并沿用 Slurm 给出的 `CUDA_VISIBLE_DEVICES`。脚本内不要再申请 GPU。

给四卡安排一次最长 120 分钟的训练。要提前排到六卡，改用 `profile=gpu6`，并给新实验取一个独立的名字，例如 `run=train-002`。

```bash
profile=gpu4
run=train-001
task=/shared/project/train.sh
"$tool" prepare "$profile" --run-id "$run" --task "$task" --minutes 120 &&
  "$tool" check "$run"
```

到这里还没有入队。核对 `job_id`、`gpus`、`minutes`，并确认 **`mode=REUSE`、`new_allocation=false`、`state=READY_TO_QUEUE`**。

如果提示实验名已存在，先用 `"$tool" status "$run"` 查原任务。若出现 `BLOCKED`，先看 `blocked_by`。不要换成普通模板重试。

## 3 确认入队

在同一个终端执行一次。这里确认的是实验名，例如 `train-001`。

```bash
"$tool" submit "$run" --confirm "$run"
```

`QUEUED` 表示任务已交给原作业，`WAITING_ALLOCATION` 表示还在等原作业获卡。两者都不需要再次提交。此时可以断开本次登录，保留原交互会话和等待程序。

## 4 查看进度

重新登录后也可以按实验名查询。下面以四卡的 `train-001` 为例。

```bash
tool="$HOME/.local/bin/gpu-dispatch"
"$tool" status train-001
"$tool" pool gpu4
```

`status` 看一次实验，`pool` 看整组卡。复用任务共用原作业号，在 `squeue` 里找不到单独的实验名是正常的。

| 看见的状态 | 现在做什么 |
|---|---|
| `WAITING_FOR_PROMPT` | 等待原 tmux 窗格空闲、分离并显示 Shell 提示符 |
| `GPU_BUSY` / `PAUSED` | 前者等已有计算结束，后者核实暂停原因再恢复 |
| `RUNNING` | 查看 `status` 返回的 `ledger` 目录，标准输出为 `reuse.out`，错误日志为 `reuse.err` |
| `COMPLETED` | 核对 `exit_code=0` 和实验产物。卡仍归原作业，下一项可继续运行 |
| `FAILED` / `TIMED_OUT` | 查日志和检查点。时限从任务启动时计算，超时会终止本次任务 |
| `INSUFFICIENT_TIME` / `PARENT_GONE` | 原作业剩余时间不够或已离开队列。核查执行记录，调度器不会自动申请新卡 |
| `STALE` / `UNCONFIRMED` | 稍后复查心跳、原作业和日志。先确认任务是否已经启动，避免重复提交 |

要手动使用这组卡，先运行 `"$tool" pool gpu4 --pause`，等当前任务结束。手动用完后运行 `"$tool" pool gpu4 --resume`。暂停只阻止领取下一项。

## 需要新申请 GPU 时

用[普通模板](../README.md#四种普通批作业模板)创建私有配置。按[批作业步骤](DEPLOY.md#3-配置一个任务)预检。普通模式预检通过会显示 `mode=READY_TO_QUEUE`，此时执行 `submit` 会向 Slurm 申请资源。提交后用 `status` 查新作业号和队列原因。

## 交给 AI 助手时怎么说

> 只检查我的四卡和六卡队列。告诉我原作业状态、执行器是否在线、前面有几个任务，不提交。

> 把 `/shared/project/train.sh` 作为 `train-002` 放到已绑定的 `gpu6`，最长 120 分钟。可以等六卡获批，禁止另行申请。入队后返回实验名、原作业号和日志目录。

给助手的操作规则见 [AGENTS.md](../AGENTS.md)。
