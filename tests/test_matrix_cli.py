"""CLI tests for matrix evaluation, comparison, safety, and backward compatibility."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MATRIX_SCHEMA = "mcp-result-matrix/v1"


def text_result(text="ok", **extra):
    payload = {"content": [{"type": "text", "text": text}], "isError": False}
    payload.update(extra)
    return payload


class MatrixCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "mcp_result_compat", *args],
            cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            capture_output=True,
            timeout=8,
        )

    def write_json(self, name, payload):
        path = self.dir / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_bundled_compatible_fixture_exits_zero(self):
        proc = self.run_cli("matrix", "fixtures/matrix_compatible.json", "--format", "json")
        self.assertEqual((proc.returncode, proc.stderr), (0, b""))
        report = json.loads(proc.stdout)
        self.assertEqual(report["schema"], MATRIX_SCHEMA)
        self.assertEqual(report["status"], "COMPATIBLE")
        self.assertGreaterEqual(len(report["results"]), 3)

    def test_profile_failure_exits_one(self):
        path = self.write_json("bad.json", {
            "schema": MATRIX_SCHEMA,
            "results": [{
                "id": "array_sc",
                "result": text_result("[1]", structuredContent=[1]),
            }],
        })
        proc = self.run_cli("matrix", str(path), "--format", "json")
        self.assertEqual((proc.returncode, proc.stderr), (1, b""))
        report = json.loads(proc.stdout)
        self.assertEqual(report["status"], "INCOMPATIBLE")
        reasons = {
            item["reason"]
            for item in report["results"][0]["profiles"]
            if item["status"] == "INCOMPATIBLE"
        }
        self.assertIn("structured_not_object", reasons)

    def test_baseline_current_regression_exits_one(self):
        proc = self.run_cli(
            "matrix",
            "--baseline", "fixtures/matrix_baseline.json",
            "--current", "fixtures/matrix_current.json",
            "--format", "json",
        )
        self.assertEqual((proc.returncode, proc.stderr), (1, b""))
        report = json.loads(proc.stdout)
        self.assertEqual(report["mode"], "compare")
        self.assertEqual(report["status"], "REGRESSION")
        self.assertTrue(report["regressions"])

    def test_rpc_compare_mixed_ids_is_deterministic_and_redacted(self):
        secret = "CANARY-SECRET-TOKEN-xyz"
        rows = [{"jsonrpc": "2.0", "id": key, "result": text_result(secret)} for key in [7, "7"]]
        base = self.write_json("base.json", rows)
        now = self.write_json("now.json", rows[::-1])
        args = ("matrix", "--baseline", str(base), "--current", str(now))
        same = self.run_cli(*args)
        self.assertEqual((same.returncode, same.stderr), (0, b""))
        self.assertEqual(json.loads(same.stdout)["regressions"], [])
        for row in rows:
            row["result"] = text_result(secret + " [truncated]")
        for fmt in ("json", "markdown"):
            self.write_json("now.json", rows)
            first = self.run_cli(*args, "--format", fmt)
            self.write_json("now.json", rows[::-1])
            second = self.run_cli(*args, "--format", fmt)
            for proc in (first, second):
                self.assertEqual((proc.returncode, proc.stderr), (1, b""))
                self.assertNotIn(secret.encode(), proc.stdout)
                self.assertNotIn(str(self.dir).encode(), proc.stdout)
            self.assertEqual(first.stdout, second.stdout)
            if fmt == "json":
                self.assertEqual({r["id"] for r in json.loads(first.stdout)["regressions"]}, {7, "7"})
            else:
                self.assertIn(b"| &#35;7 |", first.stdout)
                self.assertIn(b"| 7 |", first.stdout)

    def test_rpc_invalid_id_and_duplicate_never_echo_input(self):
        for key, reason in [("private/path", "result_id"), ("private", "duplicate_id")]:
            row = {"jsonrpc": "2.0", "id": key, "result": text_result("private")}
            path = self.write_json("private.json", [row, row])
            proc = self.run_cli("matrix", str(path), "--format", "markdown")
            self.assertEqual((proc.returncode, proc.stderr), (2, b""))
            self.assertNotIn(b"private", proc.stdout)
            self.assertEqual(json.loads(proc.stdout)["reason"], reason)

    def test_markdown_report_is_deterministic(self):
        first = self.run_cli("matrix", "fixtures/matrix_compatible.json", "--format", "markdown")
        second = self.run_cli("matrix", "fixtures/matrix_compatible.json", "--format", "markdown")
        self.assertEqual(first.returncode, 0)
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual(first.stderr, b"")
        text = first.stdout.decode("utf-8")
        self.assertIn("# MCP tool-result compatibility matrix", text)
        self.assertIn("COMPATIBLE", text)

    def test_symlink_and_missing_file_exit_two_without_path_leak(self):
        target = self.write_json("real.json", text_result())
        link = self.dir / "alias.json"
        link.symlink_to(target)
        proc = self.run_cli("matrix", str(link), "--format", "json")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stderr, b"")
        report = json.loads(proc.stdout)
        self.assertEqual(report["status"], "INVALID")
        self.assertEqual(report["reason"], "unreadable_or_unsafe")
        self.assertNotIn(str(link).encode(), proc.stdout)
        self.assertNotIn(b"alias.json", proc.stdout)

        missing = self.dir / "secret-token-path.json"
        proc = self.run_cli("matrix", str(missing), "--format", "markdown")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stderr, b"")
        self.assertNotIn(b"secret-token-path", proc.stdout)
        report = json.loads(proc.stdout)
        self.assertEqual(report["reason"], "unreadable_or_unsafe")

    def test_secret_canary_is_redacted_from_cli_output(self):
        secret = "CANARY-SECRET-TOKEN-xyz"
        path = self.write_json("canary.json", {
            "id": "canary",
            "result": text_result(secret, structuredContent={"token": secret}),
        })
        proc = self.run_cli("matrix", str(path), "--format", "json")
        self.assertEqual(proc.stderr, b"")
        self.assertNotIn(secret.encode(), proc.stdout)
        self.assertNotIn(b"structuredContent", proc.stdout)

    def test_invalid_arguments_exit_two(self):
        proc = self.run_cli("matrix", "--format", "xml")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stderr, b"")
        report = json.loads(proc.stdout)
        self.assertEqual(report["status"], "INVALID")

        proc = self.run_cli("matrix", "--baseline", "fixtures/matrix_baseline.json")
        self.assertEqual(proc.returncode, 2)
        report = json.loads(proc.stdout)
        self.assertEqual(report["reason"], "invalid_arguments")

    def test_legacy_cli_help_and_fixture_remain_unchanged(self):
        help_proc = self.run_cli("--help")
        self.assertEqual((help_proc.returncode, help_proc.stderr), (0, b""))
        self.assertIn(b"CASES.json", help_proc.stdout)
        self.assertNotIn(b"matrix", help_proc.stdout)

        proc = self.run_cli("fixtures/compatible.json")
        self.assertEqual((proc.returncode, proc.stderr), (0, b""))
        report = json.loads(proc.stdout)
        self.assertEqual(report["schema"], "mcp-result-compat/v1")
        self.assertEqual(report["status"], "COMPATIBLE")

    def test_jsonl_fixture_is_accepted(self):
        proc = self.run_cli("matrix", "fixtures/matrix_compatible.jsonl", "--format", "json")
        self.assertEqual((proc.returncode, proc.stderr), (0, b""))
        report = json.loads(proc.stdout)
        self.assertEqual(report["status"], "COMPATIBLE")
        self.assertGreaterEqual(len(report["results"]), 2)


if __name__ == "__main__":
    unittest.main()
