"""Unit tests for the offline MCP tool-result compatibility matrix."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from mcp_result_compat.matrix import (
    MATRIX_SCHEMA,
    PROFILE_IDS,
    MatrixInvalid,
    compare_records,
    evaluate_records,
    load_results,
)


def text_result(text="ok", **extra):
    payload = {"content": [{"type": "text", "text": text}], "isError": False}
    payload.update(extra)
    return payload


def record(result_id, result):
    return {"id": result_id, "result": result}


def rpc(result_id, text="ok"):
    return {"jsonrpc": "2.0", "id": result_id, "result": text_result(text)}


class MatrixLibrary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def write(self, name, data):
        path = self.dir / name
        if isinstance(data, bytes):
            path.write_bytes(data)
        else:
            path.write_text(data, encoding="utf-8")
        return path

    def test_profile_ids_are_stable_and_complete(self):
        self.assertEqual(
            PROFILE_IDS,
            (
                "legacy-2024-11-05",
                "spec-2025-11-25",
                "spec-2026-07-28",
                "client-strict",
                "client-text-only",
                "client-size-capped",
                "json-utf8-safe",
            ),
        )

    def test_text_envelope_is_compatible_with_every_profile(self):
        report = evaluate_records([record("plain", text_result("hello"))])
        self.assertEqual(report["schema"], MATRIX_SCHEMA)
        self.assertEqual(report["mode"], "matrix")
        self.assertEqual(report["status"], "COMPATIBLE")
        self.assertEqual(report["results"][0]["id"], "plain")
        self.assertEqual(
            [item["id"] for item in report["results"][0]["profiles"]],
            list(PROFILE_IDS),
        )
        self.assertTrue(all(item["status"] == "COMPATIBLE" for item in report["results"][0]["profiles"]))

    def test_array_structured_content_fails_legacy_object_profiles(self):
        envelope = text_result(
            '["a"]',
            structuredContent=["a"],
        )
        report = evaluate_records([record("array_sc", envelope)])
        by_profile = {item["id"]: item for item in report["results"][0]["profiles"]}
        self.assertEqual(report["status"], "INCOMPATIBLE")
        self.assertEqual(by_profile["spec-2025-11-25"]["status"], "INCOMPATIBLE")
        self.assertEqual(by_profile["spec-2025-11-25"]["reason"], "structured_not_object")
        self.assertEqual(by_profile["legacy-2024-11-05"]["reason"], "structured_forbidden")
        self.assertEqual(by_profile["spec-2026-07-28"]["status"], "COMPATIBLE")

    def test_unknown_content_type_fails_strict_profiles(self):
        envelope = {"content": [{"type": "video", "data": "xx"}], "isError": False}
        report = evaluate_records([record("video", envelope)])
        by_profile = {item["id"]: item for item in report["results"][0]["profiles"]}
        self.assertEqual(by_profile["client-strict"]["reason"], "unknown_content_type")
        self.assertEqual(by_profile["client-text-only"]["reason"], "non_text_content")
        self.assertEqual(by_profile["spec-2026-07-28"]["reason"], "unknown_content_type")

    def test_is_error_must_be_boolean_when_present(self):
        envelope = {"content": [{"type": "text", "text": "nope"}], "isError": "true"}
        report = evaluate_records([record("bad_flag", envelope)])
        reasons = {item["reason"] for item in report["results"][0]["profiles"]}
        self.assertIn("is_error_not_boolean", reasons)
        self.assertEqual(report["status"], "INCOMPATIBLE")

    def test_strict_client_requires_is_error_and_text_fallback(self):
        missing_flag = {"content": [{"type": "text", "text": "{\"n\":1}"}], "structuredContent": {"n": 1}}
        report = evaluate_records([record("strict", missing_flag)])
        by_profile = {item["id"]: item for item in report["results"][0]["profiles"]}
        self.assertEqual(by_profile["client-strict"]["reason"], "is_error_required")
        self.assertEqual(by_profile["spec-2025-11-25"]["status"], "COMPATIBLE")

        no_fallback = {
            "content": [{"type": "image", "data": "QQ==", "mimeType": "image/png"}],
            "structuredContent": {"n": 1},
            "isError": False,
        }
        report = evaluate_records([record("fallback", no_fallback)])
        by_profile = {item["id"]: item for item in report["results"][0]["profiles"]}
        self.assertEqual(by_profile["client-strict"]["reason"], "missing_text_fallback")

    def test_size_capped_profile_detects_truncation_and_oversize_text(self):
        truncated = text_result("partial output [truncated]")
        report = evaluate_records([record("cut", truncated)])
        by_profile = {item["id"]: item for item in report["results"][0]["profiles"]}
        self.assertEqual(by_profile["client-size-capped"]["reason"], "truncated_content")
        self.assertEqual(by_profile["spec-2025-11-25"]["status"], "COMPATIBLE")

        huge = text_result("x" * 9000)
        report = evaluate_records([record("huge", huge)])
        by_profile = {item["id"]: item for item in report["results"][0]["profiles"]}
        self.assertEqual(by_profile["client-size-capped"]["reason"], "text_limit")

    def test_unpaired_surrogate_fails_utf8_safety_profile(self):
        envelope = text_result("\ud800")
        report = evaluate_records([record("surrogate", envelope)])
        by_profile = {item["id"]: item for item in report["results"][0]["profiles"]}
        self.assertEqual(by_profile["json-utf8-safe"]["reason"], "unsafe_unicode")

    def test_json_and_jsonl_loaders_assign_stable_ids(self):
        wrapped = {
            "schema": MATRIX_SCHEMA,
            "results": [record("alpha", text_result("a")), record("beta", text_result("b"))],
        }
        json_path = self.write("wrapped.json", json.dumps(wrapped))
        loaded = load_results(json_path)
        self.assertEqual([item["id"] for item in loaded], ["alpha", "beta"])

        jsonl = "\n".join([
            json.dumps(record("one", text_result("1"))),
            json.dumps(text_result("2")),
        ]) + "\n"
        jsonl_path = self.write("rows.jsonl", jsonl)
        loaded = load_results(jsonl_path)
        self.assertEqual([item["id"] for item in loaded], ["one", "line-2"])

    def test_jsonl_preserves_unicode_separators_inside_strings(self):
        first = text_result("a\u0085b\u2028c\u2029d")
        second = text_result("next")
        rows = json.dumps(first, ensure_ascii=False) + "\r\n\r\n" + json.dumps(second)
        for name in ("rows.jsonl", "autodetect.json"):
            with self.subTest(name=name):
                self.assertEqual(load_results(self.write(name, rows)), [
                    record("line-1", first),
                    record("line-3", second),
                ])

    def test_jsonrpc_wrapper_is_unwrapped(self):
        payload = {
            "jsonrpc": "2.0",
            "id": 7,
            "result": text_result("rpc"),
        }
        path = self.write("rpc.json", json.dumps(payload))
        loaded = load_results(path)
        self.assertEqual(loaded[0]["id"], 7)
        self.assertEqual(loaded[0]["result"]["content"][0]["text"], "rpc")

    def test_rpc_reordering_cannot_create_or_hide_a_regression(self):
        a, b = rpc("read-A"), rpc("read-B", "partial [truncated]")
        path = self.write("base.json", json.dumps({"schema": MATRIX_SCHEMA, "results": [a, b]}))
        base = load_results(path)
        self.assertEqual([row["id"] for row in base], ["read-A", "read-B"])
        swapped = load_results(self.write("swap.jsonl", json.dumps(b) + "\n\n" + json.dumps(a)))
        self.assertEqual(compare_records(base, swapped), compare_records(base, base))
        self.assertEqual(compare_records(base, swapped)["regressions"], [])

        changed = [rpc("read-B"), rpc("read-A", "partial [truncated]")]
        current = load_results(self.write("changed.json", json.dumps(changed)))
        report = compare_records(base, current)
        self.assertEqual(report["status"], "REGRESSION")
        self.assertEqual([(r["id"], r["kind"]) for r in report["regressions"]], [
            ("read-A", "profile_regressed"), ("read-A", "unexpected_truncation"),
        ])
        self.assertEqual(report, compare_records(base[::-1], current[::-1]))

    def test_rpc_typed_ids_and_exact_integers(self):
        ids = ["7", 7, 0, -11, 9007199254740993, 9007199254740992, "A" * 64]
        rows = [rpc(key) for key in ids]
        base = load_results(self.write("base.json", json.dumps(rows)))
        self.assertEqual([row["id"] for row in base], ids)
        now = load_results(self.write("now.json", json.dumps(rows[::-1])))
        self.assertEqual(compare_records(base, now), compare_records(base, base))
        # A change of ID type must not silently match the old result.
        self.assertEqual(compare_records(base[1:2], base[:1])["regressions"], [
            {"id": 7, "kind": "dropped_envelope", "reason": "missing_in_current"},
        ])

    def test_rpc_integer_forms_are_exact_and_bounded(self):
        for token, expected in [
            ("-0", 0), ("7.0", 7), ("0.007e3", 7), ("-120e-1", -12),
            ("1e63", 10**63), ("-1e62", -(10**62)),
        ]:
            with self.subTest(token=token):
                raw = '{"jsonrpc":"2.0","id":' + token + ',"result":{}}'
                key = load_results(self.write("rpc.json", raw))[0]["id"]
                self.assertIs(type(key), int)
                self.assertEqual(key, expected)

    def test_rpc_duplicate_ids_in_json_and_jsonl(self):
        for left, right in [
            (rpc("read-A"), rpc("read-A", "different")),
            (rpc("read-A"), record("read-A", text_result())),
            (rpc(7), rpc(7.0)), (rpc(0), rpc(-0.0)),
        ]:
            for name, raw in [("rows.json", json.dumps([left, right])),
                              ("rows.jsonl", json.dumps(left) + "\n" + json.dumps(right))]:
                with self.subTest(name=name, key=left["id"]):
                    with self.assertRaisesRegex(MatrixInvalid, "^duplicate_id$"):
                        load_results(self.write(name, raw))

    def test_rpc_missing_and_null_keep_positional_ids(self):
        rows = [{"jsonrpc": "2.0", "result": text_result()}, rpc(None)]
        data = json.dumps(rows[0]) + "\n\n" + json.dumps(rows[1])
        self.assertEqual([r["id"] for r in load_results(self.write("r.json", json.dumps(rows)))],
                         ["item-1", "item-2"])
        self.assertEqual([r["id"] for r in load_results(self.write("r.jsonl", data))],
                         ["line-1", "line-3"])
        with self.assertRaisesRegex(MatrixInvalid, "^duplicate_id$"):
            load_results(self.write("collision.json", json.dumps([rows[0], rpc("item-1")])))

    def test_rpc_unsafe_or_invalid_id_rejected_without_echo(self):
        for key in [False, True, {}, [], 1.5, "", "x" * 65, "a\nb", "../private", "á", "a|b"]:
            with self.subTest(key=key):
                with self.assertRaisesRegex(MatrixInvalid, "^result_id$"):
                    load_results(self.write("bad.json", json.dumps(rpc(key))))
        for token in ["1.0000000000000000001", "1e64", "-1e63", "1e9999999999999999", "1e" + "9" * 5000, "8" * 65]:
            raw = '{"jsonrpc":"2.0","id":' + token + ',"result":{}}'
            with self.assertRaisesRegex(MatrixInvalid, "^result_id$"):
                load_results(self.write("bad.json", raw))
        with self.assertRaisesRegex(MatrixInvalid, "^result_id$"):
            load_results(self.write("plain.json", json.dumps(record(7, text_result()))))

    def test_fixture_id_takes_precedence_over_nested_rpc_id(self):
        wrapped = record("case-A", rpc("transport"))
        self.assertEqual(load_results(self.write("nested.json", json.dumps(wrapped))),
                         [record("case-A", text_result())])
        del wrapped["id"]
        self.assertEqual(load_results(self.write("nested.json", json.dumps(wrapped))),
                         [record("transport", text_result())])

    def test_invalid_rpc_does_not_bypass_shape_checks_as_a_plain_record(self):
        for row in [dict(rpc("id"), jsonrpc="1.0"), dict(rpc("id"), result=[])]:
            with self.assertRaisesRegex(MatrixInvalid, "^result_shape$"):
                load_results(self.write("rpc.json", json.dumps(row)))

    def test_library_rejects_invalid_normalized_ids_without_echo(self):
        for key in [None, False, [], {}, "../private", 10**1000]:
            with self.assertRaisesRegex(MatrixInvalid, "^result_id$"):
                evaluate_records([record(key, text_result())])

    def test_compare_rejects_duplicate_records_before_indexing(self):
        rows = [record("same", text_result()), record("same", text_result("[truncated]"))]
        for base, now in [(rows, rows[:1]), (rows[:1], rows)]:
            with self.assertRaisesRegex(MatrixInvalid, "^duplicate_id$"):
                compare_records(base, now)

    def test_symlink_and_oversize_are_invalid(self):
        target = self.write("real.json", json.dumps(text_result()))
        link = self.dir / "link.json"
        link.symlink_to(target)
        with self.assertRaises(MatrixInvalid) as raised:
            load_results(link)
        self.assertEqual(str(raised.exception), "unreadable_or_unsafe")

        huge = self.write("huge.json", b"{" + b" " * 1_048_576)
        with self.assertRaises(MatrixInvalid) as raised:
            load_results(huge)
        self.assertEqual(str(raised.exception), "size_limit")

    def test_compare_detects_profile_regression_and_content_drift(self):
        baseline = [record("weather", text_result('{"t":1}', structuredContent={"t": 1}))]
        current = [record("weather", text_result("[1]", structuredContent=[1]))]
        report = compare_records(baseline, current)
        kinds = {(item["kind"], item.get("profile"), item.get("reason")) for item in report["regressions"]}
        self.assertEqual(report["status"], "REGRESSION")
        self.assertIn(("profile_regressed", "spec-2025-11-25", "structured_not_object"), kinds)
        self.assertTrue(any(item["kind"] == "content_type_drift" or item["kind"] == "structured_type_drift" for item in report["regressions"]))

    def test_compare_detects_dropped_envelope_and_unexpected_truncation(self):
        baseline = [
            record("keep", text_result("full payload")),
            record("gone", text_result("present")),
        ]
        current = [record("keep", text_result("full payload [truncated]"))]
        report = compare_records(baseline, current)
        kinds = {item["kind"] for item in report["regressions"]}
        self.assertIn("dropped_envelope", kinds)
        self.assertIn("unexpected_truncation", kinds)
        self.assertEqual(report["status"], "REGRESSION")

    def test_identical_compatible_sets_have_no_regressions(self):
        rows = [record("plain", text_result("same"))]
        report = compare_records(rows, rows)
        self.assertEqual(report["status"], "COMPATIBLE")
        self.assertEqual(report["regressions"], [])

    def test_reports_never_copy_payload_or_secret_values(self):
        secret = "CANARY-SECRET-TOKEN-xyz"
        envelope = text_result(secret, structuredContent={"token": secret})
        report = evaluate_records([record("canary", envelope)])
        dumped = json.dumps(report)
        self.assertNotIn(secret, dumped)
        self.assertNotIn("structuredContent", dumped)
        self.assertNotIn(str(self.dir), dumped)


if __name__ == "__main__":
    unittest.main()
