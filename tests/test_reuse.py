"""Simulate both interactive sessions without a GPU, SSH, tmux server or scheduler."""

import json
import os
import pwd
import socket
import tempfile
import time
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from slurm_gpu_dispatch import agent, attach, registry, reuse, scheduler, slurm
from slurm_gpu_dispatch.config import Job

ROOT = Path(__file__).resolve().parents[1]


class ReuseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}, clear=True))
        self.task = self.home / "task file.sh"
        self.task.write_text('printf "%s %s %s\\n" "$SLURM_JOB_ID" "$DISPATCH_GPUS" "$1"\n')
        self.data = json.loads((ROOT / "examples/fixed.json").read_text())
        self.data.pop("memory_mib")
        self.data.update(
            run_id="demo",
            allocation_id="91",
            allocation_submitted="2026-01-01T00:00:00",
            minutes=2,
            task=str(self.task),
            args=["two words"],
        )
        self.job = Job.parse(self.data)
        self.node = socket.gethostname().split(".")[0]
        self.line = (
            f"JobId=91 UserId=user({os.getuid()}) Partition=gpu QOS=normal Account=research "
            "BatchFlag=0 Command=bash NumNodes=1 NumCPUs=72 TresPerNode=gpu:a6000:6 "
            "SubmitTime=2026-01-01T00:00:00 AllocNode:Sid=login:123 "
            f"JobState=RUNNING EndTime={datetime.fromtimestamp(time.time() + 600).isoformat()} NodeList={self.node}"
        )
        self.calls = []
        self.enterContext(patch.object(slurm, "query", side_effect=self.fake))
        self.env = {"SLURM_JOB_ID": "91", "CUDA_VISIBLE_DEVICES": "0,1,2,3,4,5"}

    def fake(self, cmd, *args):
        self.calls.append((cmd, *args))
        if cmd == "scontrol" and args[1] == "config":
            return "ClusterName = demo\n"
        if cmd == "scontrol" and args[1] == "job":
            return self.line
        if cmd == "squeue":
            return "91|RUNNING|normal|gpu:a6000:6|gpu|None|bash\n"
        if cmd == "nvidia-smi":
            if args[0] == "-i":
                return ""
            return "\n".join(f"{i}, GPU-{i}" for i in range(6))
        raise AssertionError(f"Unexpected command {cmd}")

    def enqueue(self, job=None):
        job = job or self.job
        return scheduler.execute("submit", job, confirm=job.run_id)

    def test_preview_cannot_submit(self):
        plan, code = scheduler.execute("plan", self.job)
        self.assertEqual(code, 0)
        self.assertFalse(plan["new_allocation"])
        self.assertNotIn("sbatch_options", plan)
        self.assertEqual(self.calls, [])
        with self.assertRaises(ValueError):
            scheduler.execute("submit", self.job, confirm="wrong")
        with self.assertRaises(ValueError):
            registry.submit(self.job, {}, registry.directory(self.job))

    def test_validation(self):
        for values in (
            {"allocation_id": "-1"},
            {"allocation_submitted": None},
            {"gpu_options": [4, 6]},
            {"items": 2},
            {"preemptible": True, "resumable": True},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                Job.parse({**self.data, **values})

    def test_identity(self):
        for key, val in (
            ("JobId=91", "JobId=99"),
            ("Command=bash", "Command=other"),
            ("BatchFlag=0", "BatchFlag=1"),
            ("2026-01-01", "2025-01-01"),
            ("gpu:a6000:6", "gpu:a6000:4"),
            ("Account=research", "Account=other"),
            ("NumCPUs=72", "NumCPUs=1"),
            (f"user({os.getuid()})", "user(999999999)"),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                reuse.parse_parent(self.job, self.line.replace(key, val))

    def test_pending_to_active(self):
        old = self.line
        self.line = self.line.replace("RUNNING", "PENDING").replace("NumNodes=1 ", "NumNodes=1-1 ")
        plan, code = self.enqueue()
        self.assertEqual((plan["state"], code), ("WAITING_ALLOCATION", 0))
        self.assertEqual(self.enqueue()[1], 4)
        self.line = old
        self.task.write_text("exit 99\n")
        with patch.dict(os.environ, self.env):
            self.assertEqual(agent.tick(self.job), "IDLE")
            self.assertEqual(agent.tick(self.job), "IDLE")
        result, code = scheduler.execute("status", self.job)
        self.assertEqual((result["state"], code, result["exit_code"]), ("COMPLETED", 0, 0))
        self.assertEqual(
            (registry.directory(self.job) / "reuse.out").read_text(), "91 6 two words\n"
        )
        self.assertEqual(reuse.pending(self.job), [])

    def test_shared_ledger_blocks_duplicate(self):
        self.enqueue()
        ordinary = replace(self.job, allocation_id=None, allocation_submitted=None)
        self.assertTrue(registry.directory(ordinary).exists())
        self.assertEqual(scheduler.execute("submit", ordinary, confirm=ordinary.run_id)[1], 4)

    def test_fifo_and_pause(self):
        self.enqueue()
        second = replace(self.job, run_id="second")
        self.enqueue(second)
        self.assertEqual(reuse.inspect(self.job, paused=True)["queued"], ["demo", "second"])
        self.assertEqual(agent.tick(self.job), "PAUSED")
        reuse.inspect(self.job, paused=False)
        with patch.dict(os.environ, self.env):
            agent.tick(self.job)
        self.assertEqual(reuse.inspect(self.job)["queued"], ["second"])

    def test_busy_gpu_defers(self):
        self.enqueue()
        with patch.dict(os.environ, self.env), patch.object(agent, "busy", return_value=True):
            self.assertEqual(agent.tick(self.job), "GPU_BUSY")
        self.assertEqual(len(reuse.pending(self.job)), 1)

    def test_node_and_allocation_checks(self):
        allocation = reuse.parent(self.job)
        for override in (
            {"SLURM_JOB_ID": "92"},
            {"CUDA_VISIBLE_DEVICES": "0,1"},
            {"SLURM_CLUSTER_NAME": "wrong"},
        ):
            with patch.dict(os.environ, {**self.env, **override}), self.assertRaises(ValueError):
                agent.verify(self.job, allocation)

    def test_short_or_ended_allocation(self):
        self.assertEqual(self.enqueue(replace(self.job, minutes=999))[1], 4)
        self.line = self.line.replace("RUNNING", "COMPLETED")
        self.assertEqual(self.enqueue()[1], 4)
        self.assertFalse(registry.directory(self.job).exists())

    def test_remaining_runtime_rechecked(self):
        self.enqueue()
        agent.run_one(self.job, reuse.pending(self.job)[0], {"end": time.time() + 5})
        self.assertEqual(scheduler.execute("status", self.job)[0]["state"], "INSUFFICIENT_TIME")

    def test_inactive_agent_does_not_poll_slurm(self):
        self.assertEqual(agent.tick(self.job), "IDLE")
        self.assertFalse(self.calls)

    def test_wait_does_not_type_before_allocation(self):
        self.line = self.line.replace("RUNNING", "PENDING")
        with self.assertRaises(ValueError):
            attach.connect(self.job, "demo", "gpu6", "91", wait=False)
        self.assertNotIn("tmux", [c[0] for c in self.calls])

    def test_only_empty_detached_shell(self):
        name = pwd.getpwuid(os.getuid()).pw_name
        line = f"{name}@host:~$"
        info = f"%9|123|srun|0|0|0|0|{len(line) + 1}|10"
        for row, content, expected in [
            (info, line, "%9"),
            (info, line + " ls", None),
            (info.replace("srun|0", "srun|1"), line, None),
            (info, "output", None),
        ]:
            with patch.object(slurm, "query", side_effect=[row, content]):
                self.assertEqual(
                    attach.idle_pane("shell", {"sid": "123", "node": "host"}), expected
                )
