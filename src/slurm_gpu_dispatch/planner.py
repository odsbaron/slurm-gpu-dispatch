"""Pure single-node placement estimates and chronological replay."""

import json
from collections import Counter
from pathlib import Path

from .config import Job, count


def evaluate(job: Job, sample: dict) -> list[dict]:
    if not isinstance(sample, dict) or sample.get("scope") != job.scope:
        raise ValueError("Snapshot profile mismatch")
    count(sample.get("epoch"), "epoch")
    if not isinstance(sample.get("free"), list) or "gpu_room" not in sample:
        raise ValueError("Bad snapshot")
    room = sample["gpu_room"]
    if room is not None:
        room = count(room, "gpu_room")
    nodes = []
    for row in sample["free"]:
        if not isinstance(row, dict):
            raise ValueError("Invalid node snapshot")
        nodes.append(tuple(count(row.get(k), k) for k in ("gpu", "cpu", "mem")))

    results = []
    for width in job.gpu_options:
        cpus = width * job.cpus_per_gpu
        eligible = sum(
            gpu >= width and cpu >= cpus and mem >= (job.memory_mib or 0) for gpu, cpu, mem in nodes
        )
        if not eligible:
            state = "NODE"
        elif room is None:
            state = "UNKNOWN_QUOTA"
        elif room < width:
            state = "QUOTA"
        else:
            state = "FIT"
        results.append({"gpus": width, "cpus": cpus, "nodes": eligible, "state": state})
    return results


def choose(job: Job, sample: dict | None = None) -> dict:
    rows = evaluate(job, sample) if sample is not None else []
    match = next((row["gpus"] for row in rows if row["state"] == "FIT"), None)
    width = match or job.gpu_options[0]
    decision = "FIRST_FIT" if match else "QUEUE_PREFERRED"
    return {
        "run": job.run_id,
        "gpus": width,
        "cpus": width * job.cpus_per_gpu,
        "peak_gpus": width * job.parallel,
        "decision": "FIXED" if len(job.gpu_options) == 1 else decision,
        "candidates": rows,
    }


def replay(job: Job, history: Path) -> dict:
    counts = {str(size): Counter() for size in job.gpu_options}
    last, samples = -1, 0
    with history.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                sample = json.loads(line)
                rows = evaluate(job, sample)
                epoch = int(sample["epoch"])
                if epoch <= last:
                    raise ValueError("History must be strictly chronological")
            except ValueError as exc:
                raise ValueError(f"History line {number}: {exc}") from exc
            last = epoch
            samples += 1
            for row in rows:
                counts[str(row["gpus"])][row["state"]] += 1
    if not samples:
        raise ValueError("Empty history")
    return {"samples": samples, "per_shape": counts}
