"""Plan GPU jobs, check capacity and submit a single request to Slurm."""

import argparse
import json
import os
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

from . import agent, attach, deploy, profiles, reuse, scheduler
from .config import Job


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="gpu-dispatch", description=__doc__, allow_abbrev=False)
    root.add_argument("--version", action="version", version=version("slurm-gpu-dispatch"))
    sub = root.add_subparsers(dest="action", required=True)
    doctor = sub.add_parser("doctor", help="Check installed files and dependencies")
    doctor.add_argument("--slurm", action="store_true")
    sub.add_parser("profiles", help="List private profiles")
    install = sub.add_parser("deploy", help="Deploy this Git checkout to a Linux SSH alias")
    install.add_argument("host", help="SSH alias from your existing OpenSSH configuration")
    make = sub.add_parser(
        "prepare", help="Create a private run from a template", allow_abbrev=False
    )
    make.add_argument("profile")
    make.add_argument("--task", required=True, type=Path)
    make.add_argument("--run-id", required=True)
    make.add_argument("--minutes", type=int)
    pools = sub.add_parser("pool", help="Inspect or pause a bound allocation", allow_abbrev=False)
    pools.add_argument("profile")
    toggles = pools.add_mutually_exclusive_group()
    toggles.add_argument("--pause", action="store_true")
    toggles.add_argument("--resume", action="store_true")
    serve = sub.add_parser("serve", help="Consume tasks inside this profile's allocation")
    serve.add_argument("profile")
    connect = sub.add_parser(
        "connect", help="Start one worker at an idle detached tmux prompt", allow_abbrev=False
    )
    connect.add_argument("profile")
    connect.add_argument("--session", required=True)
    connect.add_argument("--confirm", required=True)
    connect.add_argument("--wait", action="store_true")
    actions = {
        "plan": "Preview a request offline",
        "replay": "Replay a JSONL history offline",
        "observe": "Read one capacity snapshot",
        "check": "Check the live queue, resources and prerequisites",
        "submit": "Submit one confirmed run",
        "status": "Inspect the queue and launch records",
    }
    for action, help_text in actions.items():
        cmd = sub.add_parser(action, help=help_text, allow_abbrev=False)
        cmd.add_argument("profile", help="private profile name or path to JSON")
        if action == "plan":
            cmd.add_argument("--sample", type=Path)
        elif action == "replay":
            cmd.add_argument("--history", type=Path, required=True)
        elif action == "submit":
            cmd.add_argument("--confirm", required=True)
    return root


def dispatch(args: argparse.Namespace) -> int:
    if args.action == "doctor":
        result = scheduler.doctor(require_slurm=args.slurm)
        print(json.dumps(result))
        return 0 if result["ok"] else 1
    if args.action == "deploy":
        return deploy.deploy(args.host)
    if args.action == "profiles":
        print(json.dumps(profiles.available()))
        return 0
    if args.action == "prepare":
        path = profiles.prepare(args.profile, args.run_id, args.task, args.minutes)
        print(json.dumps({"profile": args.run_id, "file": str(path), "submitted": False}))
        return 0
    if args.action in {"pool", "serve", "connect"}:
        job = Job.load(profiles.resolve(args.profile))
        if args.action == "serve":
            return agent.serve(job)
        if args.action == "connect":
            result = attach.connect(job, args.profile, args.session, args.confirm, wait=args.wait)
        else:
            result = reuse.inspect(
                job, paused=True if args.pause else False if args.resume else None
            )
        print(json.dumps(result, sort_keys=True))
        return 0
    result, code = scheduler.execute(
        args.action,
        Job.load(profiles.resolve(args.profile)),
        sample=getattr(args, "sample", None),
        history=getattr(args, "history", None),
        confirm=getattr(args, "confirm", None),
    )
    print(json.dumps(result, sort_keys=True))
    return code


def main() -> int:
    os.umask(0o077)
    try:
        return dispatch(parser().parse_args())
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"gpu-dispatch: {exc}", file=sys.stderr)
        return 1
