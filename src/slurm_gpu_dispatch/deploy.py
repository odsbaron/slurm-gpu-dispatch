"""Deploy only committed runtime files from the source checkout."""

import re
import shlex
import subprocess
import tomllib
from pathlib import Path

PACKAGE = "src/slurm_gpu_dispatch"
INSTALLER = f"{PACKAGE}/runtime/install-user.sh"
RUNTIME = (
    ".python-version",
    "pyproject.toml",
    "uv.lock",
    "README.md",
    f"{PACKAGE}/__init__.py",
    f"{PACKAGE}/__main__.py",
    f"{PACKAGE}/cli.py",
    f"{PACKAGE}/profiles.py",
    f"{PACKAGE}/config.py",
    f"{PACKAGE}/planner.py",
    f"{PACKAGE}/scheduler.py",
    f"{PACKAGE}/slurm.py",
    f"{PACKAGE}/registry.py",
    f"{PACKAGE}/reuse.py",
    f"{PACKAGE}/agent.py",
    f"{PACKAGE}/attach.py",
    f"{PACKAGE}/worker.py",
    f"{PACKAGE}/deploy.py",
    INSTALLER,
    f"{PACKAGE}/runtime/worker.sbatch",
    "examples/fixed.json",
    "examples/task.sh",
)


def git(*args: str, cwd: Path | None = None) -> bytes:
    return subprocess.check_output(["git", *args], cwd=cwd)


def checkout() -> Path:
    root = Path(git("rev-parse", "--show-toplevel").decode().strip())
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    if (
        project.get("project", {}).get("name") != "slurm-gpu-dispatch"
        or not (root / INSTALLER).is_file()
    ):
        raise ValueError("Run deploy from the slurm-gpu-dispatch Git checkout")
    return root


def deploy(host: str) -> int:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", host):
        raise ValueError("Expected an SSH alias")
    root = checkout()
    revision = git("rev-parse", "HEAD", cwd=root).decode().strip()
    if git("status", "--porcelain", "--", *RUNTIME, cwd=root):
        raise ValueError("Commit runtime changes first")
    installer = git("show", f"{revision}:{INSTALLER}", cwd=root).decode()
    archive = git("archive", "--format=tar", revision, "--", *RUNTIME, cwd=root)
    command = shlex.join(["bash", "-c", installer, "install-user", revision])
    print(f"Installing {revision} on {host}", flush=True)
    return subprocess.run(
        ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=60", host, command],
        input=archive,
        check=False,
    ).returncode
