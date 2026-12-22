"""Persistent one-shot claims and queue reconciliation across SSH sessions."""

import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

from . import slurm
from .config import Job

PACKAGE = Path(__file__).resolve().parent
BOOTSTRAP = PACKAGE / "runtime" / "worker.sbatch"
WORKER = PACKAGE / "worker.py"


def directory(job: Job) -> Path:
    home = os.environ.get("HOME", "")
    if not re.fullmatch(r"/[^%\x00\r\n]+", home):
        raise ValueError("Need an absolute shared HOME without % or newlines")
    return Path(home) / ".local/state/gpu-dispatch" / job.cluster / job.run_id


def readable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.R_OK)


def worker_ready() -> bool:
    return readable(BOOTSTRAP) and readable(WORKER) and os.access(sys.executable, os.X_OK)


def status(job: Job, root: Path, queue: list[dict[str, str]]) -> dict:
    jobid = root / "jobid"
    jid = jobid.read_text(encoding="utf-8").strip() if jobid.is_file() else ""
    if jid and not re.fullmatch("[0-9]+", jid):
        raise ValueError("Invalid job ID file")
    active = [
        row
        for row in queue
        if row["name"] == job.name
        and (not jid or row["id"] == jid or row["id"].startswith(jid + "_"))
    ]
    if active:
        state = "IN_QUEUE"
    elif jid:
        state = "LEFT_QUEUE"
    else:
        state = "UNCONFIRMED" if root.is_dir() else "NOT_REGISTERED"
    slots = root / "slots"
    records = {}
    if slots.is_dir():
        for slot in slots.iterdir():
            path = slot / "status"
            if slot.name.isdecimal() and path.is_file():
                records[slot.name] = path.read_text(encoding="utf-8").rstrip("\n")
    return {
        "run": job.run_id,
        "state": state,
        "job_id": jid or None,
        "queue": active,
        "slot_status": records,
        "ledger": str(root),
    }


def write_once(path: Path, value: str) -> None:
    with path.open("x", encoding="utf-8") as stream:
        stream.write(value + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def claim(job: Job, plan: dict, root: Path) -> None:
    parent = root.parent
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = parent.lstat()
    if parent.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Unsafe registry directory")

    # Only the process that creates this directory may invoke sbatch, even after a timeout.
    try:
        root.mkdir(mode=0o700)
    except FileExistsError as exc:
        raise FileExistsError("Cannot claim run ID. Inspect status before retrying.") from exc
    write_once(root / "intent.json", json.dumps({"time": int(time.time()), "plan": plan}))
    shutil.copyfile(job.task, root / "task.sh")
    shutil.copyfile(WORKER, root / "worker.py")


def submit(job: Job, plan: dict, root: Path) -> dict:
    if job.allocation_id is not None:
        raise ValueError("An allocation-bound task cannot call sbatch")
    claim(job, plan, root)
    try:
        reply = slurm.query(
            "sbatch",
            *plan["sbatch_options"],
            str(BOOTSTRAP),
            sys.executable,
            str(root),
            job.run_id,
            str(plan["gpus"]),
            *job.args,
        )
        match = re.fullmatch(r"([0-9]+)(?:;[A-Za-z0-9_.-]+)?\s*", reply)
        if not match:
            raise ValueError("Invalid sbatch reply")
    except (OSError, ValueError, RuntimeError) as exc:
        raise RuntimeError(
            "No confirmed job ID. Claim retained. Inspect status and Slurm before any new run."
        ) from exc

    jid = match[1]
    try:
        write_once(root / "jobid.tmp", jid)
        (root / "jobid.tmp").replace(root / "jobid")
    except OSError as exc:
        raise RuntimeError(f"Slurm accepted job {jid}. Cannot save ID. Do not resubmit.") from exc
    return {
        "state": "SUBMITTED",
        "job_id": jid,
        "run": job.run_id,
        "ledger": str(root),
        "gpus": plan["gpus"],
        "peak_gpus": plan["peak_gpus"],
    }
