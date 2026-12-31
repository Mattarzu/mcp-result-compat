"""Offline compatibility matrix and baseline comparator for MCP tool results."""
import argparse
from functools import lru_cache
from io import StringIO
import os
import sys

from mcp_result_compat.codec import (
    InvalidFixture, JsonNumber, SAFE_ID, json_number_key, parse_json, read_file,
)
from mcp_result_compat.report import (
    REPORT_FORMATS,
    markdown_cell as render_markdown_cell,
    render_matrix_markdown,
    render_report,
)

MATRIX_SCHEMA = "mcp-result-matrix/v1"
MAX_MATRIX_BYTES = 1_048_576
MAX_RECORDS = 500
MAX_ID_CHARS = 64
TEXT_LIMIT = 8_192
MAX_BLOCKS = 32
TRUNCATION_MARKERS = ("[truncated]", "(truncated)", "...truncated", "…[truncated]")
PROFILE_IDS = (
    "legacy-2024-11-05",
    "spec-2025-11-25",
    "spec-2026-07-28",
    "client-strict",
    "client-text-only",
    "client-size-capped",
    "json-utf8-safe",
)
# PROFILE_IDS is also the frozen v1 corpus policy. Extra clients are opt-in.
AVAILABLE_PROFILE_IDS = PROFILE_IDS + ("client-json-fallback",)
LEGACY_TYPES = frozenset({"text", "image", "resource"})
MODERN_TYPES = frozenset({"text", "image", "audio", "resource", "resource_link"})
STRICT_FIELDS = frozenset({"content", "structuredContent", "isError", "_meta", "resultType"})


class MatrixInvalid(ValueError):
    """Carries a constant reason code, never data from the input."""


def _invalid(reason):
    raise MatrixInvalid(reason)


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


def normalize_result_id(value, fallback=None, *, allow_integer=False):
    """Share exact ID handling between fixtures and saved matrix reports."""
    if allow_integer and isinstance(value, JsonNumber):
        value = value.bounded_integer(MAX_ID_CHARS)
        if value is None:
            _invalid("result_id")
    if value is None and fallback is not None:
        return fallback
    if allow_integer and type(value) is int:
        # Count the minus sign and never stringify an unbounded caller-supplied int.
        if -(10 ** (MAX_ID_CHARS - 1)) < value < 10 ** MAX_ID_CHARS:
            return value
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        _invalid("result_id")
    return value


def _id_key(value):
    # Keep numeric and textual IDs distinct, including 7 and "7".
    return (isinstance(value, str), value)


def _index_records(records):
    """Index validated records without silently overwriting a duplicate."""
    by_id = {}
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("result"), dict):
            _invalid("result_shape")
        key = normalize_result_id(record.get("id"), allow_integer=True)
        if key in by_id:
            _invalid("duplicate_id")
        by_id[key] = record["result"]
    return by_id


def _unwrap_envelope(value):
    if not isinstance(value, dict):
        _invalid("result_shape")
    if "jsonrpc" in value:
        if value.get("jsonrpc") != "2.0" or not isinstance(value.get("result"), dict):
            _invalid("result_shape")
        return value.get("id"), value["result"]
    if "result" in value and "content" not in value:
        result = value["result"]
        if not isinstance(result, dict):
            _invalid("result_shape")
        if "id" not in value and set(value) != {"result"}:
            _invalid("result_shape")
        return value.get("id"), result
    if "id" in value and "content" in value:
        return value["id"], {key: item for key, item in value.items() if key != "id"}
    return value.get("id"), value


def _as_record(value, fallback_id):
    record_id, result = _unwrap_envelope(value)
    from_rpc = "jsonrpc" in value
    if not from_rpc and result.get("jsonrpc") == "2.0":
        rpc_id, result = _unwrap_envelope(result)
        # An explicit fixture label is stable across different transport IDs.
        if record_id is None:
            record_id = rpc_id
            from_rpc = True
    if record_id is None and fallback_id is None:
        _invalid("missing_id")
    key = normalize_result_id(record_id, fallback_id, allow_integer=from_rpc)
    return {"id": key, "result": result}


