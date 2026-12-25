"""Contract checks for selecting deployment targets and matching explicit IDs."""
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from mcp_result_compat.matrix import (
    MatrixInvalid, PROFILE_IDS, compare_records, evaluate_records, load_results, main,
)

SPEC = "spec-2026-07-28"
OLD = "spec-2025-11-25"
SAFE = "json-utf8-safe"
CANARY = "private-payload"


def envelope(value):
    return {
        "content": [{"type": "text", "text": CANARY}],
        "structuredContent": value, "isError": False,
    }


def rpc(key, value):
    return {"jsonrpc": "2.0", "id": key, "result": envelope(value)}


class SelectedProfiles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.base = self.write("old.json", [rpc(7, {}), rpc("7", {})])
        self.now = self.write("new.json", [rpc("7", {}), rpc(7, [])])
        self.args = ["--baseline", self.base, "--current", self.now, "--require-id"]

    def write(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return str(path)

    def invoke(self, code, *args):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            actual = main(list(args))
        self.assertEqual((actual, err.getvalue()), (code, ""))
        text = out.getvalue()
        self.assertNotIn(CANARY, text)
        self.assertNotIn(str(self.root), text)
        return text

    def test_explicit_all_equals_default(self):
        rows = load_results(self.now)
        self.assertEqual(evaluate_records(rows), evaluate_records(rows, profiles=PROFILE_IDS))
        self.assertEqual(compare_records(rows, rows), compare_records(rows, rows, profiles=PROFILE_IDS))

    def test_only_selected_profiles_contribute(self):
        self.invoke(1, self.now)
        selected = json.loads(self.invoke(0, self.now, "--profile", SPEC))
        self.assertEqual(selected["profiles"], [SPEC])
        for row in selected["results"]:
            self.assertEqual(row["profiles"], [{"id": SPEC, "status": "COMPATIBLE", "reason": "ok"}])
        self.invoke(1, self.now, "--profile", OLD)

    def test_canonical_order_in_both_modes_and_formats(self):
        for fmt in ("json", "markdown"):
            for args, code in [([self.now], 0), (self.args, 1)]:
                fixed = [*args, "--format", fmt]
                first = self.invoke(code, *fixed, "--profile", SAFE, "--profile", SPEC)
                second = self.invoke(code, *fixed, "--profile", SPEC, "--profile", SAFE)
                self.assertEqual(first, second)
                if fmt == "json":
                    self.assertEqual(json.loads(first)["profiles"], [SPEC, SAFE])
                else:
                    self.assertIn("Perfiles elegidos", first)
                    self.assertIn("spec&#45;2026", first)

    def test_structural_drift_survives_selection(self):
        report = json.loads(self.invoke(1, *self.args, "--profile", SPEC))
        self.assertEqual(report["status"], "REGRESSION")
        self.assertEqual(report["current"]["status"], "COMPATIBLE")
        self.assertEqual(report["regressions"], [
            {"id": 7, "kind": "structured_type_drift", "reason": "structured_type_changed"}
        ])
        for field in ("baseline", "current"):
            self.assertEqual([row["id"] for row in report[field]["results"]], [7, "7"])
            for row in report[field]["results"]:
                self.assertEqual([p["id"] for p in row["profiles"]], [SPEC])

    def test_current_incompatibility_explained_without_new_regression(self):
        text = self.invoke(1, "--current", self.now, "--baseline", self.now,
                           "--profile", OLD, "--format", "markdown")
        self.assertIn("Incompatibilidades actuales", text)
        self.assertIn("&#35;7", text)
        self.assertIn("structured&#95;not&#95;object", text)
        self.assertNotIn("| ok |", text)

    def test_invalid_profile_policy_never_passes(self):
        rows = load_results(self.base)
        for policy in ([], (), "", SPEC, [None], [SPEC, SPEC], [CANARY], [[]]):
            with self.subTest(policy=policy):
                with self.assertRaises(MatrixInvalid):
                    evaluate_records(rows, profiles=policy)
                with self.assertRaises(MatrixInvalid):
                    compare_records(rows, rows, profiles=policy)
        for args in (["--profile", CANARY], ["--profile", SPEC] * 2, ["--input", self.base]):
            out = self.invoke(2, self.now, *args, "--format", "markdown")
            self.assertEqual(json.loads(out)["status"], "INVALID")

    def test_require_id_checks_both_inputs(self):
        missing = self.write("none.json", [rpc(None, {})])
        for args in ([missing], ["--baseline", missing, "--current", self.now],
                     ["--baseline", self.base, "--current", missing]):
            result = json.loads(self.invoke(2, *args, "--require-id", "--profile", SPEC))
            self.assertEqual(result["reason"], "missing_id")

    def test_explicit_lookalike_ids_are_allowed(self):
        rows = [{"id": "item-1", "result": rpc(None, {})}, {"result": rpc(0, [])}]
        path = self.write("explicit.json", rows)
        self.assertEqual([item["id"] for item in load_results(path, require_id=True)], ["item-1", 0])
        self.invoke(0, path, "--require-id", "--profile", SPEC)

    def test_jsonl_and_autodetection_enforce_missing_id(self):
        for ext in ("jsonl", "txt"):
            path = self.root / f"results.{ext}"
            path.write_text(json.dumps(rpc(1, {})) + "\n\n" + json.dumps(envelope([])), encoding="utf-8")
            self.assertEqual(load_results(path)[1]["id"], "line-3")
            with self.assertRaisesRegex(MatrixInvalid, "^missing_id$"):
                load_results(path, require_id=True)

    def test_reordered_records_and_unchanged_targets(self):
        reversed_rows = self.write("reverse.json", [rpc("7", {}), rpc(7, {})])
        args = ["--baseline", self.base, "--current", reversed_rows, "--require-id"]
        result = json.loads(self.invoke(0, *args, "--profile", OLD, "--profile", SPEC))
        self.assertEqual(result["regressions"], [])
        self.assertEqual(result["baseline"], result["current"])
