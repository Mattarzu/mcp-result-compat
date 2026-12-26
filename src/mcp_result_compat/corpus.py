"""Built-in versioned regression corpus and compatibility-matrix validator."""
import argparse
import os
from pathlib import Path
import sys

from mcp_result_compat.codec import InvalidFixture, SAFE_ID, parse_json, read_file
from mcp_result_compat.matrix import (
    MATRIX_SCHEMA,
    MAX_MATRIX_BYTES,
    PROFILE_IDS,
    MatrixInvalid,
    evaluate_records,
    records_from_value,
)
from mcp_result_compat.report import REPORT_FORMATS, render_report

CORPUS_SCHEMA = "mcp-result-corpus/v1"
CORPUS_ID = "mcp-result-corpus"
CORPUS_VERSION = "1.0.0"
CASE_KINDS = frozenset({"interop", "breaking", "malformed"})
MAX_CORPUS_CASES = 200
DEFAULT_CORPUS = Path(__file__).resolve().parent / "data" / "corpus_v1.json"


class CorpusInvalid(ValueError):
    """Carries a constant reason code, never data from the input."""


def _invalid(reason):
    raise CorpusInvalid(reason)


def default_corpus_path():
    return DEFAULT_CORPUS


def _decode(data):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        _invalid("invalid_json")


def _parse(text):
    try:
        return parse_json(text)
    except InvalidFixture as exc:
        _invalid(str(exc))


def load_corpus(path=None):
    target = default_corpus_path() if path is None else Path(path)
    try:
        data = read_file(target, MAX_MATRIX_BYTES)
    except InvalidFixture as exc:
        reason = str(exc)
        if reason in {"unsafe_path", "not_regular"}:
            _invalid("unreadable_or_unsafe")
        _invalid(reason)
    except OSError:
        _invalid("unreadable_or_unsafe")
    document = _parse(_decode(data))
    return _validate_document(document)


def _validate_document(document):
    if not isinstance(document, dict) or set(document) != {
        "schema", "corpus", "version", "profiles", "cases",
    }:
        _invalid("corpus_shape")
    if document["schema"] != CORPUS_SCHEMA or document["corpus"] != CORPUS_ID:
        _invalid("corpus_shape")
    if document["version"] != CORPUS_VERSION:
        _invalid("corpus_version")
    if document["profiles"] != list(PROFILE_IDS):
        _invalid("corpus_profiles")
    cases = document["cases"]
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_CORPUS_CASES:
        _invalid("case_limit" if cases else "no_cases")
    seen = set()
    normalized = []
    for case in cases:
        item = _validate_case(case)
        if item["id"] in seen:
            _invalid("duplicate_id")
        seen.add(item["id"])
        normalized.append(item)
    normalized.sort(key=lambda item: item["id"])
    return {
        "schema": CORPUS_SCHEMA,
        "corpus": CORPUS_ID,
        "version": CORPUS_VERSION,
        "profiles": list(PROFILE_IDS),
        "cases": normalized,
    }


def _validate_case(case):
    if not isinstance(case, dict):
        _invalid("case_shape")
    required = {"id", "kind", "expect"}
    if not required <= case.keys():
        _invalid("case_shape")
    extra = set(case) - required - {"result", "raw"}
    if extra:
        _invalid("case_shape")
    key = case["id"]
    kind = case["kind"]
    if not isinstance(key, str) or not SAFE_ID.fullmatch(key):
        _invalid("case_id")
    if kind not in CASE_KINDS:
        _invalid("case_kind")
    has_result = "result" in case
    has_raw = "raw" in case
    if has_result == has_raw:
        _invalid("case_shape")
    if has_result and not isinstance(case["result"], dict):
        _invalid("case_shape")
    if has_raw and not isinstance(case["raw"], str):
        _invalid("case_shape")
    expect = _validate_expect(case["expect"], kind)
    item = {"id": key, "kind": kind, "expect": expect}
    if has_result:
        item["result"] = case["result"]
    else:
        item["raw"] = case["raw"]
    return item


def _validate_expect(expect, kind):
    if not isinstance(expect, dict) or "status" not in expect:
        _invalid("expect_shape")
    status = expect["status"]
    if kind == "malformed":
        if set(expect) != {"status", "reason"} or status != "INVALID":
            _invalid("expect_shape")
        if not isinstance(expect["reason"], str) or not expect["reason"]:
            _invalid("expect_shape")
        return {"status": "INVALID", "reason": expect["reason"]}
    if set(expect) != {"status", "profiles"}:
        _invalid("expect_shape")
    if status not in {"COMPATIBLE", "INCOMPATIBLE"}:
        _invalid("expect_shape")
    profiles = expect["profiles"]
    if not isinstance(profiles, dict) or set(profiles) != set(PROFILE_IDS):
        _invalid("expect_shape")
    frozen = {}
    for profile in PROFILE_IDS:
        finding = profiles[profile]
        if not isinstance(finding, dict) or set(finding) != {"status", "reason"}:
            _invalid("expect_shape")
        if finding["status"] not in {"COMPATIBLE", "INCOMPATIBLE"}:
            _invalid("expect_shape")
        if not isinstance(finding["reason"], str) or not finding["reason"]:
            _invalid("expect_shape")
        frozen[profile] = {"status": finding["status"], "reason": finding["reason"]}
    return {"status": status, "profiles": frozen}


