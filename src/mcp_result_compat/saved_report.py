"""Validate v1 reports before re-export. Never forward free-form input fields."""
from collections import Counter

from mcp_result_compat import corpus, matrix
from mcp_result_compat.codec import JsonNumber, SAFE_ID
from mcp_result_compat.matrix import MatrixInvalid


# A saved report has no envelopes to evaluate. Only the reason codes produced
# by each profile can appear in its findings.
_BLOCK_ERRORS = {
    "missing_content", "content_not_array", "invalid_content_block", "is_error_not_boolean",
}
_MODERN_ERRORS = _BLOCK_ERRORS | {"unknown_content_type"}
_PROFILE_ERRORS = {
    "legacy-2024-11-05": _MODERN_ERRORS | {"unsupported_content_type", "structured_forbidden"},
    "spec-2025-11-25": _MODERN_ERRORS | {"structured_not_object"},
    "spec-2026-07-28": _MODERN_ERRORS | {"result_type_not_complete"},
    "client-strict": _MODERN_ERRORS | {
        "unknown_field", "is_error_required", "structured_not_object", "missing_text_fallback",
    },
    "client-text-only": _BLOCK_ERRORS | {"non_text_content"},
    "client-size-capped": _MODERN_ERRORS | {"block_limit", "truncated_content", "text_limit"},
    "json-utf8-safe": {"unsafe_unicode"},
    "client-json-fallback": _MODERN_ERRORS | {
        "missing_text_fallback", "invalid_json_fallback", "json_fallback_mismatch",
    },
}

_INPUT_ERRORS = {
    "invalid_arguments", "invalid_json", "duplicate_key", "size_limit", "unreadable_or_unsafe",
    "duplicate_id",
}
_MATRIX_ERRORS = _INPUT_ERRORS | {
    "fixture_shape", "result_shape", "result_id", "missing_id", "no_results", "record_limit",
    "invalid_profiles", "unknown_profile", "duplicate_profile", "report_shape", "report_counts",
}
_CORPUS_ERRORS = _INPUT_ERRORS | {
    "corpus_shape", "corpus_version", "corpus_profiles", "case_limit", "no_cases",
    "case_shape", "case_id", "case_kind", "expect_shape",
}


def _require(condition, reason="report_shape"):
    if not condition:
        raise MatrixInvalid(reason)


def _fields(value, *names):
    _require(isinstance(value, dict) and value.keys() == set(names))


def _check_findings(row, profiles):
    findings = row["profiles"]
    _require(isinstance(findings, list) and len(findings) == len(profiles))
    remaining = set(profiles)
    for finding in findings:
        _fields(finding, "id", "status", "reason")
        profile, reason = finding["id"], finding["reason"]
        _require(isinstance(profile, str) and profile in remaining)
        remaining.remove(profile)
        if reason == "ok":
            _require(finding["status"] == "COMPATIBLE")
        else:
            _require(isinstance(reason, str) and reason in _PROFILE_ERRORS[profile])
            _require(finding["status"] == "INCOMPATIBLE")
    _require(row["status"] == matrix.compatibility_status(findings))


def _results(section, profiles):
    rows = section["results"]
    _require(isinstance(rows, list) and 1 <= len(rows) <= matrix.MAX_RECORDS)
    by_id = {}
    for row in rows:
        _fields(row, "id", "status", "profiles")
        key = matrix.normalize_result_id(row["id"], allow_integer=True)
        _require(key not in by_id, "duplicate_id")
        row["id"] = key
        by_id[key] = row
        _check_findings(row, profiles)
    _require(section["status"] == matrix.compatibility_status(rows))
    return by_id


def _regressions(items, baseline, current, profiles):
    _require(isinstance(items, list))
    # Consume each required transition exactly once, independently of ordering.
    expected = {
        (item["id"], item["kind"], item.get("profile")): item
        for item in matrix.result_regressions(baseline, current, profiles)
    }
    structural = set()
    for item in items:
        _require(isinstance(item, dict) and "id" in item)
        key = matrix.normalize_result_id(item["id"], allow_integer=True)
        item["id"] = key
        kind, profile = item.get("kind"), item.get("profile")
        _require(isinstance(kind, str) and (profile is None or isinstance(profile, str)))
        if kind in matrix.STRUCTURAL_REASONS:
            _fields(item, "id", "kind", "reason")
            _require(key in baseline and key in current and (key, kind) not in structural)
            _require(item["reason"] == matrix.STRUCTURAL_REASONS[kind])
            structural.add((key, kind))
        else:
            _require(expected.pop((key, kind, profile), None) == item)
    _require(not expected)


