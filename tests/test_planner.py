"""Placement, config and Slurm parsing without any scheduler clients."""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from slurm_gpu_dispatch import planner, scheduler, slurm
from slurm_gpu_dispatch.config import Job

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
NODE = (
    "NodeName=n1 CPUAlloc=16 CPUTot=128 RealMemory=196608 AllocMem=65536 "
    "Gres=gpu:A6000:8(S:0-1) GresUsed=gpu:A6000:1(IDX:3) State=MIXED Partitions=other,gpu"
)
QOS = """QOS=regular(3)
    GrpTRES=gres/gpu:a6000=90(1)
QOS=normal(4)
    GrpTRES=cpu=N(5),gres/gpu=20(14),gres/gpu:A6000=10(8)
QOS=other(5)
    GrpTRES=gres/gpu:a6000=20(20)
"""


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.raw = json.loads((EXAMPLES / "adaptive.json").read_text())

    def test_templates(self):
        for name in ("fixed", "adaptive", "restartable", "array"):
            with self.subTest(name=name):
                self.assertIsInstance(Job.load(EXAMPLES / f"{name}.json"), Job)

    def test_reject_bad_fields(self):
        for key, value in [
            ("run_id", "../bad"),
            ("cluster", "a\nb"),
            ("gpu_type", "a:3"),
            ("typo", 1),
            ("partition", "bad/name"),
            ("qos", False),
            ("account", ""),
            ("task", "relative.sh"),
            ("task", "/tmp/bad\nname"),
            ("args", [{}]),
            ("args", [None]),
            ("args", ["\x00"]),
            ("args", ["x", False]),
            ("args", "text"),
            ("preemptible", True),
            ("resumable", 1),
            ("parallel", 2),
            ("items", 0),
            ("minutes", 0),
            ("minutes", 2**31),
            ("memory_mib", 0),
            ("cpus_per_gpu", True),
            ("gpu_options", [1, 1]),
            ("gpu_options", []),
            ("gpu_options", [0]),
            ("gpu_options", [2**30]),
            ("gpu_options", [1.5]),
            ("gpu_options", [True]),
        ]:
            with self.subTest(field=key, value=value), self.assertRaises(ValueError):
                Job.parse({**self.raw, key: value})

    def test_optional_values_and_numeric_arguments(self):
        for key in ("items", "parallel", "memory_mib"):
            self.raw.pop(key)
        run = Job.parse({**self.raw, "args": [4, "x y", 2.5]})
        self.assertEqual((run.items, run.parallel, run.memory_mib), (1, 1, None))
        self.assertEqual(run.args, ("4", "x y", "2.5"))
        self.assertNotIn("--mem", " ".join(slurm.options(run, planner.choose(run), Path("/dir"))))

    def test_require_object(self):
        with self.assertRaises(ValueError):
            Job.parse([])


