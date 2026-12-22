"""Optional one-shot bootstrap for a detached, idle, user-owned tmux srun shell."""

import fcntl
import os
import pwd
import re
import shlex
import time
from pathlib import Path

from . import reuse, slurm
from .config import Job, identifier


def idle_pane(session: str, allocation: dict) -> str | None:
    spec = "#{pane_id}|#{pane_pid}|#{pane_current_command}|#{session_attached}|#{pane_dead}|#{pane_in_mode}|#{alternate_on}|#{cursor_x}|#{cursor_y}"
    row = slurm.query("tmux", "display-message", "-p", "-t", f"{session}:0.0", spec).strip()
    pane, pid, command, attached, dead, mode, alternate, x, y = row.split("|")
    if pid != allocation["sid"] or command != "srun" or not re.fullmatch(r"%[0-9]+", pane):
        raise ValueError("Pane is not the original srun session")
    if (attached, dead, mode, alternate) != ("0", "0", "0", "0"):
        return None
    line = slurm.query("tmux", "capture-pane", "-p", "-t", pane, "-S", y, "-E", y).rstrip("\n")
    user = pwd.getpwuid(os.getuid()).pw_name
    prefix = re.escape(f"{user}@{allocation['node']}:")
    if not re.search(prefix + r"[^$#\r\n]*\$$", line) or int(x) != len(line) + 1:
        return None
    return pane


def connect(job: Job, profile: str, session: str, confirm: str, *, wait: bool) -> dict:
    identifier(profile, "profile")
    identifier(session, "session")
    if not job.allocation_id or confirm != job.allocation_id:
        raise ValueError("Confirm the exact allocation_id")
    slurm.guard(job)
    path = reuse.ensure_pool(job)
    with (path / "connect.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            return _start(job, profile, session, confirm, wait, path)
        finally:
            (path / "watcher.json").unlink(missing_ok=True)


def _start(job: Job, profile: str, session: str, confirm: str, wait: bool, path: Path) -> dict:
    failures = 0
    while True:
        try:
            allocation = reuse.parent(job)
            failures = 0
        except RuntimeError:
            failures += 1
            if not wait or failures >= 5:
                raise
            time.sleep(30)
            continue
        if allocation["state"] not in {"PENDING", "RUNNING"}:
            raise ValueError("Parent allocation is no longer usable")
        info = reuse.read_json(path / "agent.json")
        if info and time.time() - info["time"] < 75 and info["state"] != "EXPIRED":
            return info
        if allocation["state"] == "RUNNING":
            pane = idle_pane(session, allocation)
            if pane:
                time.sleep(0.5)
                if idle_pane(session, allocation) == pane:
                    break
        if not wait:
            raise ValueError("Wait for an idle detached shell in a running allocation")
        reuse.write_json(
            path / "watcher.json",
            {
                "state": "WAITING_ALLOCATION"
                if allocation["state"] == "PENDING"
                else "WAITING_FOR_PROMPT",
                "session": session,
                "time": int(time.time()),
            },
        )
        time.sleep(30)
    # No task data is ever entered into a terminal. Use only the installed login entry point.
    entry = Path.home() / ".local/bin/gpu-dispatch"
    if not entry.is_file():
        raise ValueError("Missing deployed command")
    start = shlex.join(["nohup", str(entry), "serve", profile])
    command = (
        f' if [ "$SLURM_JOB_ID" = {confirm} ]; then {start} </dev/null '
        f">>{shlex.quote(str(path / 'agent.log'))} 2>&1 & fi"
    )
    slurm.query(
        "tmux", "send-keys", "-t", pane, "-l", command, ";", "send-keys", "-t", pane, "Enter"
    )
    return {"state": "BOOTSTRAP_SENT", "job_id": confirm, "log": str(path / "agent.log")}