def _records_from_json(value, require_id):
    if isinstance(value, list):
        items = value
    elif isinstance(value, dict) and value.get("schema") == MATRIX_SCHEMA:
        if set(value) != {"schema", "results"} or not isinstance(value["results"], list):
            _invalid("fixture_shape")
        items = value["results"]
    else:
        items = [value]
    if not items:
        _invalid("no_results")
    if len(items) > MAX_RECORDS:
        _invalid("record_limit")
    records = [_as_record(item, None if require_id else f"item-{index}") for index, item in enumerate(items, start=1)]
    _index_records(records)
    return records


def _records_from_jsonl(text, require_id):
    records = []
    # splitlines() also splits on Unicode separators valid inside JSON strings.
    for index, line in enumerate(StringIO(text, newline=""), start=1):
        if not line.strip():
            continue
        records.append(_as_record(_parse(line), None if require_id else f"line-{index}"))
        if len(records) > MAX_RECORDS:
            _invalid("record_limit")
    if not records:
        _invalid("no_results")
    _index_records(records)
    return records


def records_from_value(value, *, require_id=False):
    return _records_from_json(value, require_id)


def load_results(path, *, require_id=False):
    try:
        data = read_file(path, MAX_MATRIX_BYTES)
    except InvalidFixture as exc:
        reason = str(exc)
        if reason in {"unsafe_path", "not_regular"}:
            _invalid("unreadable_or_unsafe")
        _invalid(reason)
    except OSError:
        _invalid("unreadable_or_unsafe")
    text = _decode(data)
    name = str(path).lower()
    if name.endswith(".jsonl"):
        return _records_from_jsonl(text, require_id)
    try:
        return _records_from_json(_parse(text), require_id)
    except MatrixInvalid as exc:
        if str(exc) != "invalid_json":
            raise
        if "\n" in text.strip():
            return _records_from_jsonl(text, require_id)
        raise


def _is_number(value):
    return isinstance(value, JsonNumber) or (isinstance(value, (int, float)) and not isinstance(value, bool))


def json_type(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, str):
        return "string"
    if _is_number(value):
        return "number"
    return "unknown"


def _walk_strings(value, visit):
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            visit(current)
        elif isinstance(current, dict):
            stack.extend(current.keys())
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)


def _unsafe_unicode(envelope):
    unsafe = False

    def visit(text):
        nonlocal unsafe
        if "\x00" in text or any(0xD800 <= ord(char) <= 0xDFFF for char in text):
            unsafe = True

    _walk_strings(envelope, visit)
    return unsafe


def _content_types(envelope):
    content = envelope.get("content")
    if not isinstance(content, list):
        return None
    types = []
    for block in content:
        if isinstance(block, dict) and isinstance(block.get("type"), str):
            types.append(block["type"])
        else:
            types.append("invalid")
    return tuple(types)


def _has_text_block(envelope):
    content = envelope.get("content")
    if not isinstance(content, list):
        return False
    return any(isinstance(block, dict) and block.get("type") == "text" for block in content)


def _matches_json(structured, parsed, structured_number_key):
    """Compare JSON values with the same depth tolerance as parse_json."""
    pending = [(structured, parsed)]
    while pending:
        left, right = pending.pop()
        kind = json_type(left)
        if kind != json_type(right):
            return False
        if kind == "object":
            if left.keys() != right.keys():
                return False
            pending.extend((left[key], right[key]) for key in left)
        elif kind == "array":
            if len(left) != len(right):
                return False
            pending.extend(zip(left, right))
        elif kind == "number":
            if structured_number_key(left) != right.comparison_key():
                return False
        elif left != right:
            return False
    return True


def _json_fallback_issue(envelope):
    if "structuredContent" not in envelope:
        return None
    saw_text = saw_json = False
    # Avoid repeatedly normalizing a large number for many short candidates.
    # Keep the cache local to this envelope and skip it for a single block.
    number_key = json_number_key
    if len(envelope["content"]) > 1:
        number_key = lru_cache(typed=True)(json_number_key)
    for block in envelope["content"]:
        if block["type"] != "text":
            continue
        saw_text = True
        try:
            candidate = parse_json(block["text"])
        except InvalidFixture:
            continue
        saw_json = True
        if _matches_json(envelope["structuredContent"], candidate, number_key):
            return None
    if not saw_text:
        return "missing_text_fallback"
    return "json_fallback_mismatch" if saw_json else "invalid_json_fallback"


