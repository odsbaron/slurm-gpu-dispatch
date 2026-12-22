"""Read private templates and publish validated profiles without overwriting runs."""

import json
import os
import tempfile
from pathlib import Path

from .config import NAME, Job


def directory() -> Path:
    return Path.home() / ".config" / "slurm-gpu-dispatch"


def available() -> list[str]:
    return sorted(p.stem for p in directory().glob("*.json") if p.is_file())


def resolve(value: str) -> Path:
    if "/" in value or value.endswith(".json"):
        return Path(value).expanduser().resolve(strict=True)
    if not NAME.fullmatch(value):
        raise ValueError("Use a profile name or an explicit configuration path")
    return (directory() / f"{value}.json").resolve(strict=True)


def prepare(template: str, run_id: str, task: Path, minutes: int | None = None) -> Path:
    if not NAME.fullmatch(run_id) or run_id.endswith(".json"):
        raise ValueError("Invalid run ID for a named profile")
    task = task.expanduser().resolve(strict=True)
    if not task.is_file() or not os.access(task, os.R_OK):
        raise ValueError("The task must be a readable Bash file")
    cfg = json.loads(resolve(template).read_text(encoding="utf-8"))
    if not isinstance(cfg, dict):
        raise ValueError("Expected a JSON object")
    cfg.update(run_id=run_id, task=str(task))
    if minutes is not None:
        cfg["minutes"] = minutes
    Job.parse(cfg)
    base = directory()
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    if base.is_symlink() or base.stat().st_uid != os.getuid() or base.stat().st_mode & 0o077:
        raise ValueError("Profile directory must be private and owned by the caller")
    target = base / f"{run_id}.json"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=base) as tmp:
        json.dump(cfg, tmp, indent=2, ensure_ascii=False)
        tmp.write("\n")
        tmp.flush()
        # A hard link publishes the validated file atomically and never replaces another run.
        os.link(tmp.name, target)
    return target
