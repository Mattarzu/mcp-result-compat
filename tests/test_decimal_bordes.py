"""Regression checks for exact numeric JSON tokens at the CLI boundary."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
# Raw JSON preserves the significant digit and exponent spelling. Building
# this document from Python float literals would change the case under test.
RAW = b"""{
  "schema": "mcp-result-compat/v1",
  "cases": [
    {
      "id": "fraction",
      "target_revision": "2026-07-28",
      "consumer": {"required": true, "root_type": "integer"},
      "result": {"structuredContent": 1.0000000000000000001}
    },
    {
      "id": "exponent",
      "target_revision": "2026-07-28",
      "consumer": {"required": true, "root_type": "integer"},
      "result": {"structuredContent": 1e+2}
    }
  ]
}
"""


class DecimalBoundaries(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.fixture = Path(temp) / "decimals.json"
        self.fixture.write_bytes(RAW)

    def invoke(self, *flags):
        p = subprocess.run(
            [sys.executable, "-B", "-m", "mcp_result_compat", str(self.fixture), *flags],
            cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            capture_output=True, check=False, timeout=5,
        )
        return p.returncode, p.stdout, p.stderr

    def test_exact_fraction_is_not_integer_but_positive_exponent_is(self):
        default = self.invoke()
        expected = (
            b'{"cases":[{"id":"exponent","reason":"root_type_matches","status":"COMPATIBLE"},'
            b'{"id":"fraction","reason":"root_type_mismatch","status":"INCOMPATIBLE"}],'
            b'"schema":"mcp-result-compat/v1","status":"INCOMPATIBLE"}\n'
        )
        self.assertEqual(default, (1, expected, b""))
        self.assertEqual(self.invoke("--formato", "json"), default)

    def test_markdown_has_the_same_numeric_verdicts_in_the_same_order(self):
        rc, stdout, stderr = self.invoke()
        report = json.loads(stdout)
        md_rc, markdown, md_stderr = self.invoke("--formato", "md")
        self.assertEqual((md_rc, md_stderr), (rc, stderr))
        lines = markdown.decode("utf-8").splitlines()
        self.assertIn(f"Estado: {report['status']}", lines)
        self.assertEqual([line for line in lines if line.startswith(("| exponent ", "| fraction "))], [
            f"| {row['id']} | {row['status']} | {row['reason'].replace('_', '&#95;')} |"
            for row in report["cases"]
        ])