def _truncated(envelope):
    found = False

    def visit(text):
        nonlocal found
        lowered = text.lower()
        if any(marker in lowered for marker in TRUNCATION_MARKERS):
            found = True

    _walk_strings(envelope, visit)
    if envelope.get("truncated") is True:
        return True
    meta = envelope.get("_meta")
    if isinstance(meta, dict) and meta.get("truncated") is True:
        return True
    return found


def _block_issue(block, allowed):
    if not isinstance(block, dict) or not isinstance(block.get("type"), str):
        return "invalid_content_block"
    kind = block["type"]
    if kind not in allowed:
        if kind in MODERN_TYPES or kind in LEGACY_TYPES:
            return "unsupported_content_type"
        return "unknown_content_type"
    if kind == "text":
        if not isinstance(block.get("text"), str):
            return "invalid_content_block"
    elif kind in {"image", "audio"}:
        if not isinstance(block.get("data"), str) or not isinstance(block.get("mimeType"), str):
            return "invalid_content_block"
    elif kind == "resource":
        resource = block.get("resource")
        if not isinstance(resource, dict) or not isinstance(resource.get("uri"), str):
            return "invalid_content_block"
        if "text" not in resource and "blob" not in resource:
            return "invalid_content_block"
    elif kind == "resource_link":
        if not isinstance(block.get("uri"), str) or not isinstance(block.get("name"), str):
            return "invalid_content_block"
    return None


def _content_issue(envelope, allowed, *, require_content=True):
    if "content" not in envelope:
        return "missing_content" if require_content else None
    content = envelope["content"]
    if not isinstance(content, list):
        return "content_not_array"
    for block in content:
        issue = _block_issue(block, allowed)
        if issue:
            return issue
    return None


def _is_error_issue(envelope, *, required=False):
    if "isError" not in envelope:
        return "is_error_required" if required else None
    if not isinstance(envelope["isError"], bool):
        return "is_error_not_boolean"
    return None


def _finding(profile, reason):
    status = "COMPATIBLE" if reason == "ok" else "INCOMPATIBLE"
    return {"id": profile, "status": status, "reason": reason}


