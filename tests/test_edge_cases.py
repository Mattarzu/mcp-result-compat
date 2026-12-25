"""Regression tests for stdout faults, directory inputs, extreme numbers, and depth."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "mcp-result-compat/v1"
REV = "2026-07-28"


def encode_case(structured_raw, *, root="integer", case_id="x"):
    """Build a fixture where structuredContent is spliced as a raw JSON token."""
    return (
        f'{{"schema":"{SCHEMA}","cases":[{{'
        f'"id":"{case_id}","target_revision":"{REV}",'
        f'"consumer":{{"required":true,"root_type":"{root}"}},'
        f'"result":{{"structuredContent":{structured_raw}}}'
        f"}}]}}"
    ).encode()


class EdgeCases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def run_cli(self, path, *extra, stdout=subprocess.PIPE):
        return subprocess.run(
            [sys.executable, "-m", "mcp_result_compat", str(path), *extra],
            cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            stdout=stdout,
            stderr=subprocess.PIPE,
            timeout=30,
        )

    def write(self, data, name="fixture.json"):
        path = self.dir / name
        path.write_bytes(data)
        return path

    def _pipe_status(self, fixture, head_args, err_name):
        err = self.dir / err_name
        script = (
            f"{sys.executable} -m mcp_result_compat {fixture} 2>{err} | head {head_args}; "
            f"printf '%s' \"${{PIPESTATUS[0]}}\""
        )
        proc = subprocess.run(
            script,
            shell=True,
            cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            capture_output=True,
            timeout=10,
            executable="/bin/bash",
        )
        return proc.stdout, err.read_bytes()

    def test_broken_pipe_small_compatible_keeps_semantic_exit(self):
        code, err = self._pipe_status(
            ROOT / "fixtures" / "compatible.json", "-c 0", "bp_small.err"
        )
        self.assertEqual(code, b"0")
        self.assertEqual(err, b"")

    def test_broken_pipe_large_incompatible_keeps_semantic_exit(self):
        # comparacion is INCOMPATIBLE (exit 1) and large enough to raise BrokenPipeError
        # on a closed reader; must keep exit 1 with silent stderr (not 120 / traceback).
        code, err = self._pipe_status(
            ROOT / "fixtures" / "comparacion.json", "-c 0", "bp_large.err"
        )
        self.assertEqual(code, b"1")
        self.assertEqual(err, b"")

    def test_broken_pipe_partial_read_compatible(self):
        code, err = self._pipe_status(
            ROOT / "fixtures" / "compatible.json", "-c 1 >/dev/null", "bp_partial.err"
        )
        self.assertEqual(code, b"0")
        self.assertEqual(err, b"")

    def test_dev_full_enospc_keeps_semantic_exit_without_traceback(self):
        if not Path("/dev/full").exists():
            self.skipTest("/dev/full unavailable")
        with open("/dev/full", "w") as sink:
            proc = self.run_cli(ROOT / "fixtures" / "compatible.json", stdout=sink)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stderr, b"")

    def test_directory_is_not_regular_without_fd_leak(self):
        target = self.dir / "as_dir"
        target.mkdir()
        probe = self.dir / "fd_probe.py"
        probe.write_text(
            "\n".join([
                "import os, sys",
                f"sys.path.insert(0, {str(ROOT / 'src')!r})",
                "from mcp_result_compat.__main__ import InvalidFixture, read_file",
                f"path = {str(target)!r}",
                "before = set(os.listdir(f'/proc/{os.getpid()}/fd'))",
                "try:",
                "    read_file(path)",
                "    print('NO_RAISE')",
                "except InvalidFixture as exc:",
                "    after = set(os.listdir(f'/proc/{os.getpid()}/fd'))",
                "    print(str(exc))",
                "    print('LEAKED=' + ','.join(sorted(after - before, key=int)))",
                "",
            ])
        )
        probe_proc = subprocess.run(
            [sys.executable, str(probe)],
            capture_output=True,
            timeout=10,
            text=True,
        )
        self.assertEqual(probe_proc.returncode, 0, probe_proc.stderr)
        lines = probe_proc.stdout.strip().splitlines()
        self.assertEqual(lines, ["not_regular", "LEAKED="])

        proc = self.run_cli(target)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stderr, b"")
        report = json.loads(proc.stdout)
        self.assertEqual(
            (report["status"], report["reason"], report["cases"]),
            ("INVALID", "not_regular", []),
        )

    def test_extreme_exponents_are_valid_json_numbers(self):
        huge = "1e9999999999999999999"
        tiny = "1e-9999999999999999999"
        cases = [
            (huge, "integer", 0, "root_type_matches"),
            (huge, "number", 0, "root_type_matches"),
            (tiny, "integer", 1, "root_type_mismatch"),
            (tiny, "number", 0, "root_type_matches"),
        ]
        for token, root, code, reason in cases:
            with self.subTest(token=token, root=root):
                path = self.write(encode_case(token, root=root, case_id="n"))
                proc = self.run_cli(path)
                self.assertEqual(proc.returncode, code, proc.stderr)
                self.assertEqual(proc.stderr, b"")
                report = json.loads(proc.stdout)
                self.assertEqual(report["cases"][0]["reason"], reason)

    def test_deep_nested_array_under_size_limit(self):
        depth = 9999
        inner = "[" * depth + "]" * depth
        data = encode_case(inner, root="array", case_id="deep")
        self.assertLess(len(data), 65_536)
        path = self.write(data)
        proc = self.run_cli(path)
        self.assertEqual((proc.returncode, proc.stderr), (0, b""))
        report = json.loads(proc.stdout)
        self.assertEqual(
            report["cases"],
            [{"id": "deep", "reason": "root_type_matches", "status": "COMPATIBLE"}],
        )

    def test_deep_nested_object_under_size_limit(self):
        depth = 9990
        inner = '{"a":' * depth + "null" + "}" * depth
        data = encode_case(inner, root="object", case_id="deep")
        self.assertLess(len(data), 65_536)
        path = self.write(data)
        proc = self.run_cli(path)
        self.assertEqual((proc.returncode, proc.stderr), (0, b""))
        report = json.loads(proc.stdout)
        self.assertEqual(
            report["cases"],
            [{"id": "deep", "reason": "root_type_matches", "status": "COMPATIBLE"}],
        )

    def test_malformed_deeply_nested_still_invalid_json(self):
        inner = "[" * 100 + "x" + "]" * 100
        path = self.write(encode_case(inner, root="array", case_id="bad"))
        proc = self.run_cli(path)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stderr, b"")
        report = json.loads(proc.stdout)
        self.assertEqual(
            (report["status"], report["reason"], report["cases"]),
            ("INVALID", "invalid_json", []),
        )

    def test_utf16_surrogate_pair_key_matches_literal_emoji(self):
        # \ud83d\ude00 must combine to U+1F600 so it collides with literal 😀.
        payload = (
            b'{"schema":"mcp-result-compat/v1","cases":[{'
            b'"id":"x","target_revision":"2026-07-28",'
            b'"consumer":{"required":true,"root_type":"object"},'
            b'"result":{"structuredContent":{"\\ud83d\\ude00":1,"\xf0\x9f\x98\x80":2}}}'
            b"}]}"
        )
        path = self.write(payload)
        proc = self.run_cli(path)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stderr, b"")
        report = json.loads(proc.stdout)
        self.assertEqual(
            (report["status"], report["reason"], report["cases"]),
            ("INVALID", "duplicate_key", []),
        )


if __name__ == "__main__":
    unittest.main()
