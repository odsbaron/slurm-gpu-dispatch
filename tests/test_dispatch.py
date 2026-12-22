"""Exercise the shipped CLI and the actual worker with isolated Slurm substitutes."""

import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from slurm_gpu_dispatch import registry, slurm
from slurm_gpu_dispatch.config import Job

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
CLI = [sys.executable, "-I", "-B", "-m", "slurm_gpu_dispatch"]
LITERAL = 'x y $(touch should-not-expand) "ok" 中文'
SCONTROL = r"""
case "$2" in
    config) printf 'ClusterName = demo\nMaxArraySize = 100\n' ;;
    nodes) echo 'Gres=gpu:a6000:8 GresUsed=gpu:a6000:2 State=MIXED CPUAlloc=8 CPUTot=128 AllocMem=0 RealMemory=200000 Partitions=gpu' ;;
    assoc_mgr) printf 'QOS=normal(1)\n GrpTRES=gres/gpu:a6000=8(6)\n' ;;
    *) exit 1 ;;
esac
"""
SQUEUE = r"""
[[ -z "$QUEUE_ERROR" ]] || exit 7
printf '%s' "$QUEUE"
"""
SBATCH = r"""
printf 'call\n' >> "$HOME/count"
printf '%s\0' "$@" > "$HOME/argv"
case "$REPLY" in
    lost) exit 9 ;;
    invalid) echo 'ambiguous' ;;
    empty) exit 0 ;;
    *) echo '800;demo' ;;
esac
"""
TASK = r"""
set -eu
printf '%s\n' "$DISPATCH_RUN_ID" "$DISPATCH_GPUS" "$DISPATCH_SLOT" "$1" > "$DISPATCH_CHECKPOINT_DIR/result"
exit "$2"
"""


class DispatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.clients = self.home / "clients"
        self.clients.mkdir()
        for command, body in {"scontrol": SCONTROL, "squeue": SQUEUE, "sbatch": SBATCH}.items():
            path = self.clients / command
            path.write_text("#!/bin/bash\nset -eu\n" + body)
            path.chmod(0o700)
        # An allowlisted PATH makes a real submission impossible even on a login node.
        self.env = {
            "HOME": str(self.home),
            "PATH": str(self.clients),
            "QUEUE": "",
            "QUEUE_ERROR": "",
            "REPLY": "",
        }
        self.registry = self.home / ".local/state/gpu-dispatch/demo"
        self.root = self.registry / "work"
        self.file = self.home / "job.json"
        self.task = self.home / "project space" / "入口.sh"
        self.task.parent.mkdir()
        self.task.write_text(TASK)
        self.cfg = json.loads((EXAMPLES / "adaptive.json").read_text())
        self.update(task=str(self.task), args=[LITERAL, "0"], run_id="work")

    def update(self, **changes):
        self.cfg.update(changes)
        self.file.write_text(json.dumps(self.cfg))

    def invoke(self, verb, *args):
        return subprocess.run(
            [*CLI, verb, self.file, *args],
            env=self.env,
            capture_output=True,
            text=True,
            cwd=self.home,
            timeout=20,
        )

    def send(self):
        return self.invoke("submit", "--confirm", self.cfg["run_id"])

    def json_result(self, proc, code=0):
        self.assertEqual(proc.returncode, code, proc.stderr)
        return json.loads(proc.stdout)

    def calls(self):
        file = self.home / "count"
        return len(file.read_text().splitlines()) if file.exists() else 0

    def submitted(self):
        result = self.json_result(self.send())
        self.assertEqual(result["job_id"], "800")
        args = (self.home / "argv").read_bytes().decode().split("\0")[:-1]
        self.assertIn("--gres=gpu:a6000:2", args)
        return args[args.index(str(registry.BOOTSTRAP)) :]

    def test_inspection_never_claims(self):
        self.assertEqual(self.json_result(self.invoke("plan"))["mode"], "OFFLINE")
        self.assertEqual(self.json_result(self.invoke("observe"))["gpu_room"], 2)
        plan = self.json_result(self.invoke("check"))
        self.assertEqual((plan["mode"], plan["gpus"]), ("READY_TO_QUEUE", 2))
        self.assertEqual(self.json_result(self.invoke("status"))["state"], "NOT_REGISTERED")
        self.assertFalse(self.registry.exists())
        self.assertEqual(self.calls(), 0)

    def test_reject_live_snapshot_injection(self):
        self.assertNotEqual(
            self.invoke("submit", "--confirm", "work", "--sample", "invalid").returncode, 0
        )
        self.assertEqual(self.calls(), 0)

    def test_all_candidate_sizes_checked(self):
        self.env["QUEUE"] = (
            "80|PENDING|normal|gpu:a6000:6|gpu|Resources|bash\n"
            "81|RUNNING|normal|gpu:A6000:4|gpu|None|zsh\n"
        )
        self.assertEqual(self.json_result(self.send(), 4)["conflicts"], ["80", "81"])
        self.assertEqual(self.calls(), 0)

    def test_same_id_across_pools(self):
        self.env["QUEUE"] = "82|RUNNING|other|gpu:b:1|other|None|gd-work\n"
        self.assertEqual(self.json_result(self.send(), 4)["conflicts"], ["82"])

    def test_wrong_cluster_or_array_size(self):
        for cluster, items in [("different", 1), ("demo", 101)]:
            self.update(cluster=cluster, items=items)
            self.assertNotEqual(self.send().returncode, 0)
        self.assertFalse(self.registry.exists())

    def test_invalid_environment_or_queue_stops_early(self):
        for key in [
            "QUEUE_ERROR",
            "SBATCH_GRES",
            "SCONTROL_JSON",
            "SLURM_CLUSTERS",
            "SLURM_JOB_ID",
            "SQUEUE_FORMAT",
            "QUEUE",
        ]:
            with self.subTest(key=key), patch.dict(self.env, {key: "bad"}):
                self.assertNotEqual(self.send().returncode, 0)
        self.assertFalse(self.registry.exists())
        self.assertEqual(self.calls(), 0)

    def test_unreadable_task_is_blocked(self):
        self.update(task=str(self.home / "missing"))
        self.assertFalse(self.json_result(self.send(), 4)["task_readable"])
        self.assertFalse(self.registry.exists())

    def test_private_claim_and_task_snapshot(self):
        command = self.submitted()
        self.assertEqual(command[-2:], [LITERAL, "0"])
        self.assertEqual((self.root / "task.sh").read_text(), TASK)
        self.assertEqual((self.root / "worker.py").read_bytes(), registry.WORKER.read_bytes())
        self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.root / "jobid").read_text(), "800\n")
        self.assertNotIn(LITERAL, (self.root / "intent.json").read_text())
        self.assertTrue(self.json_result(self.send(), 4)["claimed"])
        self.assertEqual(self.calls(), 1)

    def test_array_status_filters_unrelated_ids(self):
        self.update(items=4, parallel=2)
        self.submitted()
        self.env["QUEUE"] = (
            "800_3|RUNNING|normal|gpu:a6000:2|gpu|None|gd-work\n"
            "800_[0-2]|PENDING|normal|gpu:a6000:2|gpu|Resources|gd-work\n"
            "8001|RUNNING|normal|gpu:a6000:2|gpu|None|gd-work\n"
        )
        info = self.json_result(self.invoke("status"))
        self.assertEqual(info["state"], "IN_QUEUE")
        self.assertEqual([row["id"] for row in info["queue"]], ["800_3", "800_[0-2]"])
        self.env["QUEUE"] = ""
        self.assertEqual(self.json_result(self.invoke("status"))["state"], "LEFT_QUEUE")

    def test_read_existing_v03_ledger_without_worker_copy(self):
        slot = self.root / "slots/0"
        slot.mkdir(parents=True)
        (self.root / "jobid").write_text("801\n")
        record = "EXIT=0 job=801 restart=0 time=2025-01-01T00:00:00Z"
        (slot / "status").write_text(record + "\n")
        report = self.json_result(self.invoke("status"))
        self.assertEqual(report["job_id"], "801")
        self.assertEqual(report["slot_status"], {"0": record})
        self.assertTrue(self.json_result(self.send(), 4)["claimed"])
        self.assertEqual(self.calls(), 0)

    def test_lost_reply_reconciles_with_queue_by_name(self):
        self.env["REPLY"] = "lost"
        self.assertNotEqual(self.send().returncode, 0)
        self.env["QUEUE"] = "800|PENDING|normal|gpu:a6000:2|gpu|Resources|gd-work\n"
        report = self.json_result(self.invoke("status"))
        self.assertEqual(report["state"], "IN_QUEUE")
        self.assertEqual(report["queue"][0]["id"], "800")
        self.assertEqual(self.send().returncode, 4)
        self.assertEqual(self.calls(), 1)

    def test_ambiguous_submission_does_not_repeat(self):
        for mode in ("lost", "invalid", "empty"):
            with self.subTest(response=mode):
                self.update(run_id=mode)
                self.env["REPLY"] = mode
                result = self.send()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Claim retained", result.stderr)
                self.assertNotIn(LITERAL, result.stderr)
                self.assertEqual(self.send().returncode, 4)
                self.assertEqual(self.json_result(self.invoke("status"))["state"], "UNCONFIRMED")
        self.assertEqual(self.calls(), 3)

    def test_timeout_redacts_arguments(self):
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired([LITERAL], 60)):
            with self.assertRaisesRegex(RuntimeError, "timed out") as caught:
                slurm.query("sbatch", LITERAL)
            self.assertNotIn(LITERAL, str(caught.exception))

    def test_concurrent_requests_have_one_winner(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = [f.result() for f in [pool.submit(self.send) for _ in range(6)]]
        self.assertEqual(sum(p.returncode == 0 for p in results), 1)
        self.assertEqual(self.calls(), 1)
        self.assertEqual((self.root / "jobid").read_text(), "800\n")

    def test_exclusive_claim_is_required_even_after_preflight(self):
        job = Job.load(self.file)
        self.root.mkdir(mode=0o700, parents=True)
        self.registry.chmod(0o700)
        with patch.object(slurm, "query") as query, self.assertRaises(FileExistsError):
            registry.submit(job, {}, self.root)
        query.assert_not_called()

    def test_registry_permissions(self):
        self.registry.mkdir(parents=True)
        self.registry.chmod(0o755)
        self.assertIn("Unsafe registry", self.send().stderr)
        self.assertEqual(self.calls(), 0)

    def test_worker_restart_and_literal_arguments(self):
        self.update(items=4)
        cmd = self.submitted()
        self.task.write_text("exit 77\n")
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(self.home),
            "SLURM_JOB_ID": "800",
            "SLURM_ARRAY_TASK_ID": "3",
        }
        # Replay the exact argv captured at the mock sbatch boundary, with a failure first.
        result = subprocess.run([*cmd[:-1], "9"], env=env, cwd=self.home, capture_output=True)
        self.assertEqual(result.returncode, 9, result.stderr)
        slot = self.root / "slots/3"
        self.assertIn("EXIT=9", (slot / "status").read_text())
        checkpoints = slot / "checkpoints"
        self.assertEqual((checkpoints / "result").read_text(), f"work\n2\n3\n{LITERAL}\n")
        self.assertFalse((self.home / "should-not-expand").exists())
        (checkpoints / "old").write_text("progress")
        subprocess.run(cmd, env={**env, "SLURM_RESTART_COUNT": "1"}, cwd=self.home, check=True)
        self.assertEqual((checkpoints / "old").read_text(), "progress")
        info = self.json_result(self.invoke("status"))
        self.assertIn("EXIT=0 job=800 restart=1", info["slot_status"]["3"])
        self.assertEqual(info["state"], "LEFT_QUEUE")

    def test_worker_refuses_invalid_context(self):
        cmd = self.submitted()
        for env in ({}, {"SLURM_JOB_ID": "800", "SLURM_ARRAY_TASK_ID": "../2"}):
            proc = subprocess.run(cmd, env=env, cwd=self.home, capture_output=True)
            self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((self.root / "slots").exists())
