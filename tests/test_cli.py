import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
A, B = "2025-11-25", "2026-07-28"
SCHEMA = "mcp-result-compat/v1"


def case(id="x", revision=B, root="object", result=None, *, required=True, **extra):
    return {
        "id": id, "target_revision": revision,
        "consumer": {"required": required, "root_type": root},
        "result": {"structuredContent": {}} if result is None else result,
        **extra,
    }


def encode(*cases):
    return json.dumps({"schema": SCHEMA, "cases": cases}).encode()


class CLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "fixture.json"

    def invoke(self, data=None, *, path=None, code):
        if data is not None:
            self.path.write_bytes(data)
        proc = subprocess.run(
            [sys.executable, "-m", "mcp_result_compat", str(path or self.path)],
            cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            capture_output=True, timeout=4,
        )
        self.assertEqual(proc.returncode, code, (proc.stdout, proc.stderr))
        self.assertEqual(proc.stderr, b"")
        return json.loads(proc.stdout), proc.stdout

    def test_same_array_differs_by_revision(self):
        data = {"structuredContent": []}
        report, _ = self.invoke(encode(case("old", A, "array", data), case("new", B, "array", data)), code=1)
        self.assertEqual([(r["id"], r["reason"]) for r in report["cases"]],
                         [("new", "root_type_matches"), ("old", "legacy_requires_object")])

    def test_same_object_matches_both(self):
        report, _ = self.invoke(encode(case("old", A), case("new", B)), code=0)
        self.assertEqual([x["status"] for x in report["cases"]], ["COMPATIBLE"] * 2)

    def test_null_and_absence(self):
        report, _ = self.invoke(encode(
            case("present", B, "null", {"structuredContent": None}),
            case("missing", B, "null", {}),
            case("optional", A, "object", {}, required=False),
        ), code=1)
        self.assertEqual({r["id"]: r["reason"] for r in report["cases"]},
                         {"present": "root_type_matches", "missing": "required_by_consumer",
                          "optional": "optional_absent"})

    def test_number_and_boolean_are_distinct(self):
        for expected in ("number", "integer"):
            with self.subTest(expected=expected):
                report, _ = self.invoke(encode(case(root=expected, result={"structuredContent": True})), code=1)
                self.assertEqual(report["cases"][0]["reason"], "root_type_mismatch")

    def test_numbers_and_strings(self):
        report, _ = self.invoke(encode(
            case("fraction", root="number", result={"structuredContent": 0.125}),
            case("whole", root="integer", result={"structuredContent": 3.0}),
            case("whole_as_number", root="number", result={"structuredContent": 4}),
            case("text", root="string", result={"structuredContent": "fixture"}),
        ), code=0)
        self.assertEqual(len(report["cases"]), 4)
        self.invoke(encode(case(root="integer", result={"structuredContent": 0.125})), code=1)

    def test_unknown_does_not_erase_known_result(self):
        report, _ = self.invoke(encode(
            case("known"), case("revision", "future"),
            case("shape", result={"structuredContent": {}}, outputSchema={"type": "object"}),
            case("intent", root="binary"),
        ), code=3)
        self.assertEqual({r["id"]: r["reason"] for r in report["cases"]},
                         {"known": "root_type_matches", "revision": "unknown_revision",
                          "shape": "full_schema", "intent": "unsupported_intent"})


    def test_nested_output_schema_precedes_unknown_revision(self):
        consumer = case("consumer", revision="future")
        consumer["consumer"]["outputSchema"] = {"type": "object"}
        result = case("result", revision="future")
        result["result"]["outputSchema"] = {"type": "object"}
        report, _ = self.invoke(encode(consumer, result), code=3)
        self.assertEqual(report["cases"], [
            {"id": "consumer", "reason": "full_schema", "status": "NOT_EVALUATED"},
            {"id": "result", "reason": "full_schema", "status": "NOT_EVALUATED"},
        ])

    def test_change_order_and_canary(self):
        cases = (case("z", result={"structuredContent": {"private": "CANARY-PAYLOAD"}}),
                 case("a", revision="FUTURE-REVISION-CANARY"))
        _, one = self.invoke(encode(*cases), code=3)
        _, two = self.invoke(encode(*reversed(cases)), code=3)
        self.assertEqual(one, two)
        self.assertNotIn(b"CANARY", one)
        self.assertNotIn(b"structuredContent", one)

    def test_ambiguous_input(self):
        for payload, reason in [
            (b'{"schema":1,"schema":2}', "duplicate_key"),
            (b'{"x":{"y":2,"y":3}}', "duplicate_key"),
            (b'{"x":NaN}', "invalid_json"),
            (b"\xff", "invalid_json"),
            (encode(case(), case()), "duplicate_id"),
            (encode(), "no_cases"),
            (b'{"schema":"wrong","cases":[]}', "fixture_shape"),
        ]:
            with self.subTest(reason=reason):
                report, _ = self.invoke(payload, code=2)
                self.assertEqual((report["reason"], report["cases"]), (reason, []))

    def test_case_id_length_boundary(self):
        accepted = "a" * 64
        report, _ = self.invoke(encode(case(accepted)), code=0)
        self.assertEqual(report, {
            "schema": SCHEMA, "status": "COMPATIBLE",
            "cases": [{"id": accepted, "reason": "root_type_matches",
                       "status": "COMPATIBLE"}],
        })
        report, raw = self.invoke(encode(case(accepted + "a")), code=2)
        self.assertEqual(report, {
            "schema": SCHEMA, "status": "INVALID", "reason": "case_id", "cases": [],
        })
        self.assertEqual(raw, b'{"cases":[],"reason":"case_id","schema":'
                              b'"mcp-result-compat/v1","status":"INVALID"}\n')

    def test_case_and_byte_limits_are_exact(self):
        data = encode(*(case("x" + str(i)) for i in range(100)))
        self.invoke(data, code=0)
        report, _ = self.invoke(encode(*(case("x" + str(i)) for i in range(101))), code=2)
        self.assertEqual(report["reason"], "case_limit")
        self.invoke(data.ljust(65_536), code=0)
        report, _ = self.invoke(data.ljust(65_537), code=2)
        self.assertEqual(report["reason"], "size_limit")

    def test_does_not_follow_file_or_ancestor_symlinks(self):
        directory = self.dir / "actual"; directory.mkdir()
        original = directory / "data.json"; original.write_bytes(encode(case()))
        link = self.dir / "link.json"; link.symlink_to(original)
        ancestor = self.dir / "ancestor"; ancestor.symlink_to(directory, target_is_directory=True)
        for path in (link, ancestor / original.name):
            report, _ = self.invoke(path=path, code=2)
            self.assertEqual(report["reason"], "unreadable_or_unsafe")

    def test_fifo_is_nonblocking(self):
        fifo = self.dir / "fifo"
        os.mkfifo(fifo)
        report, _ = self.invoke(path=fifo, code=2)
        self.assertEqual(report["reason"], "not_regular")

    def test_bundled_examples(self):
        for name, code, count in [("compatible", 0, 4), ("comparacion", 1, 8)]:
            report, raw = self.invoke(path=ROOT / "fixtures" / (name + ".json"), code=code)
            self.assertEqual(len(report["cases"]), count)
            self.assertNotIn(b"CANARY", raw)


if __name__ == "__main__":
    unittest.main()
