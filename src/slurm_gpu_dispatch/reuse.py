"""Queue work for one owned interactive allocation. This path never requests resources."""

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

from . import registry, slurm
from .config import Job


def pool(job: Job) -> Path:
    if not job.allocation_id or not job.allocation_submitted:
        raise ValueError("Select an allocation-bound profile")
    stamp = job.allocation_submitted.replace(":", "")
    return (
        Path.home()
        / ".local/state/gpu-dispatch-reuse"
        / job.cluster
        / f"{job.allocation_id}-{stamp}"
    )


def ensure_pool(job: Job) -> Path:
    path = pool(job)
    for directory in (path, path / "pending"):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
        if directory.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Unsafe allocation directory")
    return path


def write_json(path: Path, info: dict) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    tmp.write_text(json.dumps(info) + "\n", encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def parse_parent(job: Job, text: str) -> dict:
    """Match the original job, not just a potentially recycled Slurm ID."""
    fields = {}
    for key, value in re.findall(r"(?:^|\s)([\w:]+)=(\S+)", text):
        fields.setdefault(key, value)
    expected = {
        "JobId": job.allocation_id,
        "SubmitTime": job.allocation_submitted,
        "Partition": job.partition,
        "Account": job.account,
        "QOS": job.qos,
        "BatchFlag": "0",
        "Command": "bash",
    }
    if not fields.get("UserId", "").endswith(f"({os.getuid()})"):
        raise ValueError("Parent is not owned by this user")
    for key, value in expected.items():
        if fields.get(key) != value:
            raise ValueError(f"Parent allocation mismatch: {key}")
    if fields.get("NumNodes") not in ("1", "1-1"):
        raise ValueError("Only a single node may be reused")
    width = job.gpu_options[0]
    if fields.get("TresPerNode", "").lower() != f"gpu:{job.gpu_type}:{width}".lower():
        raise ValueError("Parent allocation GPU mismatch")
    if not fields.get("NumCPUs", "").isdigit() or int(fields["NumCPUs"]) < width * job.cpus_per_gpu:
        raise ValueError("Requested CPU count exceeds parent allocation")
    if job.memory_mib:
        match = re.search(r"(?:^|,)mem=([0-9]+)([KMGT]?)(?:,|$)", fields.get("TRES", ""), re.I)
        units = {"K": 1 / 1024, "M": 1, "": 1, "G": 1024, "T": 1024**2}
        if not match or int(match[1]) * units[match[2].upper()] < job.memory_mib:
            raise ValueError("Explicit memory request cannot be verified against parent allocation")
    state = fields.get("JobState", "UNKNOWN")
    end = None
    if state == "RUNNING":
        end = int(datetime.fromisoformat(fields.get("EndTime", "")).timestamp())
        if not fields.get("NodeList"):
            raise ValueError("Missing allocation node")
    return {
        "job_id": job.allocation_id,
        "state": state,
        "end": end,
        "node": fields.get("NodeList") if state == "RUNNING" else None,
        "reason": fields.get("Reason"),
        "sid": fields.get("AllocNode:Sid", "").split(":")[-1],
    }


def parent(job: Job) -> dict:
    pool(job)
    return parse_parent(job, slurm.query("scontrol", "show", "job", "-o", job.allocation_id))


def pending(job: Job) -> list[Path]:
    return sorted((pool(job) / "pending").glob("[0-9]*_*"))


def inspect(job: Job, *, paused: bool | None = None) -> dict:
    path = pool(job)
    slurm.guard(job)
    allocation = parent(job)
    if paused is not None:
        flag = ensure_pool(job) / "paused"
        if paused:
            flag.touch(mode=0o600)
        else:
            flag.unlink(missing_ok=True)
    heartbeat = read_json(path / "agent.json")
    if heartbeat and time.time() - heartbeat["time"] > 90:
        heartbeat["state"] = "STALE"
    return {
        "parent": allocation,
        "agent": heartbeat or None,
        "watcher": read_json(path / "watcher.json") or None,
        "paused": (path / "paused").exists(),
        "queued": [p.name.split("_", 1)[1] for p in pending(job)],
    }


def enough_time(job: Job, allocation: dict) -> bool:
    return allocation["state"] == "PENDING" or (
        allocation["state"] == "RUNNING" and allocation["end"] - time.time() >= job.minutes * 60
    )


def status(job: Job, root: Path) -> dict:
    state = read_json(root / "reuse-state.json")
    result = {
        "run": job.run_id,
        "ledger": str(root),
        "job_id": job.allocation_id,
        "state": "UNCONFIRMED" if root.exists() else "NOT_REGISTERED",
        **state,
    }
    if state and state.get("job_id") != job.allocation_id:
        raise ValueError("Run belongs to a different allocation")
    if result["state"] in {"QUEUED", "RUNNING"}:
        rows = slurm.my_queue()
        active = next((r for r in rows if r["id"] == job.allocation_id), None)
        if not active:
            result["state"] = "PARENT_GONE"
        else:
            result["parent_state"] = active["state"]
            if active["state"] == "PENDING":
                result["state"] = "WAITING_ALLOCATION"
    return result


def dispatch(
    action: str, job: Job, *, confirm: str | None, sample: Path | None
) -> tuple[dict, int]:
    if action not in {"plan", "check", "submit", "status"} or sample is not None:
        raise ValueError("Reuse accepts plan, check, submit or status without capacity samples")
    if action == "submit" and confirm != job.run_id:
        raise ValueError("Confirm the exact run_id")
    root = registry.directory(job)
    plan = {
        "mode": "REUSE",
        "run": job.run_id,
        "job_id": job.allocation_id,
        "gpus": job.gpu_options[0],
        "cpus": job.cpus_per_gpu * job.gpu_options[0],
        "minutes": job.minutes,
        "new_allocation": False,
    }
    if action == "plan":
        return plan, 0
    slurm.guard(job)
    if action == "status":
        return status(job, root), 0
    allocation = parent(job)
    issues = []
    if not enough_time(job, allocation):
        issues.append("PARENT_ENDED_OR_TOO_SHORT")
    if not registry.readable(job.task) or not registry.worker_ready():
        issues.append("MISSING_TASK_OR_WORKER")
    if os.path.lexists(root) or any(r["name"] == job.name for r in slurm.my_queue()):
        issues.append("DUPLICATE_RUN")
    plan.update(parent=allocation, blocked_by=issues)
    if issues or action == "check":
        plan["state"] = "BLOCKED" if issues else "READY_TO_QUEUE"
        return plan, 4 if issues else 0

    path = ensure_pool(job)
    registry.claim(job, plan, root)
    # Publish only after both scripts and the immutable task description are present.
    request = {
        "run": job.run_id,
        "job_id": job.allocation_id,
        "scope": job.scope,
        "allocation_submitted": job.allocation_submitted,
        "gpus": job.gpu_options[0],
        "cwd": str(job.task.parent),
        "args": list(job.args),
        "minutes": job.minutes,
    }
    registry.write_once(root / "request.json", json.dumps(request))
    write_json(root / "reuse-state.json", {"job_id": job.allocation_id, "state": "QUEUED"})
    (path / "pending" / f"{time.time_ns()}_{job.run_id}").touch(mode=0o600, exist_ok=False)
    plan.update(
        state="WAITING_ALLOCATION" if allocation["state"] == "PENDING" else "QUEUED",
        ledger=str(root),
    )
    return plan, 0
