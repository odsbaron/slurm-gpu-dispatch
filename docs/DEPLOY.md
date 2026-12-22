# 使用 uv 部署到 Slurm 登录节点

## 1. 准备环境

本机需要 Git、OpenSSH 和 uv。在仓库内运行 `uv sync --locked --python 3.12`。工具固定使用 Python 3.12 系列，允许本机和集群使用不同补丁版本。不要复制本机虚拟环境。

目标需要 Linux、Bash、GNU tar、coreutils、flock、Slurm 客户端和 uv 管理的 Python 3.12。将 uv 放在 `~/.local/bin/uv` 或非交互 SSH 的 PATH 里。安装程序只使用现成的解释器和锁文件，整个集群端可以离线。使用自己的 SSH 别名与站点批准的登录路径。部署不会改动 SSH 配置、Shell 初始化文件、队列或定时器。

## 2. 安装与验证

```bash
uv run --locked gpu-dispatch deploy my-cluster
ssh my-cluster '~/.local/bin/gpu-dispatch doctor --slurm'
```

计算节点必须能以相同绝对路径读取作业登记和已部署的 uv 环境，包括 uv 管理的 Python 解释器。计算节点不需要执行 uv 同步。

在本机的 Git 工作树中执行 `deploy`。集群端通过 uv 非编辑安装 Python 包，保留旧版本使用的命令与回退链接。部署端只读取当前提交的运行文件白名单，发现这些文件有未提交修改时会停止。每个提交独立安装在 `~/.local/share/slurm-gpu-dispatch/releases/<commit>/`，各有自己的 `.venv`。安装过程加锁，先运行环境检查和离线预览，再原子切换 `current` 链接。已有同名无关命令时停止。重复部署同一已就绪的版本会复用其环境。

`doctor --slurm` 会确认解释器、虚拟环境、执行器文件、系统 Shell 和客户端路径。它不连接控制器。要验证实际访问权限，请继续使用 `check`。

## 3. 配置一个任务

已有运行中或正在排队的交互作业时，请直接前往[绑定原作业](REUSE.md)。以下示例适用于需要新申请 GPU 的普通批作业。

在登录节点准备只允许本人访问的 `~/.config/slurm-gpu-dispatch/`。从 [示例](../examples/) 选择模板，在仓库外编辑成自己的站点配置，例如保存在该目录下的 `fixed.json`。不要把 SSH 信息、凭据或实际队列记录写入仓库。

```bash
tool="$HOME/.local/bin/gpu-dispatch"
"$tool" profiles
"$tool" prepare fixed --run-id trial-001 --task /shared/my-project/train.sh
"$tool" plan trial-001
"$tool" check trial-001
```

`prepare` 要求可读的 Bash 文件。它复制模板、替换实验 ID 和任务路径，离线校验后独占写入 `trial-001.json`。若需要修改卡数或时长，请在排队前编辑该文件并重新预览。现有的 JSON 绝对路径仍然可用。任务需要的训练环境由自己的启动脚本加载，调度入口会从批作业的环境里移除自己的虚拟环境路径。

以下首行会发出实际请求。只在已准备好实际任务并确认预检结果后执行。

```bash
"$tool" submit trial-001 --confirm trial-001
"$tool" status trial-001
```

只读命令 `observe`、`replay`、`status` 继续沿用已有的配置、登记和记录，详细含义见[运维指南](OPERATIONS.md)。

## 4. 升级和回退

推送更新后，在本机检出目标提交并重新执行部署命令。首次安装没有上个版本。若存在 `previous`，以下命令会在预检通过后切换回上个版本，保留私有配置和作业登记。

```bash
ssh my-cluster '~/.local/share/slurm-gpu-dispatch/current/bin/install-user --rollback'
ssh my-cluster '~/.local/bin/gpu-dispatch doctor --slurm'
```

切换工具版本不会撤销或重提作业。保留仍被任务引用的发布目录。若提交应答丢失，先核实 `status`，不要靠回退版本或更换 ID 重试。

## 5. 本地测试

```bash
uv run --locked python -B -m unittest discover -s tests -v
uv build --offline
bash tests/wheel.sh
```

Linux 持续集成另在隔离的临时主目录测试初次安装、重复部署、版本切换和回退。SSH 和 Slurm 命令在这项测试中都由本地替身提供。
