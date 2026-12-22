"""Locate the packaged Slurm runtime and run it without exporting the CLI's venv."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NoReturn

RUNTIME = Path(__file__).resolve().parent / "runtime"
SCHEDULER = RUNTIME / "scheduler.pl"
WORKER = RUNTIME / "worker.sbatch"
SLURM = ("scontrol", "squeue", "sbatch")


def clean_env() -> dict[str, str]:
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env.pop("UV_PROJECT_ENVIRONMENT", None)
    venv = (Path(sys.prefix) / "bin").resolve()
    if sys.prefix != sys.base_prefix:
        env["PATH"] = os.pathsep.join(
            part
            for part in env.get("PATH", "").split(os.pathsep)
            if part and Path(part).resolve() != venv
        )
    return env


def validate(path: Path) -> None:
    """Use the same offline validation rules as a normal plan."""
    result = subprocess.run(
        ["perl", SCHEDULER, "plan", path], env=clean_env(), capture_output=True, text=True
    )
    if result.returncode:
        raise ValueError(result.stderr.strip())


def execute(action: str, config: Path, options: list[str]) -> NoReturn:
    # Explicit interpreters work even when a wheel is unpacked without executable bits.
    os.execvpe("perl", ["perl", str(SCHEDULER), action, str(config), *options], clean_env())


def doctor(*, require_slurm: bool = False) -> dict:
    """Check local dependencies and package data without contacting Slurm."""
    env = clean_env()
    binaries = {name: shutil.which(name, path=env["PATH"]) for name in ("perl", "bash", *SLURM)}
    checks = {
        "python_312": sys.version_info[:2] == (3, 12),
        "project_venv": sys.prefix != sys.base_prefix,
        "backend": os.access(SCHEDULER, os.R_OK),
        "worker": os.access(WORKER, os.R_OK),
        "commands": all(binaries.values())
        if require_slurm
        else bool(binaries["perl"] and binaries["bash"]),
    }
    for cmd in (["perl", "-c", str(SCHEDULER)], ["bash", "-n", str(WORKER)]):
        if binaries[cmd[0]]:
            run = subprocess.run(cmd, env=env, capture_output=True, text=True)
            checks[cmd[0]] = run.returncode == 0
            if run.returncode:
                print(run.stderr, file=sys.stderr)
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "commands": binaries,
        "python": sys.version.split()[0],
        "project": str(RUNTIME.parent),
    }
