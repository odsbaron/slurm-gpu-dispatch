"""Private profiles and a uv-managed front end to the single Slurm submission path."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "bin" / "gpu-dispatch"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}")
SLURM = ("scontrol", "squeue", "sbatch")


def profiles() -> Path:
    return Path.home() / ".config" / "slurm-gpu-dispatch"


def config(value: str) -> Path:
    if "/" in value or value.endswith(".json"):
        return Path(value).expanduser().resolve(strict=True)
    if not NAME.fullmatch(value):
        raise ValueError("Use a profile name or an explicit configuration path")
    return (profiles() / f"{value}.json").resolve(strict=True)


def clean_env() -> dict[str, str]:
    # Do not export the submission tool's Python environment into the batch job.
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env.pop("UV_PROJECT_ENVIRONMENT", None)
    venv = Path(sys.prefix) / "bin"
    env["PATH"] = os.pathsep.join(
        p for p in env.get("PATH", "").split(os.pathsep)
        if p and Path(p).resolve() != venv.resolve()
    )
    return env


def doctor(require_slurm: bool) -> int:
    binaries = {name: shutil.which(name) for name in ("perl", "bash", *SLURM)}
    checks = {
        "python_312": sys.version_info[:2] == (3, 12),
        "project_venv": Path(sys.prefix).resolve() == (ROOT / ".venv").resolve(),
        "backend": os.access(BACKEND, os.X_OK),
        "worker": os.access(ROOT / "bin/worker.sbatch", os.R_OK),
        "commands": all(binaries.values()) if require_slurm else bool(
            binaries["perl"] and binaries["bash"]
        ),
    }
    if checks["commands"] and checks["backend"] and checks["worker"]:
        for cmd in (["perl", "-c", str(BACKEND)], ["bash", "-n", str(ROOT / "bin/worker.sbatch")]):
            run = subprocess.run(cmd, capture_output=True, text=True, check=False)
            checks[cmd[0]] = run.returncode == 0
            if run.returncode:
                print(run.stderr, file=sys.stderr)
    ok = all(checks.values())
    print(json.dumps({"ok": ok, "checks": checks, "commands": binaries,
                      "python": sys.version.split()[0], "project": str(ROOT)}))
    return 0 if ok else 1


def prepare(args: argparse.Namespace) -> int:
    if not NAME.fullmatch(args.run_id) or args.run_id.endswith(".json"):
        raise ValueError("Invalid run ID for a named profile")
    task = Path(args.task).expanduser().resolve(strict=True)
    if not task.is_file() or not os.access(task, os.R_OK):
        raise ValueError("The task must be a readable Bash file")
    cfg = json.loads(config(args.profile).read_text(encoding="utf-8"))
    cfg.update(run_id=args.run_id, task=str(task))
    base = profiles()
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    if base.is_symlink() or base.stat().st_uid != os.getuid() or base.stat().st_mode & 0o077:
        raise ValueError("Profile directory must be private and owned by the caller")
    target = base / f"{args.run_id}.json"
    # Validate first. A hard link publishes the complete file without replacing another run.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=base) as tmp:
        json.dump(cfg, tmp, indent=2, ensure_ascii=False)
        tmp.write("\n")
        tmp.flush()
        result = subprocess.run(
            [BACKEND, "plan", tmp.name], env=clean_env(), capture_output=True, text=True
        )
        if result.returncode:
            raise ValueError(result.stderr.strip())
        os.link(tmp.name, target)
    print(json.dumps({"profile": args.run_id, "file": str(target), "submitted": False}))
    return 0


def main() -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("doctor").add_argument("--slurm", action="store_true")
    sub.add_parser("profiles")
    make = sub.add_parser("prepare", allow_abbrev=False)
    make.add_argument("profile")
    make.add_argument("--task", required=True)
    make.add_argument("--run-id", required=True)
    for action in ("plan", "replay", "observe", "check", "submit", "status"):
        cmd = sub.add_parser(action, allow_abbrev=False)
        cmd.add_argument("profile", help="private profile name or path to JSON")
        if action == "plan":
            cmd.add_argument("--sample")
        elif action == "replay":
            cmd.add_argument("--history", required=True)
        elif action == "submit":
            cmd.add_argument("--confirm", required=True)
    args = parser.parse_args()
    if args.action == "doctor":
        return doctor(args.slurm)
    if args.action == "profiles":
        print(json.dumps(sorted(p.stem for p in profiles().glob("*.json") if p.is_file())))
        return 0
    if args.action == "prepare":
        return prepare(args)
    command = [str(BACKEND), args.action, str(config(args.profile))]
    for key in ("sample", "history", "confirm"):
        value = getattr(args, key, None)
        if value is not None:
            command.extend(["--" + key, value])
    os.execve(BACKEND, command, clean_env())


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        sys.exit(f"gpu-dispatch: {exc}")
