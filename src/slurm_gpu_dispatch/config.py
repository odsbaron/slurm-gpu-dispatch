"""Validation shared by templates, offline simulations and live requests."""

import json
import math
import re
from dataclasses import dataclass, fields
from pathlib import Path

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}")
MAX_INT = 2**31 - 1


def count(value: object, field: str, *, minimum: int = 0, maximum: int = 9_999_999_999) -> int:
    """Parse decimal Slurm fields and JSON counts, excluding booleans and fractions."""
    if isinstance(value, str) and re.fullmatch(r"0|[1-9][0-9]{0,9}", value):
        value = int(value)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"Invalid {field}")
    return value


def identifier(value: object, name: str) -> str:
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError(f"Invalid {name}")
    return value


def argument(value: object) -> str:
    if (
        type(value) not in (str, int, float)
        or isinstance(value, float)
        and not math.isfinite(value)
    ):
        raise ValueError("Invalid args")
    if "\x00" in str(value):
        raise ValueError("Invalid args")
    return str(value)


@dataclass(frozen=True, slots=True)
class Job:
    run_id: str
    cluster: str
    partition: str
    account: str
    qos: str
    gpu_type: str
    gpu_options: tuple[int, ...]
    cpus_per_gpu: int
    minutes: int
    task: Path
    preemptible: bool
    resumable: bool
    memory_mib: int | None = None
    args: tuple[str, ...] = ()
    items: int = 1
    parallel: int = 1
    allocation_id: str | None = None
    allocation_submitted: str | None = None

    @property
    def scope(self) -> str:
        return "/".join((self.cluster, self.partition, self.account, self.qos, self.gpu_type))

    @property
    def name(self) -> str:
        return f"gd-{self.run_id}"

    @classmethod
    def load(cls, file: Path) -> "Job":
        return cls.parse(json.loads(file.read_text(encoding="utf-8")))

    @classmethod
    def parse(cls, data: object) -> "Job":
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object")
        extra = data.keys() - {f.name for f in fields(cls)}
        if extra:
            raise ValueError(f"Unknown option {min(extra)}")
        names = {
            key: identifier(data.get(key), key)
            for key in ("run_id", "cluster", "partition", "account", "qos", "gpu_type")
        }
        task = data.get("task")
        if not isinstance(task, str) or not re.fullmatch(r"/[^\x00\r\n]+", task):
            raise ValueError("task must be an absolute path to a Bash file")
        args = data.get("args", [])
        if args is None:
            args = []
        if not isinstance(args, list):
            raise ValueError("Invalid args")
        sizes = data.get("gpu_options")
        if not isinstance(sizes, list) or not sizes:
            raise ValueError("gpu_options must be a non-empty array")
        cpus = count(data.get("cpus_per_gpu"), "cpus_per_gpu", minimum=1, maximum=MAX_INT)
        widths = tuple(count(n, "GPU shape", minimum=1, maximum=MAX_INT // cpus) for n in sizes)
        if len(set(widths)) != len(widths):
            raise ValueError("Duplicate GPU shape")
        items = count(data.get("items", 1), "items", minimum=1, maximum=MAX_INT)
        parallel = count(data.get("parallel", 1), "parallel", minimum=1, maximum=items)
        memory = (
            count(data["memory_mib"], "memory_mib", minimum=1) if "memory_mib" in data else None
        )
        for flag in ("preemptible", "resumable"):
            if type(data.get(flag)) is not bool:
                raise ValueError(f"{flag} must be true or false")
        if data["preemptible"] and not data["resumable"]:
            raise ValueError("Preemptible mode requires a restart-safe task")
        parent = data.get("allocation_id")
        submitted = data.get("allocation_submitted")
        if "allocation_id" in data or "allocation_submitted" in data:
            if not isinstance(parent, str) or not re.fullmatch("[1-9][0-9]{0,9}", parent):
                raise ValueError("Invalid allocation_id")
            if not isinstance(submitted, str) or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}", submitted
            ):
                raise ValueError("Missing or invalid allocation_submitted")
            if len(widths) != 1 or items != 1 or data["preemptible"]:
                raise ValueError("Reuse requires one fixed-width, non-array, non-preemptible task")
        return cls(
            **names,
            allocation_id=parent,
            allocation_submitted=submitted,
            task=Path(task),
            args=tuple(map(argument, args)),
            gpu_options=widths,
            cpus_per_gpu=cpus,
            items=items,
            parallel=parallel,
            memory_mib=memory,
            minutes=count(data.get("minutes"), "minutes", minimum=1, maximum=MAX_INT),
            preemptible=data["preemptible"],
            resumable=data["resumable"],
        )
