"""Coordinate safe previews, live checks and one-shot submissions."""

import json
import os
import shutil
import sys
import time
from pathlib import Path

from . import planner, registry, reuse, slurm
from .config import Job


def doctor(*, require_slurm: bool = False) -> dict:
    env = slurm.clean_env()
    binaries = {name: shutil.which(name, path=env["PATH"]) for name in slurm.CLIENTS}
    checks = {
        "python_312": sys.version_info[:2] == (3, 12),
        "project_venv": sys.prefix != sys.base_prefix,
        "worker": registry.worker_ready(),
        "commands": not require_slurm or all(binaries.values()),
        "bash": os.access("/bin/bash", os.X_OK),
        "sh": os.access("/bin/sh", os.X_OK),
    }
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "commands": binaries,
        "python": sys.version.split()[0],
        "project": str(registry.PACKAGE),
    }


def plan(job: Job, root: Path, sample: dict | None = None) -> dict:
    result = planner.choose(job, sample)
    result["sbatch_options"] = slurm.options(job, result, root)
    if sample is not None:
        result["gpu_room"] = sample["gpu_room"]
    return result


def execute(
    action: str,
    job: Job,
    *,
    sample: Path | None = None,
    history: Path | None = None,
    confirm: str | None = None,
) -> tuple[dict, int]:
    if sample is not None and action != "plan":
        raise ValueError("Samples are for offline previews only")
    if (history is not None) != (action == "replay"):
        raise ValueError("History is required only for replay")
    if job.allocation_id is not None:
        return reuse.dispatch(action, job, confirm=confirm, sample=sample)
    if action == "replay":
        return planner.replay(job, history), 0
    if action == "plan":
        snapshot = None
        if sample is not None:
            snapshot = json.loads(sample.read_text(encoding="utf-8"))
            if not isinstance(snapshot, dict):
                raise ValueError("Expected a snapshot")
        return {**plan(job, registry.directory(job), snapshot), "mode": "OFFLINE"}, 0
    if action not in {"observe", "status", "check", "submit"}:
        raise ValueError("Unknown action")
    if action == "submit" and confirm != job.run_id:
        raise ValueError("Confirm the exact run_id")
    slurm.guard(job)
    if action == "observe":
        return slurm.observe(job), 0
    root = registry.directory(job)
    if action == "status":
        return registry.status(job, root, slurm.my_queue()), 0

    # Fixed submissions can queue without access to the site's QoS inventory.
    live = slurm.observe(job) if action == "check" or len(job.gpu_options) > 1 else None
    result = plan(job, root, live)
    result.update(
        conflicts=slurm.conflicts(job, slurm.my_queue()),
        claimed=os.path.lexists(root),
        task_readable=registry.readable(job.task),
        worker_readable=registry.worker_ready(),
    )
    if live is not None and not 0 <= int(time.time()) - live["epoch"] <= 60:
        raise ValueError("Stale measurement")
    ready = not (result["conflicts"] or result["claimed"]) and (
        result["task_readable"] and result["worker_readable"]
    )
    if action == "check" or not ready:
        result["mode"] = "READY_TO_QUEUE" if ready else "BLOCKED"
        return result, 0 if ready else 4
    return registry.submit(job, result, root), 0
