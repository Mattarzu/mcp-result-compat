"""An opt-in client that needs the same JSON via text and structuredContent."""
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO

from mcp_result_compat.__main__ import main
from mcp_result_compat.codec import parse_json
from mcp_result_compat.matrix import PROFILE_IDS, evaluate_profile, evaluate_records

PROFILE = "client-json-fallback"


def envelope(value, *texts):
    return {
        "content": [{"type": "text", "text": text} for text in texts],
        "structuredContent": value,
        "isError": False,
    }


class JsonFallback(unittest.TestCase):
    def check(self, result, reason):
        self.assertEqual(evaluate_profile(PROFILE, result), {
            "id": PROFILE,
            "status": "COMPATIBLE" if reason == "ok" else "INCOMPATIBLE",
            "reason": reason,
        })

    def test_stale_copy_is_only_a_failure_when_requested(self):
        result = envelope({"temp_c": 21}, '{"temp_c":19}')
        rows = [{"id": "weather", "result": result}]
        default = evaluate_records(rows)
        self.assertEqual(default["profiles"], list(PROFILE_IDS))
        self.assertEqual(default, evaluate_records(rows, profiles=PROFILE_IDS))
        self.assertEqual(evaluate_profile("client-strict", result)["reason"], "ok")
        report = evaluate_records(rows, profiles=[PROFILE, "client-strict"])
        self.assertEqual(report["profiles"], ["client-strict", PROFILE])
        self.assertEqual(report["status"], "INCOMPATIBLE")
        self.check(result, "json_fallback_mismatch")

    def test_presence_and_envelope_validation(self):
        self.check({"content": [{"type": "text", "text": "plain"}]}, "ok")
        self.check(envelope(None), "missing_text_fallback")
        self.check(envelope(None, "null"), "ok")
        self.check(envelope("null", "null"), "json_fallback_mismatch")
        self.check(envelope("null", '"null"'), "ok")
        self.check({"structuredContent": {}}, "missing_content")
        self.check(dict(envelope({}, "{}"), isError=0), "is_error_not_boolean")
        self.check(envelope({}, "{}", None), "invalid_content_block")
        image = {"type": "image", "data": "QQ==", "mimeType": "image/png"}
        self.check(dict(envelope({}), content=[image]), "missing_text_fallback")

    def test_one_complete_text_block_must_match(self):
        self.check(envelope({}, "{", "}"), "invalid_json_fallback")
        self.check(envelope({}, "{} trailing", "NaN"), "invalid_json_fallback")
        self.check(envelope({"a": 2}, r'{"a":1,"\u0061":2}'), "invalid_json_fallback")
        self.check(envelope({}, "comment", "[]"), "json_fallback_mismatch")
        self.check(envelope({}, "[]", "comment"), "json_fallback_mismatch")
        self.check(envelope({}, "comment", "[]", "  {}\n"), "ok")
        self.check(envelope(123, "122", "1.23e2"), "ok")

    def test_nested_json_types_order_and_unicode(self):
        value = {"a": [None, True, 0.25], "b": {"emoji": "😀"}}
        self.check(envelope(value, r'{"b":{"emoji":"\ud83d\ude00"},"a":[null,true,25e-2]}'), "ok")
        for other in ([None, 1, 0.25], [True, None, 0.25], [None, True], [None, True, "0.25"]):
            self.check(envelope(value, json.dumps(dict(value, a=other))), "json_fallback_mismatch")
        self.check(envelope({"a": None}, "{}"), "json_fallback_mismatch")
        self.check(envelope({}, '{"a":null}'), "json_fallback_mismatch")
        self.check(envelope(0, "false"), "json_fallback_mismatch")

    def test_exact_numbers_without_expansion_or_float_rounding(self):
        nines = "9" * 5000
        carry = "1" + "0" * 5000
        for left, right in [("-0.00e12", "0"), ("-1.20e+02", "-120"),
                            ("10e" + nines, "1e" + carry), ("1e-" + nines, "10e-" + carry)]:
            self.check(envelope(parse_json(left), right), "ok")
        for left, right in [("1.0000000000000000001", "1"), ("-1", "1"),
                            ("9007199254740993", "9007199254740992"),
                            ("1e-" + carry, "0"), ("1e" + nines, "1e" + carry)]:
            self.check(envelope(parse_json(left), right), "json_fallback_mismatch")

    def test_deep_json_uses_no_python_recursion(self):
        depth = 4000
        start, end = '[{"a":' * depth, '}]' * depth
        value = parse_json(start + "1" + end)
        self.check(envelope(value, start + "1.0" + end), "ok")
        self.check(envelope(value, start + "true" + end), "json_fallback_mismatch")

    def invoke(self, code, *args):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            actual = main(list(args))
        self.assertEqual((actual, err.getvalue()), (code, ""))
        self.assertNotIn("private", out.getvalue())
        return out.getvalue()

    def test_cli_diff_and_saved_report_preserve_redacted_finding(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        base, now, saved = root / "old.json", root / "private.jsonl", root / "saved.json"
        value = {"privateKey": "privateValue"}
        record = {"jsonrpc": "2.0", "id": 7, "result": envelope(value, json.dumps(value))}
        base.write_text(json.dumps(record), encoding="utf-8")
        record["result"] = envelope(value, '{"privateKey":"privateStale"}')
        now.write_text(json.dumps(record) + "\n", encoding="utf-8")
        args = ["--baseline", str(base), "--current", str(now), "--require-id", "--profile", PROFILE]
        self.invoke(0, "matrix", str(base), "--profile", PROFILE)
        self.invoke(1, "matrix", str(now), "--profile", PROFILE)
        output = self.invoke(1, "diff", *args)
        report = json.loads(output)
        self.assertEqual(report["status"], "REGRESSION")
        self.assertEqual(report["regressions"], [{
            "id": 7, "kind": "profile_regressed", "profile": PROFILE, "reason": "json_fallback_mismatch",
        }])
        saved.write_text(output, encoding="utf-8")
        for fmt in ("json", "markdown", "html"):
            direct = self.invoke(1, "diff", *args, "--format", fmt)
            self.assertIn("mismatch", direct)
            self.assertEqual(direct, self.invoke(1, "matrix", *args, "--format", fmt))
            self.assertEqual(direct, self.invoke(1, "report", str(saved), "--format", fmt))
