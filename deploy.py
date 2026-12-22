"""Deploy only the committed dispatch runtime to a Linux SSH alias."""

import argparse
import re
import shlex
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNTIME = (
    ".python-version", "pyproject.toml", "uv.lock", "dispatch.py",
    "bin/gpu-dispatch", "bin/dispatch-uv", "bin/install-user",
    "bin/worker.sbatch", "examples/fixed.json", "examples/task.sh",
)


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", "-C", ROOT, *args])


def deploy(host: str) -> int:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", host):
        raise ValueError("Expected an SSH alias")
    revision = git("rev-parse", "HEAD").decode().strip()
    if git("status", "--porcelain", "--", *RUNTIME, "deploy.py"):
        raise ValueError("Commit runtime changes first")
    installer = git("show", f"{revision}:bin/install-user").decode()
    archive = git("archive", "--format=tar", revision, "--", *RUNTIME)
    command = shlex.join(["bash", "-c", installer, "install-user", revision])
    print(f"Installing {revision} on {host}", flush=True)
    return subprocess.run(
        ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=60", host, command],
        input=archive, check=False,
    ).returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="SSH alias from your existing OpenSSH configuration")
    try:
        raise SystemExit(deploy(parser.parse_args().host))
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc)) from exc
