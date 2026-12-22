"""Slurm client calls, typed GRES parsing and sbatch option construction."""

import os
import pwd
import re
import subprocess
import sys
import time
from pathlib import Path

from .config import Job, count

CLIENTS = ("scontrol", "squeue", "sbatch")
QUEUE_FIELDS = ("id", "state", "qos", "gres", "partition", "reason", "name")


def clean_env() -> dict[str, str]:
    """Keep the CLI's venv out of the task's environment."""
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env.pop("UV_PROJECT_ENVIRONMENT", None)
    if sys.prefix != sys.base_prefix:
        venv = (Path(sys.prefix) / "bin").resolve()
        env["PATH"] = os.pathsep.join(
            part
            for part in env.get("PATH", "").split(os.pathsep)
            if part and Path(part).resolve() != venv
        )
    return env


def query(program: str, *args: str) -> str:
    # Never log the complete command: user arguments can contain private data.
    try:
        result = subprocess.run(
            [program, *args],
            env=clean_env(),
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{program} timed out") from exc
    if result.returncode:
        raise RuntimeError(f"{program} failed (exit {result.returncode})")
    return result.stdout


def guard(job: Job) -> None:
    if os.environ.get("SLURM_JOB_ID"):
        raise ValueError("Run on a login node outside an allocation")
    if "SLURM_CLUSTERS" in os.environ or any(
        key.startswith(("SBATCH_", "SQUEUE_", "SCONTROL_")) for key in os.environ
    ):
        raise ValueError("Unset inherited Slurm client overrides first")
    config = query("scontrol", "show", "config")
    if not re.search(rf"^\s*ClusterName\s*=\s*{re.escape(job.cluster)}\s*$", config, re.M):
        raise ValueError("Wrong Slurm cluster")
    if job.items > 1:
        limit = re.search(r"^\s*MaxArraySize\s*=\s*([0-9]+)\s*$", config, re.M)
        if not limit:
            raise ValueError("Cannot verify MaxArraySize")
        if job.items > int(limit[1]):
            raise ValueError("Array exceeds MaxArraySize")


def gpu_room(job: Job, qos_text: str) -> int | None:
    """Respect both aggregate and typed limits. N means no finite limit was reported."""
    limits = []
    key = re.compile(rf"gres/gpu(?::{re.escape(job.gpu_type)})?=(N|[0-9]+)\(([0-9]+)\)", re.I)
    active = False
    for line in qos_text.splitlines():
        line = line.strip()
        if line.startswith("QOS="):
            active = line.startswith(f"QOS={job.qos}(")
        if not active or not line.startswith("GrpTRES="):
            continue
        for entry in line.removeprefix("GrpTRES=").split(","):
            match = key.fullmatch(entry.strip())
            if match and match[1].upper() != "N":
                limits.append(max(0, int(match[1]) - int(match[2])))
    return min(limits, default=None)


def capacity(job: Job, nodes: str, qos_text: str, epoch: int) -> dict:
    """Return anonymous free counts only, keeping each physical node separate."""
    gres = re.compile(rf"(?:^|,)gpu:{re.escape(job.gpu_type)}:([0-9]+)(?=[(,]|$)", re.I)
    free = []
    matched = False
    for line in nodes.splitlines():
        fields = dict(re.findall(r"(?:^|\s)([A-Za-z_]+)=(\S+)", line))
        if job.partition not in fields.get("Partitions", "").split(","):
            continue
        total = gres.search(fields.get("Gres", ""))
        if total is None:
            continue
        matched = True
        if fields.get("State") not in {"MIXED", "IDLE", "ALLOCATED"}:
            continue
        used = gres.search(fields.get("GresUsed", ""))
        if used is None:
            raise ValueError("Missing typed GresUsed on a matching node")
        remaining = {"gpu": count(total[1], "Gres") - count(used[1], "GresUsed")}
        for name, available, allocated in (
            ("cpu", "CPUTot", "CPUAlloc"),
            ("mem", "RealMemory", "AllocMem"),
        ):
            remaining[name] = count(fields.get(available), available) - count(
                fields.get(allocated), allocated
            )
        if min(remaining.values()) < 0:
            raise ValueError("Inconsistent node resources")
        free.append(remaining)
    if not matched:
        raise ValueError("No matching typed GPU inventory in this partition")
    return {"scope": job.scope, "epoch": epoch, "gpu_room": gpu_room(job, qos_text), "free": free}


def observe(job: Job) -> dict:
    epoch = int(time.time())
    nodes = query("scontrol", "show", "nodes", "-d", "-o")
    qos = query("scontrol", "show", "assoc_mgr", "flags=qos")
    return capacity(job, nodes, qos, epoch)


def my_queue() -> list[dict[str, str]]:
    user = pwd.getpwuid(os.getuid()).pw_name
    text = query("squeue", "-h", "-u", user, "-o", "%i|%T|%q|%b|%P|%r|%j")
    jobs = []
    for line in text.splitlines():
        if not line.strip():
            continue
        fields = line.split("|", 6)
        if len(fields) != len(QUEUE_FIELDS) or not re.match(r"[0-9]", fields[0]):
            raise ValueError("Unexpected squeue output")
        jobs.append(dict(zip(QUEUE_FIELDS, fields, strict=True)))
    return jobs


def conflicts(job: Job, queue: list[dict[str, str]]) -> list[str]:
    requested = {f"gpu:{job.gpu_type}:{n}".lower() for n in job.gpu_options}
    return [
        row["id"]
        for row in queue
        if row["name"] == job.name
        or (
            row["name"] in {"bash", "zsh", "interactive"}
            and row["qos"] == job.qos
            and row["partition"] == job.partition
            and row["gres"].lower() in requested
        )
    ]


def options(job: Job, plan: dict, directory: Path) -> list[str]:
    suffix = "%A_%a" if job.items > 1 else "%j"
    args = [
        "--parsable",
        f"--job-name={job.name}",
        f"--partition={job.partition}",
        f"--account={job.account}",
        f"--qos={job.qos}",
        "--nodes=1",
        "--ntasks=1",
        f"--cpus-per-task={plan['cpus']}",
        f"--time={job.minutes}",
        f"--gres=gpu:{job.gpu_type}:{plan['gpus']}",
        f"--chdir={job.task.parent}",
        f"--output={directory}/{suffix}.out",
        f"--error={directory}/{suffix}.err",
        "--open-mode=append",
        "--requeue" if job.preemptible else "--no-requeue",
    ]
    if job.memory_mib is not None:
        args.append(f"--mem={job.memory_mib}M")
    if job.items > 1:
        args.append(f"--array=0-{job.items - 1}%{job.parallel}")
    return args