def evaluate_profile(profile, envelope):
    if profile == "legacy-2024-11-05":
        if "structuredContent" in envelope:
            return _finding(profile, "structured_forbidden")
        issue = _content_issue(envelope, LEGACY_TYPES) or _is_error_issue(envelope)
        return _finding(profile, issue or "ok")
    if profile == "spec-2025-11-25":
        issue = _content_issue(envelope, MODERN_TYPES) or _is_error_issue(envelope)
        if issue:
            return _finding(profile, issue)
        if "structuredContent" in envelope and json_type(envelope["structuredContent"]) != "object":
            return _finding(profile, "structured_not_object")
        return _finding(profile, "ok")
    if profile == "spec-2026-07-28":
        issue = _content_issue(envelope, MODERN_TYPES) or _is_error_issue(envelope)
        if issue:
            return _finding(profile, issue)
        if "resultType" in envelope and envelope["resultType"] != "complete":
            return _finding(profile, "result_type_not_complete")
        return _finding(profile, "ok")
    if profile == "client-strict":
        extra = set(envelope) - STRICT_FIELDS
        if extra:
            return _finding(profile, "unknown_field")
        issue = (
            _content_issue(envelope, MODERN_TYPES)
            or _is_error_issue(envelope, required=True)
        )
        if issue:
            return _finding(profile, issue)
        if "structuredContent" in envelope and json_type(envelope["structuredContent"]) != "object":
            return _finding(profile, "structured_not_object")
        if "structuredContent" in envelope and not _has_text_block(envelope):
            return _finding(profile, "missing_text_fallback")
        return _finding(profile, "ok")
    if profile == "client-text-only":
        issue = _content_issue(envelope, frozenset({"text"})) or _is_error_issue(envelope)
        if issue:
            return _finding(profile, "non_text_content" if issue in {"unsupported_content_type", "unknown_content_type"} else issue)
        return _finding(profile, "ok")
    if profile == "client-json-fallback":
        issue = (
            _content_issue(envelope, MODERN_TYPES)
            or _is_error_issue(envelope)
            or _json_fallback_issue(envelope)
        )
        return _finding(profile, issue or "ok")
    if profile == "client-size-capped":
        issue = _content_issue(envelope, MODERN_TYPES) or _is_error_issue(envelope)
        if issue:
            return _finding(profile, issue)
        content = envelope.get("content") or []
        if isinstance(content, list) and len(content) > MAX_BLOCKS:
            return _finding(profile, "block_limit")
        if _truncated(envelope):
            return _finding(profile, "truncated_content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and isinstance(block.get("text"), str) and len(block["text"]) > TEXT_LIMIT:
                    return _finding(profile, "text_limit")
        return _finding(profile, "ok")
    if profile == "json-utf8-safe":
        if _unsafe_unicode(envelope):
            return _finding(profile, "unsafe_unicode")
        return _finding(profile, "ok")
    raise MatrixInvalid("unknown_profile")


def _select_profiles(requested):
    """Canonical order, regardless of CLI order. Never evaluate an empty policy."""
    if requested is None:
        return PROFILE_IDS
    if not isinstance(requested, (list, tuple)) or not requested:
        _invalid("invalid_profiles")
    if any(profile not in AVAILABLE_PROFILE_IDS for profile in requested):
        _invalid("unknown_profile")
    if len(set(requested)) != len(requested):
        _invalid("duplicate_profile")
    return tuple(profile for profile in AVAILABLE_PROFILE_IDS if profile in requested)


def evaluate_records(records, *, profiles=None):
    return _evaluate_by_id(_index_records(records), _select_profiles(profiles))


def compatibility_status(items):
    return "INCOMPATIBLE" if any(item["status"] == "INCOMPATIBLE" for item in items) else "COMPATIBLE"


def _evaluate_by_id(by_id, selected):
    results = []
    for key, envelope in by_id.items():
        profiles = [evaluate_profile(profile, envelope) for profile in selected]
        status = compatibility_status(profiles)
        results.append({"id": key, "status": status, "profiles": profiles})
    results.sort(key=lambda item: _id_key(item["id"]))
    overall = compatibility_status(results)
    return {
        "schema": MATRIX_SCHEMA,
        "mode": "matrix",
        "status": overall,
        "profiles": list(selected),
        "results": results,
    }


def _profile_map(result_report):
    return {item["id"]: item for item in result_report["profiles"]}


def result_regressions(baseline_by_id, current_by_id, selected):
    """Changes that can be derived from the findings alone, even after export."""
    regressions = []

    for result_id in baseline_by_id:
        if result_id not in current_by_id:
            regressions.append({"id": result_id, "kind": "dropped_envelope", "reason": "missing_in_current"})
            continue
        before = _profile_map(baseline_by_id[result_id])
        after = _profile_map(current_by_id[result_id])
        for profile in selected:
            if profile not in after:
                regressions.append({
                    "id": result_id, "kind": "dropped_profile", "profile": profile, "reason": "missing_profile",
                })
                continue
            if before[profile]["status"] == "COMPATIBLE" and after[profile]["status"] != "COMPATIBLE":
                regressions.append({
                    "id": result_id,
                    "kind": "profile_regressed",
                    "profile": profile,
                    "reason": after[profile]["reason"],
                })

    for result_id in current_by_id.keys() - baseline_by_id.keys():
        if current_by_id[result_id]["status"] != "COMPATIBLE":
            regressions.append({"id": result_id, "kind": "new_failing_envelope", "reason": "current_incompatible"})

    return regressions


def comparison_status(regressions, current_status):
    return "REGRESSION" if regressions else current_status


# These changes require the original envelopes; reports retain only their codes.
STRUCTURAL_REASONS = {
    "content_type_drift": "content_types_changed",
    "structured_type_drift": "structured_type_changed",
    "unexpected_truncation": "truncated_content",
}


def _structural_change(result_id, kind):
    return {"id": result_id, "kind": kind, "reason": STRUCTURAL_REASONS[kind]}


def compare_records(baseline_records, current_records, *, profiles=None):
    selected = _select_profiles(profiles)
    baseline_src = _index_records(baseline_records)
    current_src = _index_records(current_records)
    baseline = _evaluate_by_id(baseline_src, selected)
    current = _evaluate_by_id(current_src, selected)
    baseline_by_id = {item["id"]: item for item in baseline["results"]}
    current_by_id = {item["id"]: item for item in current["results"]}
    regressions = result_regressions(baseline_by_id, current_by_id, selected)

    for result_id in baseline_by_id.keys() & current_by_id.keys():
        before_types = _content_types(baseline_src[result_id])
        after_types = _content_types(current_src[result_id])
        if before_types != after_types:
            regressions.append(_structural_change(result_id, "content_type_drift"))
        before_structured = (
            "absent" if "structuredContent" not in baseline_src[result_id]
            else json_type(baseline_src[result_id]["structuredContent"])
        )
        after_structured = (
            "absent" if "structuredContent" not in current_src[result_id]
            else json_type(current_src[result_id]["structuredContent"])
        )
        if before_structured != after_structured:
            regressions.append(_structural_change(result_id, "structured_type_drift"))
        if _truncated(current_src[result_id]) and not _truncated(baseline_src[result_id]):
            regressions.append(_structural_change(result_id, "unexpected_truncation"))

    regressions.sort(key=lambda item: (_id_key(item["id"]), item["kind"], item.get("profile", ""), item["reason"]))
    return {
        "schema": MATRIX_SCHEMA,
        "mode": "compare",
        "status": comparison_status(regressions, current["status"]),
        "profiles": list(selected),
        "regressions": regressions,
        "baseline": {"status": baseline["status"], "results": baseline["results"]},
        "current": {"status": current["status"], "results": current["results"]},
    }


def markdown_cell(value):
    return render_markdown_cell(value)


def render_markdown(report):
    return render_matrix_markdown(report)


def invalid_report(reason):
    return {
        "schema": MATRIX_SCHEMA,
        "mode": "matrix",
        "status": "INVALID",
        "reason": reason,
        "results": [],
        "regressions": [],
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
        raise MatrixInvalid("invalid_arguments")


def _emit(report, fmt):
    try:
        print(render_report(report, fmt))
        sys.stdout.flush()
    except OSError:
        _silence_stdout()


def main(argv=None):
    parser = _Parser(description="Offline MCP tool-result compatibility matrix.", add_help=True, allow_abbrev=False)
    parser.add_argument("fixture", nargs="?", metavar="RESULTS.json")
    parser.add_argument("--input", dest="input_path")
    parser.add_argument("--baseline")
    parser.add_argument("--current")
    parser.add_argument("--profile", action="append", choices=AVAILABLE_PROFILE_IDS,
                        help="Check only the selected profile(s). Repeat once per target.")
    parser.add_argument("--require-id", action="store_true",
                        help="Reject missing or null IDs instead of matching by position.")
    parser.add_argument("--format", choices=REPORT_FORMATS, default="json")
    try:
        args = parser.parse_args(argv)
        fmt = args.format
        if args.input_path is not None and args.fixture is not None:
            _invalid("invalid_arguments")
        positional = args.input_path if args.input_path is not None else args.fixture
        compare = args.baseline is not None or args.current is not None
        if compare:
            if positional is not None or not args.baseline or not args.current:
                raise MatrixInvalid("invalid_arguments")
            report = compare_records(
                load_results(args.baseline, require_id=args.require_id),
                load_results(args.current, require_id=args.require_id),
                profiles=args.profile,
            )
        else:
            if not positional:
                raise MatrixInvalid("invalid_arguments")
            report = evaluate_records(
                load_results(positional, require_id=args.require_id), profiles=args.profile,
            )
    except MatrixInvalid as exc:
        report = invalid_report(str(exc))
        fmt = "json"
    except (InvalidFixture, OSError, ValueError):
        report = invalid_report("unreadable_or_unsafe")
        fmt = "json"
    code = 0 if report["status"] == "COMPATIBLE" else (2 if report["status"] == "INVALID" else 1)
    _emit(report, fmt)
    return code
