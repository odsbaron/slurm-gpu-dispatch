"""One serial consumer inside a verified srun allocation. Never allocates resources."""

import fcntl
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import registry, reuse, slurm
from .config import Job, identifier


def verify(job: Job, allocation: dict) -> None:
    if os.environ.get("SLURM_JOB_ID") != job.allocation_id or allocation["state"] != "RUNNING":
        raise ValueError("Agent must run inside the matching live allocation")
    if socket.gethostname().split(".")[0] != allocation["node"].split(".")[0]:
        raise ValueError("Wrong compute node")
    if os.environ.get("SLURM_CLUSTER_NAME", job.cluster) != job.cluster:
        raise ValueError("Wrong cluster")
    devices = os.environ.get("CUDA_VISIBLE_DEVICES", "").split(",")
    if (
        not all(devices)
        or len(set(devices)) != job.gpu_options[0]
        or len(devices) != len(set(devices))
    ):
        raise ValueError("Unexpected CUDA_VISIBLE_DEVICES")


def devices(job: Job) -> list[str]:
    # A cgroup may expose local ordinals. Use UUIDs for the busy check, never change visibility.
    rows = slurm.query("nvidia-smi", "--query-gpu=index,uuid", "--format=csv,noheader,nounits")
    mapping = {}
    for row in rows.splitlines():
        index, uuid = map(str.strip, row.split(",", 1))
        if not uuid.startswith("GPU-"):
            raise ValueError("Missing GPU UUID")
        mapping[index] = uuid
    width = job.gpu_options[0]
    if len(mapping) == width:
        return list(mapping.values())
    raw = os.environ.get("SLURM_STEP_GPUS") or os.environ.get("SLURM_JOB_GPUS", "")
    ids = raw.split(",")
    if len(set(ids)) != width or not all(i in mapping for i in ids):
        raise ValueError("Cannot identify the GPUs assigned to this step")
    return [mapping[i] for i in ids]


def busy(job: Job) -> bool:
    selected = devices(job)
    output = slurm.query(
        "nvidia-smi",
        "-i",
        ",".join(selected),
        "--query-compute-apps=pid",
        "--format=csv,noheader,nounits",
    )
    return bool(output.strip())


def heartbeat(job: Job, state: str, **extra) -> None:
    reuse.write_json(
        reuse.pool(job) / "agent.json",
        {
            "state": state,
            "time": int(time.time()),
            "pid": os.getpid(),
            "node": socket.gethostname().split(".")[0],
            **extra,
        },
    )


def run_one(job: Job, marker: Path, allocation: dict) -> None:
    run_id = identifier(marker.name.split("_", 1)[1], "run_id")
    root = registry.directory(job).parent / run_id
    request = reuse.read_json(root / "request.json")
    if (
        request.get("run") != run_id
        or request.get("scope") != job.scope
        or request.get("job_id") != job.allocation_id
        or request.get("gpus") != job.gpu_options[0]
        or request.get("allocation_submitted") != job.allocation_submitted
    ):
        raise ValueError("Queued request does not match this allocation")
    timeout = request["minutes"] * 60
    if (reuse.pool(job) / "paused").exists():
        return
    # Atomically remove from the inbox before launching. Never retry an uncertain execution.
    marker.rename(root / "accepted")
    result = {"job_id": job.allocation_id, "state": "RUNNING", "start": int(time.time())}

    def record(**fields):
        result.update(fields)
        reuse.write_json(root / "reuse-state.json", result)

    if allocation["end"] - time.time() < timeout:
        record(state="INSUFFICIENT_TIME")
        return
    record()
    heartbeat(job, "RUNNING", run=run_id)
    cmd = [
        sys.executable,
        "-I",
        "-B",
        str(root / "worker.py"),
        str(root),
        run_id,
        str(request["gpus"]),
        *request["args"],
    ]
    try:
        with (root / "reuse.out").open("ab") as out, (root / "reuse.err").open("ab") as err:
            with subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                env=slurm.clean_env(),
                cwd=request["cwd"],
                start_new_session=True,
            ) as proc:
                deadline = time.monotonic() + timeout
                while proc.poll() is None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        # Only this task's new process group is signalled. Never signal the shell.
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        proc.wait()
                        record(state="TIMED_OUT", end=int(time.time()), exit_code=124)
                        return
                    try:
                        proc.wait(timeout=min(remaining, 20))
                    except subprocess.TimeoutExpired:
                        heartbeat(job, "RUNNING", run=run_id)
                code = proc.returncode
                record(
                    state="COMPLETED" if code == 0 else "FAILED",
                    exit_code=code,
                    end=int(time.time()),
                )
    except OSError as exc:
        record(state="FAILED", error=str(exc), end=int(time.time()))


def tick(job: Job) -> str:
    if (reuse.pool(job) / "paused").exists():
        return "PAUSED"
    markers = reuse.pending(job)
    if not markers:
        return "IDLE"
    allocation = reuse.parent(job)
    verify(job, allocation)
    if busy(job):
        return "GPU_BUSY"
    run_one(job, markers[0], allocation)
    heartbeat(job, "IDLE")
    return "IDLE"


def serve(job: Job) -> int:
    if not job.allocation_id or os.environ.get("SLURM_JOB_ID") != job.allocation_id:
        raise ValueError("Run serve only inside the designated allocation")
    path = reuse.ensure_pool(job)
    with (path / "agent.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        allocation = reuse.parent(job)
        verify(job, allocation)
        last, stamp = "", 0
        while time.time() < allocation["end"]:
            info = {}
            try:
                state = tick(job)
            except (RuntimeError, OSError, ValueError) as exc:
                state = "BLOCKED"
                info["reason"] = str(exc)
            if state != last or time.time() - stamp >= 20:
                heartbeat(job, state, **info)
                stamp = time.time()
                last = state
            time.sleep(30 if state in ("BLOCKED", "GPU_BUSY") else 5)
        heartbeat(job, "EXPIRED")
    return 0
