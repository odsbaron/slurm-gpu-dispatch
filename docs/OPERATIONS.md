# 配置、运维与故障恢复

交互式复用请先阅读[绑定和操作说明](REUSE.md)。以下配置适用于普通批作业。

## 配置契约

复制一个 [JSON 模板](../examples/fixed.json) 到仓库外，以 UTF-8 保存。实际登录、跳板机和凭据由站点管理。工具在登录节点本地运行，不接收 SSH 密码。

| 字段 | 约定 |
|---|---|
| `run_id` | 同一逻辑实验使用同一 ID。以字母或数字开头，总长 1–48，可含点、短线、下划线 |
| `cluster` | 与 `scontrol show config` 返回的 ClusterName 一致 |
| `partition`、`account`、`qos` | 你获准使用的单个分区、计费账号和服务等级 |
| `gpu_type` | GRES 中实际使用的 GPU 型号部分，例如 `gpu:a6000:2` 中的 `a6000` |
| `gpu_options` | 允许的正整数数组，顺序即偏好，不重复。程序必须支持每个值 |
| `cpus_per_gpu`、`minutes` | 每卡 CPU 数和单个元素的最长运行分钟数，均为正整数 |
| `memory_mib` | 可选，单个元素整台节点申请的主机内存 MiB。省略时由站点决定，预估中不检查内存 |
| `task`、`args` | 共享存储上的 Bash 脚本绝对路径，以及可选的位置参数数组。不要传入密钥 |
| `items`、`parallel` | 数组总元素数和并发上限，均默认 1，后者不能超过前者 |
| `preemptible`、`resumable` | 必填布尔值。可抢占模式要求两者都为 true，实际能否被抢占、重新入队由站点决定 |

工具为普通任务传递 `--no-requeue`，可抢占任务传递 `--requeue`。配置中的 QoS 名称由使用者指定，脚本不会猜测哪种 QoS 提供抢占。申请前务必核对站点策略。进程可能在没有宽限期的情况下退出，详情见 [Slurm 抢占文档](https://slurm.schedmd.com/preempt.html)。

## 启动脚本与持久化

工具把 Python 执行器和入口 Bash 文件分别保存为登记目录下的 `worker.py` 和 `task.sh`。Slurm 启动脚本用提交时的 uv 环境运行保存的执行器，工作目录为原始入口脚本所在目录。通过当前工作目录查找项目资源，不要依赖复制后 `$0` 的位置。其他文件和环境不会被打包，建议固定依赖版本。使用 Slurm 设置的设备可见性。不要硬编码物理卡号。

- 用 `DISPATCH_GPUS` 配置并行进程数，脚本默认只启动一个前台 Bash 入口。
- 用 `DISPATCH_SLOT` 选择独立参数或种子，单任务为 0，数组为 0 到 `items - 1`。
- 用 `DISPATCH_CHECKPOINT_DIR` 定期保存进度，写到同一文件系统的临时文件，再原子重命名。每次启动先验证并加载最近有效的进度。目录可复用，保存与恢复由应用程序实现。
- 启动脚本应将失败状态返回给调用者，等待所有计算进程退出，避免后台任务被提前清理。

## 观测与预检

`plan` 默认离线，弹性配置不带样本时以首选规格预览。历史文件只能用于离线命令。在线弹性提交始终重查资源。单规格提交可在没有 `assoc_mgr` 查询权限时工作，仍检查集群、队列、登记和文件。完整 `check` 与 `observe` 需要查看节点和 QoS 的权限。仅在明确了解站点限制时使用固定规格。

可选的采样 cron 如下。替换全部路径，遵守站点频率限制。有现成监测时无需重复部署。示例假设有 Linux `flock`、可用的 Slurm 客户端 PATH，且 `/shared/private` 已创建并仅本人可读写。

```cron
*/30 * * * * umask 077 && /usr/bin/flock -n /shared/private/sample.lock "$HOME/.local/bin/gpu-dispatch" observe /shared/private/run.json >> /shared/private/history.jsonl 2>> /shared/private/observe.log
```

回放文件每行一个对象，格式见 [history.jsonl](../examples/history.jsonl)。`scope` 对应集群、分区、账户、QoS、卡型，`epoch` 为严格递增的秒数。每台在线节点保留 `gpu/cpu/mem` 剩余量。保护好观测文件，按需轮转。

| 结果 | 解释 |
|---|---|
| `NODE` | 没有单台节点同时满足卡数、CPU 和显式主机内存 |
| `UNKNOWN_QUOTA` | 存在匹配节点，但未找到可量化的有限 GPU 配额 |
| `QUOTA` | 匹配节点存在，当前可见配额不足 |
| `FIT` | 该样本通过本工具的初筛 |

回放按以上顺序分类，每个规格单独计算。频率不均匀时，样本比例不能当作时间比例。两次采样之间的短任务不可见。预测不包含公平份额、排队优先级和实际 GPU 利用率。

## 发生异常时

登记位于 `$HOME/.local/state/gpu-dispatch/<cluster>/<run_id>/`。同一用户各次调用必须共享该目录且文件系统支持原子创建。保留 `intent.json`、`jobid`、`task.sh`、`worker.py`、输出日志和各元素的 `slots/<index>/status`。不要把登记目录提交到 Git。

| 输出 | 处理方法 |
|---|---|
| `BLOCKED`，退出码 4 | 检查 `conflicts`、`claimed`、`task_readable` 和 `worker_readable`。相同作业名，或同分区及 QoS 下匹配任一候选规格的 bash、zsh、interactive 作业都会触发保护 |
| `SUBMITTED` | 已取得作业号，运行 `status` 查看实际状态 |
| `IN_QUEUE` | 查看 `queue` 内各元素的 `state` 和 `reason`。排队无需重复提交 |
| `UNCONFIRMED` | 已登记但没有确定作业号且队列中没有对应名字。先查队列及日志，再查站点可用的记账记录 |
| `LEFT_QUEUE` | 有作业号但已离开队列。核对每个元素的退出记录、输出和实际结果 |
| `NOT_REGISTERED` | 未找到当前 ID 的登记或在线同名记录。核对集群、主目录和 ID |

Slurm 客户端单次调用超时设为 60 秒。提交超时仍会保留登记。断线后重新登录，运行 `~/.local/bin/gpu-dispatch status "$cfg"`，也可以用 `squeue -u "$(id -un)"` 查找名为 `gd-<run_id>` 的作业。有作业号且站点开放记账查询时，用 `sacct -j JOBID --format=JobID,State,ExitCode` 交叉核实。只有清楚旧作业已经结束或确实未提交，才为新的尝试分配新 ID。程序不会自动删除登记、重试或取消任何作业。

被强制终止时，槽位记录可能停留在 `STARTED`。重启会更新状态，标准输出和错误日志采用追加模式。即使看见 `EXIT=0`，也应验证输出的业务完整性。
