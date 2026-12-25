"""Offline compatibility matrix and baseline comparator for MCP tool results."""
import argparse
import json
import os
import re
import sys

from mcp_result_compat.codec import InvalidFixture, JsonNumber, parse_json, read_file

MATRIX_SCHEMA = "mcp-result-matrix/v1"
MAX_MATRIX_BYTES = 1_048_576
MAX_RECORDS = 500
TEXT_LIMIT = 8_192
MAX_BLOCKS = 32
SAFE_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")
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


def _safe_id(value, fallback):
    if value is None:
        return fallback
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        _invalid("result_id")
    return value


def _unwrap_envelope(value):
    if not isinstance(value, dict):
        _invalid("result_shape")
    if "jsonrpc" in value:
        if value.get("jsonrpc") != "2.0" or not isinstance(value.get("result"), dict):
            _invalid("result_shape")
        return None, value["result"]
    if "result" in value and "content" not in value:
        result = value["result"]
        if not isinstance(result, dict):
            _invalid("result_shape")
        extra = set(value) - {"id", "result"}
        if extra:
            _invalid("result_shape")
        return value.get("id"), result
    return value.get("id") if "id" in value and "content" not in value else None, value


def _as_record(value, fallback_id):
    if isinstance(value, dict) and value.get("jsonrpc") == "2.0":
        record_id, envelope = _unwrap_envelope(value)
        return {"id": _safe_id(record_id, fallback_id), "result": envelope}
    if isinstance(value, dict) and set(value) >= {"id", "result"} and "content" not in value:
        result = value["result"]
        if isinstance(result, dict) and result.get("jsonrpc") == "2.0" and isinstance(result.get("result"), dict):
            result = result["result"]
        if not isinstance(result, dict):
            _invalid("result_shape")
        return {"id": _safe_id(value["id"], fallback_id), "result": result}
    record_id, envelope = _unwrap_envelope(value)
    if record_id is None and isinstance(value, dict) and "id" in value and "content" in value:
        record_id = value.get("id")
        envelope = {key: item for key, item in value.items() if key != "id"}
    return {"id": _safe_id(record_id, fallback_id), "result": envelope}


def _records_from_json(value):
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
    records = [_as_record(item, f"item-{index}") for index, item in enumerate(items, start=1)]
    ids = [item["id"] for item in records]
    if len(set(ids)) != len(ids):
        _invalid("duplicate_id")
    return records


def _records_from_jsonl(text):
    records = []
    for index, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        records.append(_as_record(_parse(line), f"line-{index}"))
        if len(records) > MAX_RECORDS:
            _invalid("record_limit")
    if not records:
        _invalid("no_results")
    ids = [item["id"] for item in records]
    if len(set(ids)) != len(ids):
        _invalid("duplicate_id")
    return records


def load_results(path):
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
        return _records_from_jsonl(text)
    try:
        return _records_from_json(_parse(text))
    except MatrixInvalid as exc:
        if str(exc) != "invalid_json":
            raise
        if "\n" in text.strip():
            return _records_from_jsonl(text)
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


def evaluate_records(records):
    results = []
    for record in records:
        envelope = record["result"]
        if not isinstance(envelope, dict):
            _invalid("result_shape")
        profiles = [evaluate_profile(profile, envelope) for profile in PROFILE_IDS]
        status = "INCOMPATIBLE" if any(item["status"] == "INCOMPATIBLE" for item in profiles) else "COMPATIBLE"
        results.append({"id": record["id"], "status": status, "profiles": profiles})
    results.sort(key=lambda item: item["id"])
    overall = "INCOMPATIBLE" if any(item["status"] == "INCOMPATIBLE" for item in results) else "COMPATIBLE"
    return {
        "schema": MATRIX_SCHEMA,
        "mode": "matrix",
        "status": overall,
        "profiles": list(PROFILE_IDS),
        "results": results,
    }


def _profile_map(result_report):
    return {item["id"]: item for item in result_report["profiles"]}


