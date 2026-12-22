"""Plan GPU jobs, check capacity and submit a single request to Slurm."""

import argparse
import json
import os
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

from . import backend, deploy, profiles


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
            cmd.add_argument("--sample")
        elif action == "replay":
            cmd.add_argument("--history", required=True)
        elif action == "submit":
            cmd.add_argument("--confirm", required=True)
    return root


def dispatch(args: argparse.Namespace) -> int:
    if args.action == "doctor":
        result = backend.doctor(require_slurm=args.slurm)
        print(json.dumps(result))
        return 0 if result["ok"] else 1
    if args.action == "deploy":
        return deploy.deploy(args.host)
    if args.action == "profiles":
        print(json.dumps(profiles.available()))
        return 0
    if args.action == "prepare":
        path = profiles.prepare(args.profile, args.run_id, args.task)
        print(json.dumps({"profile": args.run_id, "file": str(path), "submitted": False}))
        return 0
    options = []
    for key in ("sample", "history", "confirm"):
        value = getattr(args, key, None)
        if value is not None:
            options.extend(["--" + key, value])
    backend.execute(args.action, profiles.resolve(args.profile), options)


def main() -> int:
    os.umask(0o077)
    try:
        return dispatch(parser().parse_args())
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"gpu-dispatch: {exc}", file=sys.stderr)
        return 1
