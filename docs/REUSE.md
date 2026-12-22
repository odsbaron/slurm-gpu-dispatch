# 复用已有交互式作业

适用场景是用户自己通过 `srun --pty bash` 获得的单节点整组 GPU，或者仍在排队的同类请求。为每组卡设置独立入口。使用绑定配置提交时只向用户的共享目录写入任务，调度器不会申请新卡、取消原作业或改变原来的时限。

## 建立私有绑定

在登录节点查看自己的作业。以下编号、名称和路径均为示例。请使用所在站点的真实配置，不要将账号配置和运行记录提交到 Git。

```bash
squeue -u "$(id -un)"
scontrol show job -o 12345
tool="$HOME/.local/bin/gpu-dispatch"
```

在登录节点准备私有目录。将仓库中的[四卡示例](../examples/reuse.json)保存到该目录，取名为 `gpu4.json`。示例只用于展示格式，部署程序不创建私有配置。若已有同名文件，先核对内容，避免覆盖正在使用的绑定。

```bash
umask 077
mkdir -p -m 700 "$HOME/.config/slurm-gpu-dispatch"
```

保存后将文件权限设为 `600`，目录权限为 `700`。按原作业的 `scontrol` 输出填写以下字段。

| 模板字段 | 填写方法 |
|---|---|
| `allocation_id`、`allocation_submitted` | 原样复制 `JobId` 和 `SubmitTime`，两个值都用 JSON 字符串 |
| `cluster` | 使用 `scontrol show config` 中的 `ClusterName` |
| `partition`、`account`、`qos` | 对应 `Partition`、`Account` 和 `QOS` |
| `gpu_type`、`gpu_options` | 例如 `TresPerNode=gpu:a6000:4` 填 `"a6000"` 和 `[4]` |
| `cpus_per_gpu` | 每卡所需 CPU 数，乘以卡数后不能超过 `NumCPUs` |
| `run_id`、`task`、`minutes` | 模板默认值，创建具体实验时由 `prepare` 指定 |

配置中的两个绑定字段必须同时存在。仅支持单个固定规格的前台任务。CPU 和内存用于与原作业核对，复用模式不会创建新的 Slurm 资源隔离。如果原作业没有明确的内存上限，可以省略 `memory_mib`。请给排队中的六卡请求另建一个模板，按真实请求更改上述字段。

## 启动执行器

先在登录节点运行 `"$tool" pool gpu4` 或 `"$tool" pool gpu6`。若对应执行器已在线或等待程序心跳正常，直接进入[提交任务](QUICKSTART.md#2-准备任务)。每个原作业选择下面一种启动方式。

### 已获卡，在计算节点手动启动

推荐在原作业的计算节点 Shell 内手动启动一次，直接继承 Slurm 分配的设备。保留这个交互会话。

```bash
mkdir -p "$HOME/.local/state"
nohup "$HOME/.local/bin/gpu-dispatch" serve gpu4 \
  </dev/null >>"$HOME/.local/state/gpu4-worker.log" 2>&1 &
```

### 已获卡，从登录节点连接 tmux

如果原作业在 tmux 的 `0.0` 窗格里，且终端提示符形如 `user@host:~$`，也可以在登录节点使用一次性连接功能。待连接会话必须处于分离状态。该功能向原窗格输入一次启动命令，因此请先确认会话是你的、没有正在输入的命令，并在启动期间保持分离。它会核对作业所属用户、提交时间、tmux 会话进程、空闲提示符和作业号。不要同时使用两种启动方式。

```bash
"$tool" connect gpu4 --session gpu4 --confirm 12345
"$tool" pool gpu4
```

### 还在排队，获卡后自动启动

在登录节点把等待程序单独放进一个 tmux 会话。原作业的 tmux 窗格和提示符需满足上节条件。等待程序每 30 秒检查一次，直到原作业运行并出现可用提示符才发出启动命令。排队期间不会向待分配的终端输入命令。

```bash
tmux new-session -d -s wait-six \
  "$HOME/.local/bin/gpu-dispatch connect gpu6 --session gpu6 --confirm 12346 --wait"
"$tool" pool gpu6
```

用 `pool` 检查 watcher、agent 和 queued。连接命令发出后需要等待计算节点心跳，`BOOTSTRAP_SENT` 只表示发送了命令。如果原作业结束、挂起或运行环境出错，核对状态和日志后再处理。不会自动重新申请。

## 提交、暂停和查看结果

按[用户指南](QUICKSTART.md#2-准备任务)准备任务、预检、入队和查看日志。需要暂时手动使用卡时，参照[暂停与恢复](QUICKSTART.md#4-查看进度)。

- 使用 `gpu6` 模板和另一个实验 ID 就能提前给六卡排队。执行器按入队顺序每次领取一个任务。不同作业可独立运行。同一实验 ID 在普通提交和复用之间共用去重登记。
- 任务继承原作业的 CUDA_VISIBLE_DEVICES，且可以读取 DISPATCH_GPUS、DISPATCH_RUN_ID 和 DISPATCH_CHECKPOINT_DIR。任务需要自己启动多卡进程。
- 领取前检查剩余时间和目标卡上的计算进程。检测到占用会等待，无法核实则停止领取并显示原因。检查无法排除手动任务在稍后启动的竞争。手动使用之前请先暂停，确认没有运行中的队列任务。`--pause` 不会中断已经开始的工作。
- 日志在状态返回的 ledger 路径中，文件为 `reuse.out` 与 `reuse.err`。任务超过指定分钟数会终止该任务自己的进程组。等待期间原作业剩余时间不足时标记 INSUFFICIENT_TIME。中途丢失执行器时先核实运行记录，已领取的任务不会自动重跑。
- 子任务结束后卡仍归原交互作业，只有原作业退出或到期才由 Slurm 回收。没有绑定字段的普通模板仍使用原来的批作业提交路径。