class PlacementTests(unittest.TestCase):
    def setUp(self):
        self.job = Job.load(EXAMPLES / "adaptive.json")
        self.sample = slurm.capacity(self.job, NODE, QOS, 100)

    def test_only_matching_available_nodes(self):
        nodes = "\n".join(
            [
                NODE,
                NODE.replace("MIXED", "IDLE+DRAIN"),
                NODE.replace("other,gpu", "other"),
                NODE.replace("A6000", "A100"),
            ]
        )
        s = slurm.capacity(self.job, nodes, QOS, 100)
        self.assertEqual(
            s,
            {
                "epoch": 100,
                "scope": self.job.scope,
                "gpu_room": 2,
                "free": [{"gpu": 7, "cpu": 112, "mem": 131072}],
            },
        )

    def test_ignore_drained_nodes(self):
        self.assertEqual(
            slurm.capacity(self.job, NODE.replace("MIXED", "DOWN"), QOS, 100)["free"], []
        )

    def test_typed_limit(self):
        self.assertEqual(self.sample["gpu_room"], 2)

    def test_total_limit_can_bind(self):
        self.assertEqual(slurm.gpu_room(self.job, QOS.replace("20(14)", "20(19)")), 1)

    def test_overcommitted_quota(self):
        self.assertEqual(slurm.gpu_room(self.job, QOS.replace("10(8)", "10(11)")), 0)

    def test_unknown_and_unlimited(self):
        for qos in ("", "QOS=normal(1)\n GrpTRES=gres/gpu:a6000=N(3)"):
            s = slurm.capacity(self.job, NODE, qos, 100)
            self.assertIsNone(s["gpu_room"])
            self.assertEqual(planner.evaluate(self.job, s)[0]["state"], "UNKNOWN_QUOTA")
            self.assertEqual(planner.choose(self.job, s)["gpus"], 6)

    def test_invalid_inventory(self):
        for data in (
            "NodeName=no-gpus",
            NODE.replace("GresUsed", "Other"),
            NODE.replace(":1(IDX", ":9(IDX"),
            NODE.replace("CPUAlloc=16", "CPUAlloc=200"),
            NODE.replace("AllocMem=65536", "AllocMem=900000"),
        ):
            with self.subTest(data=data), self.assertRaises(ValueError):
                slurm.capacity(self.job, data, QOS, 100)

    def test_fixed_never_shrinks(self):
        result = planner.choose(Job.load(EXAMPLES / "fixed.json"), self.sample)
        self.assertEqual((result["decision"], result["gpus"]), ("FIXED", 6))

    def test_preference_order(self):
        for options, expected in [((6, 4, 2, 1), 2), ((6, 1, 2), 1), ((5, 3), 5)]:
            result = planner.choose(replace(self.job, gpu_options=options), self.sample)
            self.assertEqual(result["gpus"], expected)
            self.assertEqual(result["cpus"], 12 * expected)

    def test_no_fit_or_no_measurement(self):
        for sample in (None, {**self.sample, "gpu_room": 0}):
            self.assertEqual(planner.choose(self.job, sample)["decision"], "QUEUE_PREFERRED")

    def test_no_pooling_across_nodes(self):
        self.sample.update(
            gpu_room=8,
            free=[{"gpu": 4, "cpu": 64, "mem": 131072}, {"gpu": 2, "cpu": 64, "mem": 131072}],
        )
        self.assertEqual(planner.choose(self.job, self.sample)["gpus"], 4)

    def test_cpu_shortfall(self):
        self.sample["gpu_room"] = 8
        self.sample["free"][0]["cpu"] = 47
        self.assertEqual(planner.choose(self.job, self.sample)["gpus"], 2)

    def test_memory_shortfall(self):
        self.sample["free"][0]["mem"] = 65535
        self.assertEqual(planner.evaluate(self.job, self.sample)[-1]["state"], "NODE")

    def test_array_options(self):
        job = Job.load(EXAMPLES / "array.json")
        plan = scheduler.plan(job, Path("/ledger"))
        self.assertEqual(plan["peak_gpus"], 3)
        self.assertIn("--array=0-23%3", plan["sbatch_options"])
        self.assertIn("--output=/ledger/%A_%a.out", plan["sbatch_options"])
        self.assertIn("--no-requeue", plan["sbatch_options"])

    def test_requeue_opt_in(self):
        job = Job.load(EXAMPLES / "restartable.json")
        self.assertIn("--requeue", scheduler.plan(job, Path("/ledger"))["sbatch_options"])

    def test_bad_snapshot(self):
        for invalid in (
            {"scope": "wrong"},
            {"epoch": True},
            {"gpu_room": -1},
            {"free": [{}]},
            {"free": [None]},
            {"free": "invalid"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                planner.evaluate(self.job, {**self.sample, **invalid})

    def test_history_counts(self):
        result = planner.replay(self.job, EXAMPLES / "history.jsonl")
        self.assertEqual(result["samples"], 4)
        self.assertEqual(result["per_shape"]["2"], {"FIT": 2, "QUOTA": 1, "UNKNOWN_QUOTA": 1})

    def test_replay_rejects_partial_or_duplicate_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history"
            sample = json.dumps(self.sample) + "\n"
            for bad in (" ", sample + sample, sample + "not json", sample + "null"):
                path.write_text(bad)
                with self.assertRaises(ValueError):
                    planner.replay(self.job, path)

    def test_stale_after_queue_lookup(self):
        with (
            patch.object(slurm, "guard"),
            patch.object(slurm, "observe", return_value=self.sample),
            patch.object(slurm, "my_queue", return_value=[]),
            patch("slurm_gpu_dispatch.scheduler.time.time", return_value=161),
            self.assertRaisesRegex(ValueError, "Stale"),
        ):
            scheduler.execute("check", self.job)

    def test_fixed_submit_does_not_require_qos_read_permission(self):
        job = Job.load(EXAMPLES / "fixed.json")
        with (
            patch.object(slurm, "guard"),
            patch.object(slurm, "observe") as observe,
            patch.object(slurm, "my_queue", return_value=[]),
            patch("slurm_gpu_dispatch.registry.readable", return_value=True),
            patch("slurm_gpu_dispatch.registry.worker_ready", return_value=True),
            patch("slurm_gpu_dispatch.registry.directory", return_value=Path("/mock-ledger/run")),
            patch("slurm_gpu_dispatch.scheduler.os.path.lexists", return_value=False),
            patch("slurm_gpu_dispatch.registry.submit") as submit,
        ):
            scheduler.execute("submit", job, confirm=job.run_id)
            observe.assert_not_called()
            submit.assert_called_once()