def _observe_raw(raw):
    try:
        value = _parse(raw)
        records = records_from_value(value)
        report = evaluate_records(records)
    except CorpusInvalid as exc:
        return {"status": "INVALID", "reason": str(exc)}
    except MatrixInvalid as exc:
        return {"status": "INVALID", "reason": str(exc)}
    if len(report["results"]) != 1:
        return {"status": "INVALID", "reason": "result_shape"}
    row = report["results"][0]
    return {
        "status": row["status"],
        "profiles": {item["id"]: {"status": item["status"], "reason": item["reason"]} for item in row["profiles"]},
    }


def _observe_result(result):
    report = evaluate_records([{"id": "case", "result": result}])
    row = report["results"][0]
    return {
        "status": row["status"],
        "profiles": {item["id"]: {"status": item["status"], "reason": item["reason"]} for item in row["profiles"]},
    }


def _case_finding(case, observed):
    expect = case["expect"]
    if expect["status"] == "INVALID":
        if observed.get("status") == "INVALID" and observed.get("reason") == expect["reason"]:
            return {"id": case["id"], "kind": case["kind"], "status": "PASS", "reason": "ok"}
        return {
            "id": case["id"],
            "kind": case["kind"],
            "status": "FAIL",
            "reason": "malformed_mismatch",
        }
    if observed.get("status") == "INVALID":
        return {"id": case["id"], "kind": case["kind"], "status": "FAIL", "reason": "unexpected_invalid"}
    for profile in PROFILE_IDS:
        actual = observed["profiles"][profile]
        wanted = expect["profiles"][profile]
        if actual != wanted:
            return {
                "id": case["id"],
                "kind": case["kind"],
                "status": "FAIL",
                "reason": "profile_mismatch",
                "profile": profile,
            }
    if observed["status"] != expect["status"]:
        return {"id": case["id"], "kind": case["kind"], "status": "FAIL", "reason": "status_mismatch"}
    return {"id": case["id"], "kind": case["kind"], "status": "PASS", "reason": "ok"}


def validate_corpus(document=None):
    """Evaluate the frozen corpus against the current matrix profiles."""
    corpus = load_corpus() if document is None else _validate_document(document)
    findings = []
    for case in corpus["cases"]:
        if "raw" in case:
            observed = _observe_raw(case["raw"])
        else:
            observed = _observe_result(case["result"])
        findings.append(_case_finding(case, observed))
    findings.sort(key=lambda item: item["id"])
    failed = sum(1 for item in findings if item["status"] == "FAIL")
    passed = len(findings) - failed
    return {
        "schema": CORPUS_SCHEMA,
        "mode": "corpus",
        "corpus": corpus["corpus"],
        "version": corpus["version"],
        "status": "REGRESSION" if failed else "COMPATIBLE",
        "profiles": list(PROFILE_IDS),
        "matrix_schema": MATRIX_SCHEMA,
        "counts": {"PASS": passed, "FAIL": failed},
        "cases": findings,
    }


def invalid_report(reason):
    return {
        "schema": CORPUS_SCHEMA,
        "mode": "corpus",
        "status": "INVALID",
        "reason": reason,
        "cases": [],
    }


def _silence_stdout():
    try:
        sys.stdout.close()
    except OSError:
        pass
    try:
        sys.stdout = open(os.devnull, "w")
    except OSError:
        pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CorpusInvalid("invalid_arguments")


def _emit(report, fmt):
    try:
        print(render_report(report, fmt))
        sys.stdout.flush()
    except OSError:
        _silence_stdout()


def main(argv=None):
    parser = _Parser(
        description="Validate the built-in MCP compatibility regression corpus.",
        add_help=True,
        allow_abbrev=False,
    )
    parser.add_argument("--corpus", dest="corpus_path", help="Optional corpus path; defaults to the built-in v1 corpus.")
    parser.add_argument("--format", choices=REPORT_FORMATS, default="json")
    try:
        args = parser.parse_args(argv)
        fmt = args.format
        report = validate_corpus(load_corpus(args.corpus_path))
    except CorpusInvalid as exc:
        report = invalid_report(str(exc))
        fmt = "json"
    except (MatrixInvalid, InvalidFixture, OSError, ValueError):
        report = invalid_report("unreadable_or_unsafe")
        fmt = "json"
    code = 0 if report["status"] == "COMPATIBLE" else (2 if report["status"] == "INVALID" else 1)
    _emit(report, fmt)
    return code
