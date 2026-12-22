# Agent 操作指南

本文件供在仓库里执行任务的 AI 助手使用。集群里的 `agent` 字段指计算节点执行器。给用户看的操作步骤见[快速上手](docs/QUICKSTART.md)。

## 先确定用户要做什么

| 用户的目标 | 先执行 | 到哪里停止 |
|---|---|---|
| 查询资源、作业或排队原因 | `profiles`，再按需用 `pool`、`status`、`squeue -u "$(id -un)"` | 只读，报告观测时间和范围 |
| 预览配置或评估方案 | `plan`，需要在线核实时用 `check` | 给出卡数、时限、是否新申请和阻塞原因 |
| 生成运行配置 | `prepare`，再用 `plan`、`check` | 返回私有配置名和预检结果 |
| 用已有或排队中的卡运行任务 | 核对用户指定的原作业和绑定配置 | 仅向该作业排一次，复查 `status` 和 `pool` |
| 新申请 GPU 运行任务 | 核对普通模板、允许的卡数、时限及数组并发 | 按授权提交一次，记录 Slurm 作业号 |

用户明确要运行任务时按已有授权操作。只要求检查、写文档或测试代码时，不向真实集群提交任务。缺少影响执行的目标作业、脚本或资源预算时，先查现有配置和上下文，再询问仍无法确定的部分。不要用示例值猜测真实环境。

## 复用已有作业

在登录节点执行下面的命令。先设置 `tool="$HOME/.local/bin/gpu-dispatch"`。`gpu4`、`gpu6` 是私有模板名示例。以 `profiles` 和 `plan` 的实际输出为准。

1. **定位**　`"$tool" plan "$profile"` 应有 `mode=REUSE`、`new_allocation=false`。核对 `job_id` 和 `gpus`。用 `"$tool" pool "$profile"` 核对 `parent`、`agent`、`watcher`、`paused`、`queued`。缺少绑定时按[绑定说明](docs/REUSE.md)处理，禁止切换到普通模板补申。
2. **准备**　对新的逻辑实验使用 `"$tool" prepare "$profile" --run-id "$run" --task "$task" --minutes "$minutes"`。脚本须在共享目录可读、前台运行且支持指定卡数。检查脚本是否另行申请资源。若已有该实验配置，核对内容并先查 `status`，不要覆盖。
3. **预检**　对生成的实验配置执行 `"$tool" check "$run"`。确认返回码为 0，`state=READY_TO_QUEUE`、`mode=REUSE`、`new_allocation=false`，且作业号、卡数和时限符合要求。预检通过不能证明执行器已经在线。
4. **入队**　仅在任务已获授权时执行一次 `"$tool" submit "$run" --confirm "$run"`。原作业可为 `PENDING`。记录返回的 `run`、`job_id`、`state` 和 `ledger`。不要把同一任务分配给两个队列。
5. **核实**　运行 `"$tool" status "$run"` 和 `"$tool" pool "$profile"`。检查 `agent.time` 或 `watcher.time` 是否持续更新。原作业排队期间若没有等待程序，说明还缺少自动启动步骤。需要验收时，检查退出码、`reuse.out`、`reuse.err` 和预期产物。

保留原有交互会话。只有任务涉及启用自动连接时才使用 `connect`，它会向已分离的 tmux 窗格输入启动命令，`--confirm` 需要**原 Slurm 作业号**。`serve` 只在匹配的计算节点会话内启动。不要重复启动执行器、强制分离窗口、绕开空闲检测或终止其他进程。

## 普通批作业和异常处理

- 普通模板的 `plan` 返回 `mode=OFFLINE` 和 `sbatch_options`，`check` 成功时为 `mode=READY_TO_QUEUE`。核对 `gpus`、`peak_gpus` 和时限。弹性模板提交时会重新选规格。只有获准新申请时才使用 `submit`，`--confirm` 需要**实验 ID**。详见[批作业运维](docs/OPERATIONS.md)。
- 读取 CLI 的退出码和 stdout 中的 JSON。预检或提交返回 4 时，复用看 `blocked_by`，普通模式看 `conflicts`、`claimed` 和可读性字段。其他错误查看 stderr，不能假定一定有 JSON。
- 超时、断线、`UNCONFIRMED`、`STALE` 或 `PARENT_GONE` 时，保留登记并交叉核对状态、队列、日志和可用的记账记录。共享文件系统可能延迟刷新。不要删除登记、改 ID 重投、循环提交或自动取消原作业。
- 报告实际状态，区分已预检、已入队、运行中、已退出和产物已验证。`SUBMITTED`、`QUEUED`、`LEFT_QUEUE` 都不能单独证明任务成功。向用户说明是否新增资源、下一步和未验证项。

排队中的回复示例（使用合成数据）

> `train-002` 已排到原六卡作业 `12346`，没有新申请 GPU。原作业仍为 `PENDING`，等待程序心跳正常。训练还未开始，可用 `~/.local/bin/gpu-dispatch status train-002` 查进度。

## 修改仓库时

- 项目使用 uv 和 Python 3.12。核心代码放在 [src/slurm_gpu_dispatch](src/slurm_gpu_dispatch/)，测试放在 [tests](tests/)。变更 CLI 时同步两份指南和对应示例。
- 只提交合成示例。真实站点配置、作业号、用户名、密钥、快照、日志与实验数据留在仓库外。部署流程见[部署与回退](docs/DEPLOY.md)。
- 在仓库根目录运行离线测试。复用逻辑变更要覆盖排队转运行、忙卡等待、重复登记和禁止调用 `sbatch`。打包或安装变更另跑 `uv build --offline` 和 `bash tests/wheel.sh`。

```bash
uv sync --locked --python 3.12
uv run --offline --locked python -B -m unittest discover -s tests
uv run --offline --locked gpu-dispatch plan examples/reuse.json
```
