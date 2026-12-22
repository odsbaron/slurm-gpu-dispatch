import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from slurm_gpu_dispatch import deploy, slurm

ROOT = Path(__file__).resolve().parents[1]


class FrontendTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.task = self.home / "test task.sh"
        self.task.write_text("exit 0\n")
        self.path = self.home / ".config/slurm-gpu-dispatch"
        self.path.mkdir(parents=True, mode=0o700)
        sample = ROOT / "examples/adaptive.json"
        (self.path / "shape.json").write_bytes(sample.read_bytes())

    def call(self, *args, ok=True):
        # Called inside the same uv-managed interpreter. No scheduler clients on PATH.
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}
        p = subprocess.run(
            [sys.executable, "-I", "-B", "-m", "slurm_gpu_dispatch", *args],
            env=env,
            capture_output=True,
            text=True,
        )
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)
        self.assertNotEqual(p.returncode, 0)
        return p.stderr

    def test_doctor(self):
        self.assertTrue(self.call("doctor")["ok"])

    def test_profile_plan(self):
        self.assertEqual(self.call("profiles"), ["shape"])
        p = self.call("plan", "shape", "--sample", ROOT / "examples/sample.json")
        self.assertEqual((p["mode"], p["gpus"]), ("OFFLINE", 2))
        self.assertFalse((self.home / ".local/state").exists())

    def test_quickstart_reuses_original_allocation(self):
        template = ROOT / "examples/reuse.json"
        (self.path / "gpu4.json").write_bytes(template.read_bytes())
        plan = self.call("plan", template)
        self.assertEqual((plan["mode"], plan["gpus"]), ("REUSE", 4))
        self.assertIs(plan["new_allocation"], False)
        result = self.call(
            "prepare", "gpu4", "--run-id", "train-001", "--task", self.task, "--minutes", "120"
        )
        self.assertIs(result["submitted"], False)
        prepared = self.call("plan", "train-001")
        self.assertEqual(prepared, {**plan, "run": "train-001", "minutes": 120})
        self.assertFalse((self.home / ".local/state").exists())

    def test_prepare_is_private_and_exclusive(self):
        args = ["prepare", "shape", "--task", self.task, "--run-id", "new"]
        self.assertFalse(self.call(*args)["submitted"])
        cfg = self.path / "new.json"
        self.assertEqual(cfg.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(cfg.read_text())["task"], str(self.task.resolve()))
        self.assertEqual(self.call("plan", "new")["run"], "new")
        self.call(*args, ok=False)
        self.assertEqual(self.call("profiles"), ["new", "shape"])

    def test_no_escape(self):
        self.call("prepare", "shape", "--task", self.task, "--run-id", "../out", ok=False)
        self.assertFalse((self.path.parent / "out.json").exists())

    def test_reject_missing_launcher(self):
        self.call("prepare", "shape", "--task", self.home / "missing", "--run-id", "x", ok=False)
        self.assertFalse((self.path / "x.json").exists())

    def test_no_submit_without_explicit_confirmation(self):
        self.assertIn("--confirm", self.call("submit", "shape", ok=False))
        self.assertIn("exact run_id", self.call("submit", "shape", "--confirm", "bad", ok=False))

    def test_dont_export_frontend_environment(self):
        with patch.dict(os.environ, {"VIRTUAL_ENV": sys.prefix, "PATH": f"{sys.prefix}/bin:/bin"}):
            env = slurm.clean_env()
            self.assertNotIn("VIRTUAL_ENV", env)
            self.assertEqual(env["PATH"], "/bin")

    def test_invalid_destination(self):
        with self.assertRaises(ValueError):
            deploy.deploy("host; command")

    def test_deployment_allowlist(self):
        self.assertIn("uv.lock", deploy.RUNTIME)
        self.assertIn("src/slurm_gpu_dispatch/runtime/worker.sbatch", deploy.RUNTIME)
        self.assertNotIn(".venv", deploy.RUNTIME)
        with (
            patch.object(deploy, "checkout", return_value=ROOT),
            patch.object(deploy, "git", side_effect=[b"1" * 40, b"changed"]),
        ):
            with self.assertRaises(ValueError):
                deploy.deploy("demo")


if __name__ == "__main__":
    unittest.main()