def _matrix_report(report):
    profiles = report.get("profiles")
    _require(isinstance(profiles, list) and 1 <= len(profiles) <= len(matrix.AVAILABLE_PROFILE_IDS))
    _require(all(isinstance(p, str) and p in _PROFILE_ERRORS for p in profiles))
    _require(len(set(profiles)) == len(profiles))
    if report["mode"] == "matrix":
        _fields(report, "schema", "mode", "profiles", "status", "results")
        _results(report, profiles)
        return
    _fields(report, "schema", "mode", "profiles", "status", "baseline", "current", "regressions")
    for side in ("baseline", "current"):
        _fields(report[side], "status", "results")
    baseline = _results(report["baseline"], profiles)
    current = _results(report["current"], profiles)
    _regressions(report["regressions"], baseline, current, profiles)
    status = matrix.comparison_status(report["regressions"], report["current"]["status"])
    _require(report["status"] == status)


def _check_case(case):
    _require(isinstance(case, dict))
    reason = case.get("reason")
    if reason == "profile_mismatch":
        _fields(case, "id", "kind", "status", "reason", "profile")
        _require(case["profile"] in matrix.PROFILE_IDS)
    else:
        _fields(case, "id", "kind", "status", "reason")
    key, kind = case["id"], case["kind"]
    _require(isinstance(key, str) and SAFE_ID.fullmatch(key))
    _require(isinstance(kind, str) and kind in corpus.CASE_KINDS)
    _require(case["status"] in ("PASS", "FAIL"), "report_counts")
    if reason == "ok":
        _require(case["status"] == "PASS")
    else:
        _require(case["status"] == "FAIL")
        if kind == "malformed":
            _require(reason == "malformed_mismatch")
        else:
            _require(reason in ("profile_mismatch", "unexpected_invalid", "status_mismatch"))


def _corpus_report(report):
    _fields(report, "schema", "mode", "corpus", "version", "profiles", "matrix_schema",
            "status", "cases", "counts")
    _require(report["corpus"] == corpus.CORPUS_ID and report["version"] == corpus.CORPUS_VERSION)
    _require(report["matrix_schema"] == matrix.MATRIX_SCHEMA)
    _require(report["profiles"] == list(matrix.PROFILE_IDS))
    cases = report["cases"]
    _require(isinstance(cases, list) and 1 <= len(cases) <= corpus.MAX_CORPUS_CASES)
    seen = set()
    for case in cases:
        _check_case(case)
        _require(case["id"] not in seen, "duplicate_id")
        seen.add(case["id"])

    counts = report["counts"]
    actual = Counter(case["status"] for case in cases)
    _require(isinstance(counts, dict) and counts.keys() == {"PASS", "FAIL"}, "report_counts")
    digits = len(str(corpus.MAX_CORPUS_CASES))
    for name, token in counts.items():
        _require(isinstance(token, JsonNumber), "report_counts")
        _require(token.bounded_integer(digits) == actual[name], "report_counts")
        counts[name] = actual[name]
    _require(report["status"] == ("REGRESSION" if actual["FAIL"] else "COMPATIBLE"))


def as_saved_report(value):
    """Return None for fixtures. Restore numeric tokens only in IDs and counts."""
    if not isinstance(value, dict):
        return None
    schema, mode = value.get("schema"), value.get("mode")
    is_matrix = schema == matrix.MATRIX_SCHEMA and mode in ("matrix", "compare")
    is_corpus = schema == corpus.CORPUS_SCHEMA and mode == "corpus"
    if not (is_matrix or is_corpus):
        # A matrix fixture also has a schema and results, but no report header.
        # Don't reinterpret a damaged report as a fresh tool result.
        if "result" in value or "content" in value:
            return None
        if schema in (matrix.MATRIX_SCHEMA, corpus.CORPUS_SCHEMA):
            _require("mode" not in value and "status" not in value)
        elif mode in ("matrix", "compare", "corpus"):
            _require("status" not in value)
        return None
    if value.get("status") == "INVALID":
        reason = value.get("reason")
        _require(isinstance(reason, str))
        if is_matrix:
            _require(reason in _MATRIX_ERRORS and value == matrix.invalid_report(reason))
        else:
            _require(reason in _CORPUS_ERRORS and value == corpus.invalid_report(reason))
    elif is_matrix:
        _matrix_report(value)
    else:
        _corpus_report(value)
    return value
