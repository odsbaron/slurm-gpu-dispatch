"""Self-contained compute-node worker. A private copy is pinned before each submission."""

import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path


def record(slot: Path, state: str) -> None:
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    restart = os.environ.get("SLURM_RESTART_COUNT", "0")
    job_id = os.environ["SLURM_JOB_ID"]
    temp = slot / f"status.{os.getpid()}"
    temp.write_text(f"{state} job={job_id} restart={restart} time={now}\n", encoding="utf-8")
    temp.replace(slot / "status")


def main(argv: list[str]) -> int:
    os.umask(0o077)
    if not os.environ.get("SLURM_JOB_ID") or len(argv) < 3:
        raise ValueError("Worker must be launched by Slurm with a run directory, ID and width")
    directory, run_id, width, *args = argv
    index = os.environ.get("SLURM_ARRAY_TASK_ID", "0")
    if not Path(directory).is_absolute() or not re.fullmatch("[0-9]+", index):
        raise ValueError("Invalid run directory or slot")
    if not re.fullmatch("[1-9][0-9]*", width):
        raise ValueError("Invalid GPU count")
    slot = Path(directory) / "slots" / index
    checkpoints = slot / "checkpoints"
    checkpoints.mkdir(parents=True, exist_ok=True, mode=0o700)
    env = dict(
        os.environ,
        DISPATCH_RUN_ID=run_id,
        DISPATCH_GPUS=width,
        DISPATCH_SLOT=index,
        DISPATCH_CHECKPOINT_DIR=str(checkpoints),
    )
    record(slot, "STARTED")
    try:
        result = subprocess.run(["/bin/bash", Path(directory) / "task.sh", *args], env=env)
    except OSError:
        record(slot, "EXIT=127")
        raise
    code = result.returncode if result.returncode >= 0 else 128 - result.returncode
    record(slot, f"EXIT={code}")
    return code


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError) as exc:
        sys.exit(f"gpu-dispatch worker: {exc}")