def compare_records(baseline_records, current_records):
    baseline = evaluate_records(baseline_records)
    current = evaluate_records(current_records)
    baseline_by_id = {item["id"]: item for item in baseline["results"]}
    current_by_id = {item["id"]: item for item in current["results"]}
    baseline_src = {item["id"]: item["result"] for item in baseline_records}
    current_src = {item["id"]: item["result"] for item in current_records}
    regressions = []

    for result_id in sorted(baseline_by_id):
        if result_id not in current_by_id:
            regressions.append({"id": result_id, "kind": "dropped_envelope", "reason": "missing_in_current"})
            continue
        before = _profile_map(baseline_by_id[result_id])
        after = _profile_map(current_by_id[result_id])
        for profile in PROFILE_IDS:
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
        before_types = _content_types(baseline_src[result_id])
        after_types = _content_types(current_src[result_id])
        if before_types != after_types:
            regressions.append({"id": result_id, "kind": "content_type_drift", "reason": "content_types_changed"})
        before_structured = (
            "absent" if "structuredContent" not in baseline_src[result_id]
            else json_type(baseline_src[result_id]["structuredContent"])
        )
        after_structured = (
            "absent" if "structuredContent" not in current_src[result_id]
            else json_type(current_src[result_id]["structuredContent"])
        )
        if before_structured != after_structured:
            regressions.append({"id": result_id, "kind": "structured_type_drift", "reason": "structured_type_changed"})
        if _truncated(current_src[result_id]) and not _truncated(baseline_src[result_id]):
            regressions.append({"id": result_id, "kind": "unexpected_truncation", "reason": "truncated_content"})

    for result_id in sorted(set(current_by_id) - set(baseline_by_id)):
        if current_by_id[result_id]["status"] != "COMPATIBLE":
            regressions.append({"id": result_id, "kind": "new_failing_envelope", "reason": "current_incompatible"})

    regressions.sort(key=lambda item: (item["id"], item["kind"], item.get("profile", ""), item["reason"]))
    if regressions:
        status = "REGRESSION"
    elif current["status"] != "COMPATIBLE":
        status = "INCOMPATIBLE"
    else:
        status = "COMPATIBLE"
    return {
        "schema": MATRIX_SCHEMA,
        "mode": "compare",
        "status": status,
        "profiles": list(PROFILE_IDS),
        "regressions": regressions,
        "baseline": {"status": baseline["status"], "results": baseline["results"]},
        "current": {"status": current["status"], "results": current["results"]},
    }


def markdown_cell(value):
    return "".join(
        char if char == " " or (char.isascii() and char.isalnum()) else f"&#{ord(char)};"
        for char in str(value)
    )


def render_markdown(report):
    lines = [
        "# MCP tool-result compatibility matrix",
        "",
        f"Estado: {markdown_cell(report['status'])}",
        f"Mode: {markdown_cell(report['mode'])}",
        "",
    ]
    if report["mode"] == "matrix":
        lines += [
            "| Result | Profile | Status | Reason |",
            "| --- | --- | --- | --- |",
        ]
        for result in report["results"]:
            for profile in result["profiles"]:
                cells = (
                    markdown_cell(result["id"]),
                    markdown_cell(profile["id"]),
                    markdown_cell(profile["status"]),
                    markdown_cell(profile["reason"]),
                )
                lines.append("| " + " | ".join(cells) + " |")
    else:
        lines += [
            "| Result | Kind | Profile | Reason |",
            "| --- | --- | --- | --- |",
        ]
        if report["regressions"]:
            for item in report["regressions"]:
                cells = (
                    markdown_cell(item["id"]),
                    markdown_cell(item["kind"]),
                    markdown_cell(item.get("profile", "")),
                    markdown_cell(item["reason"]),
                )
                lines.append("| " + " | ".join(cells) + " |")
        else:
            lines.append("|  | none |  | ok |")
    return "\n".join(lines)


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
        if fmt == "markdown" and report["status"] != "INVALID":
            print(render_markdown(report))
        else:
            print(json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
        sys.stdout.flush()
    except OSError:
        _silence_stdout()


def main(argv=None):
    parser = _Parser(description="Offline MCP tool-result compatibility matrix.", add_help=True)
    parser.add_argument("fixture", nargs="?", metavar="RESULTS.json")
    parser.add_argument("--input", dest="input_path")
    parser.add_argument("--baseline")
    parser.add_argument("--current")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    try:
        args = parser.parse_args(argv)
        fmt = args.format
        positional = args.input_path or args.fixture
        compare = args.baseline is not None or args.current is not None
        if compare:
            if positional or not args.baseline or not args.current:
                raise MatrixInvalid("invalid_arguments")
            report = compare_records(load_results(args.baseline), load_results(args.current))
        else:
            if not positional:
                raise MatrixInvalid("invalid_arguments")
            report = evaluate_records(load_results(positional))
    except MatrixInvalid as exc:
        report = invalid_report(str(exc))
        fmt = "json"
    except (InvalidFixture, OSError, ValueError):
        report = invalid_report("unreadable_or_unsafe")
        fmt = "json"
    code = 0 if report["status"] == "COMPATIBLE" else (2 if report["status"] == "INVALID" else 1)
    _emit(report, fmt)
    return code
