import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import run  # noqa: E402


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

    def test_smoke(self):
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

    @unittest.skipUnless(
        any((ROOT / ".builds" / "baseline-debug" / name).exists() for name in ("python", "python.exe")),
        "debug interpreter is not built",
    )
    def test_debug_smoke(self):
        p = self.invoke("smoke-debug")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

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


if __name__ == "__main__":
    unittest.main()
