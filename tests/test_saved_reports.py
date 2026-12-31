"""Exercise the saved-report boundary through the same CLI in all formats."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from mcp_result_compat import corpus, matrix
from mcp_result_compat.commands import report_main
from mcp_result_compat.report import REPORT_FORMATS, render_report

CANARY = "synthetic-private-value"
FALLBACK = "client-json-fallback"


def record(key, text="1"):
    return {"id": key, "result": {
        "content": [{"type": "text", "text": text}],
        "structuredContent": 1,
        "isError": False,
    }}


class SavedReports(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "saved.json"

    def export(self, report, fmt, code):
        self.path.write_text(json.dumps(report), encoding="utf-8")
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            actual = report_main([str(self.path), "--format", fmt])
        self.assertEqual((actual, err.getvalue()), (code, ""))
        self.assertNotIn(CANARY, out.getvalue())
        self.assertNotIn(str(self.path), out.getvalue())
        return out.getvalue()

    def reject(self, report, reason="report_shape"):
        for fmt in REPORT_FORMATS:
            with self.subTest(fmt=fmt):
                self.assertEqual(json.loads(self.export(report, fmt, 2)), matrix.invalid_report(reason))

    def round_trip(self, report, code):
        for fmt in REPORT_FORMATS:
            with self.subTest(fmt=fmt):
                self.assertEqual(self.export(report, fmt, code), render_report(report, fmt) + "\n")

    def test_all_profiles_round_trip_on_corpus_envelopes(self):
        records = []
        for case in corpus.load_corpus()["cases"]:
            if case["kind"] == "malformed":
                continue
            result = case["result"] if "result" in case else json.loads(case["raw"])
            records.append({"id": case["id"], "result": result})
        profiles = matrix.AVAILABLE_PROFILE_IDS
        self.round_trip(matrix.evaluate_records(records, profiles=profiles), 1)
        baseline = [record(row["id"]) for row in records]
        self.round_trip(matrix.compare_records(baseline, records, profiles=profiles), 1)

    def test_report_headers_are_distinct_from_fixture_metadata(self):
        for report in (corpus.validate_corpus(), matrix.evaluate_records([record(1)])):
            for key in ("mode", "schema"):
                changed = report.copy()
                del changed[key]
                self.reject(changed)
        row = {"id": "tool", "result": {"content": [], "isError": False}}
        expected = matrix.evaluate_records([row])
        for fixture in ({"schema": matrix.MATRIX_SCHEMA, "results": [row]},
                        {**row, "mode": "matrix", "status": "complete"}):
            self.assertEqual(json.loads(self.export(fixture, "json", 0)), expected)

    def test_saved_result_limit(self):
        report = matrix.evaluate_records([record(i) for i in range(matrix.MAX_RECORDS)],
                                         profiles=[FALLBACK])
        self.round_trip(report, 0)
        report["results"].append({**report["results"][0], "id": matrix.MAX_RECORDS})
        self.reject(report)
        report["results"] = []
        self.reject(report)

    def test_matrix_status_must_follow_each_finding(self):
        report = matrix.evaluate_records([record(7, "2")], profiles=[FALLBACK])
        self.round_trip(report, 1)
        row = report["results"][0]
        for node in (report, row, row["profiles"][0]):
            with self.subTest(node=list(node)):
                node["status"] = "COMPATIBLE"
                self.reject(report)
                node["status"] = "INCOMPATIBLE"
        row["profiles"][0]["reason"] = "unsafe_unicode"
        self.reject(report)

    def test_matrix_requires_exact_profile_coverage_and_shape(self):
        report = matrix.evaluate_records([record("case")])
        profiles = report["results"][0]["profiles"]
        for bad in (None, {}, [], profiles[:-1], profiles + profiles[:1],
                    [profiles[0]] * len(profiles), [None] + profiles[1:]):
            report["results"][0]["profiles"] = bad
            self.reject(report)
        report["results"][0]["profiles"] = profiles
        for bad in ([], [CANARY], [profiles[0]["id"]] * 2, [{}]):
            report["profiles"] = bad
            self.reject(report)

    def test_no_free_form_data_or_missing_fields_in_exports(self):
        report = matrix.evaluate_records([record("case")])
        row = report["results"][0]
        finding = row["profiles"][0]
        for node in (report, row, finding):
            node["payload"] = CANARY
            self.reject(report)
            del node["payload"]
        for key in ("id", "status", "reason"):
            original = finding.pop(key)
            self.reject(report)
            finding[key] = CANARY
            self.reject(report)
            finding[key] = original
        del row["profiles"]
        self.reject(report)

    def test_comparison_rederives_dropped_new_and_regressed_results(self):
        report = matrix.compare_records(
            [record(7), record("7")], [record(7, "2"), record("new", "3")],
            profiles=[FALLBACK],
        )
        self.round_trip(report, 1)
        self.assertEqual({item["kind"] for item in report["regressions"]},
                         {"profile_regressed", "dropped_envelope", "new_failing_envelope"})
        for i in range(3):
            changed = deepcopy(report)
            del changed["regressions"][i]
            self.reject(changed)
        for key, value in (("id", "7"), ("profile", "client-strict"),
                           ("reason", "invalid_json_fallback"), ("kind", [])):
            changed = deepcopy(report)
            item = next(r for r in changed["regressions"] if r["kind"] == "profile_regressed")
            item[key] = value
            self.reject(changed)
        report["regressions"] = []
        report["status"] = "INCOMPATIBLE"
        self.reject(report)

    def test_comparison_status_including_preexisting_failures(self):
        failed = [record(7, "2")]
        good = [record(7)]
        for before, after, code in ((failed, good, 0), (failed, failed, 1), (good, failed, 1)):
            report = matrix.compare_records(before, after, profiles=[FALLBACK])
            self.round_trip(report, code)
            for node in (report, report["baseline"], report["current"]):
                original = node["status"]
                node["status"] = "INCOMPATIBLE" if original == "COMPATIBLE" else "COMPATIBLE"
                self.reject(report)
                node["status"] = original

    def test_structural_changes_require_shared_ids_unique_kinds_and_fixed_reasons(self):
        before, after = record(9), record(9)
        after["result"] = {"content": [], "structuredContent": [], "truncated": True}
        report = matrix.compare_records([before], [after], profiles=["spec-2026-07-28"])
        self.assertEqual(len(report["regressions"]), 3)
        self.round_trip(report, 1)
        for key, value in (("id", "9"), ("reason", CANARY), ("kind", "dropped_envelope"),
                           ("profile", None)):
            changed = deepcopy(report)
            changed["regressions"][0][key] = value
            self.reject(changed)
        report["regressions"].append(report["regressions"][0])
        self.reject(report)

    def test_corpus_reconciles_failures_even_when_counts_are_correct(self):
        document = corpus.load_corpus()
        case = next(c for c in document["cases"] if c["kind"] == "interop")
        case["expect"]["profiles"]["client-strict"]["reason"] = "changed"
        report = corpus.validate_corpus(document)
        self.round_trip(report, 1)
        report["status"] = "COMPATIBLE"
        self.reject(report)
        report["status"] = "REGRESSION"
        failed = next(c for c in report["cases"] if c["status"] == "FAIL")
        for key, value in (("id", "bad/id"), ("kind", {}), ("reason", "ok"),
                           ("profile", FALLBACK), ("payload", CANARY)):
            original = failed.copy()
            failed[key] = value
            self.reject(report)
            failed.clear()
            failed.update(original)
        del failed["profile"]
        self.reject(report)

    def test_corpus_metadata_and_ids(self):
        report = corpus.validate_corpus()
        for key in ("corpus", "matrix_schema", "version", "profiles"):
            changed = deepcopy(report)
            changed[key] = CANARY
            self.reject(changed)
        report["cases"][0]["id"] = report["cases"][1]["id"]
        self.reject(report, "duplicate_id")

    def test_invalid_reports_stay_json_and_cannot_carry_payloads(self):
        for report in (matrix.invalid_report("missing_id"), corpus.invalid_report("case_kind")):
            self.round_trip(report, 2)
            report["extra"] = CANARY
            self.reject(report)
            del report["extra"]
            report["reason"] = CANARY
            self.reject(report)
