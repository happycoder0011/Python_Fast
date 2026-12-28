import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import run  # noqa: E402
import score  # noqa: E402


class HarnessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.directory = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def invoke(self, experiment, *extra):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "run.py"), str(experiment),
             "--output-dir", str(self.directory / "results"), *extra],
            cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )

    def write_experiment(self, data):
        path = self.directory / "test.json"
        path.write_text(json.dumps(data))
        return path

    def test_smoke_and_scoring(self):
        p = self.invoke("smoke", "--repeats", "1")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        files = list((self.directory / "results").glob("*.json"))
        self.assertEqual(len(files), 1)
        report = json.loads(files[0].read_text())
        self.assertEqual(len(report["summary"]), 4)
        for summary in report["summary"]:
            self.assertGreater(summary["execution_time_ms"]["median"], 0)
            self.assertGreater(summary["peak_rss_bytes"], 0)
            self.assertIsNotNone(summary["profile"])
        wrapped = next(s for s in report["summary"] if s["variant"] == "passthrough")
        self.assertGreaterEqual(wrapped["allocator_calls"]["malloc_calls"], wrapped["n"])

        compare = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "compare.py"), str(files[0])],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.assertEqual(compare.returncode, 0, compare.stderr)

        sc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "score.py"), str(files[0]), "--json"],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.assertEqual(sc.returncode, 0, sc.stderr)
        scored = json.loads(sc.stdout)
        self.assertEqual(len(scored["scores"]), 4)
        self.assertAlmostEqual(scored["scores"][0]["J"], 1.0, places=3)

    def test_score_constraint_violation(self):
        fake = {
            "summary": [
                {
                    "workload": "w1", "variant": "ctrl",
                    "execution_time_ms": {"median": 10.0, "p95": 11.0, "max": 12.0},
                    "cold_time_ms": {"median": 10.0},
                    "peak_rss_bytes": 1000,
                },
                {
                    "workload": "w1", "variant": "slow",
                    "execution_time_ms": {"median": 11.0, "p95": 12.0, "max": 13.0},
                    "cold_time_ms": {"median": 11.0},
                    "peak_rss_bytes": 1000,
                },
            ],
            "runs": [],
        }
        res = score.score_report(fake, score.PRESETS["general"], epsilon=0.02)
        self.assertTrue(res[0]["passes_constraints"])
        self.assertFalse(res[1]["passes_constraints"])
        self.assertAlmostEqual(res[1]["worst_slowdown_pct"], 10.0, places=2)

    @unittest.skipUnless(
        any((ROOT / ".builds" / "baseline-debug" / name).exists() for name in ("python", "python.exe")),
        "debug interpreter is not built",
    )
    def test_debug_smoke(self):
        p = self.invoke("smoke-debug")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    @unittest.skipUnless(
        any((ROOT / ".builds" / "baseline-pystats" / name).exists() for name in ("python", "python.exe")),
        "pystats interpreter is not built",
    )
    def test_pystats_instrumentation(self):
        out = self.directory / "inst.json"
        p = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "instrument.py"), "smoke",
             "--jit", "off", "--n", "1000", "--output", str(out)],
            cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        data = json.loads(out.read_text())
        s = data["workloads"]["smoke"]["jit_off"]
        self.assertGreater(s["total_bytecodes"], 0)
        self.assertIn("hardware_counters", data)

    def test_rejects_unknown_fields(self):
        path = self.write_experiment({
            "workloads": ["smoke"],
            "variants": [{"name": "baseline", "maloc": "malloc"}],
        })
        p = self.invoke(path)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("unknown variant fields", p.stderr)

    def test_failed_verification_does_not_save_result(self):
        workload = ROOT / "benchmarks" / "test_failing_workload.py"
        if workload.exists():
            self.skipTest("temporary workload name is already in use")
        try:
            workload.write_text(
                "def run(n):\n    return 1\n\n"
                "def verify(result, n):\n    raise AssertionError('intentional test failure')\n"
            )
            path = self.write_experiment({
                "workloads": ["test_failing_workload"],
                "n": 1,
                "repeats": 1,
                "variants": [{"name": "baseline"}],
            })
            p = self.invoke(path)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("intentional test failure", p.stderr)
            self.assertFalse(list((self.directory / "results").glob("*.json")))
        finally:
            workload.unlink()


    def test_phase4a_memory_and_noise_aware_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = run.run_experiment("smoke", n=2000, repeats=3, output_dir=tmp)
            data = json.loads(out.read_text())
            s0 = data["summary"][0]
            self.assertIn("delta_rss_bytes", s0)
            self.assertGreaterEqual(s0["delta_rss_bytes"], 0)
            self.assertIsNotNone(s0["profile"])
            self.assertIn("traced_peak_bytes", s0["profile"])
            self.assertIn("alloc_volume_bytes", s0["profile"])
            self.assertGreater(s0["profile"]["alloc_volume_bytes"], 0)

            scored = score.score_report(data, score.PRESETS["general"], epsilon=0.02)
            self.assertIn("passes_noise_aware_gate", scored[0])
            self.assertIn("per_workload_ci", scored[0])
            self.assertIn("smoke", scored[0]["per_workload_ci"])

if __name__ == "__main__":
    unittest.main()
