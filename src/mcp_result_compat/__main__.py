"""Offline compatibility check for a small, versioned fixture format."""
import argparse
from collections import Counter
import json
import os
import sys

from mcp_result_compat.codec import (
    InvalidFixture,
    JsonNumber,
    SAFE_ID,
    parse_json,
    read_file,
)
from mcp_result_compat.commands import diff_main, report_main
from mcp_result_compat.corpus import main as corpus_main
from mcp_result_compat.matrix import main as matrix_main

MAX_CASES = 100
SCHEMA = "mcp-result-compat/v1"
LEGACY = "2025-11-25"
CURRENT = "2026-07-28"
ROOT_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}


def root_type(value):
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
    if isinstance(value, JsonNumber):
        return "integer" if value.is_integer() else "number"
    raise InvalidFixture("invalid_json")


def outcome(case):
    if not isinstance(case, dict) or not {"id", "target_revision", "consumer", "result"} <= case.keys():
        raise InvalidFixture("case_shape")
    key = case["id"]
    revision = case["target_revision"]
    consumer = case["consumer"]
    result = case["result"]
    if not isinstance(key, str) or not SAFE_ID.fullmatch(key):
        raise InvalidFixture("case_id")
    if not isinstance(revision, str) or not isinstance(consumer, dict) or not isinstance(result, dict):
        raise InvalidFixture("case_shape")
    required = consumer.get("required")
    expected = consumer.get("root_type")
    def finding(status, reason):
        return {"id": key, "status": status, "reason": reason}

    if "outputSchema" in case or "outputSchema" in consumer or "outputSchema" in result:
        return finding("NOT_EVALUATED", "full_schema")
    if revision not in {LEGACY, CURRENT}:
        return finding("NOT_EVALUATED", "unknown_revision")
    if (case.keys() - {"id", "target_revision", "consumer", "result"}
        or consumer.keys() - {"required", "root_type"}
        or result.keys() - {"structuredContent"}
        or not isinstance(required, bool)
        or not isinstance(expected, str) or expected not in ROOT_TYPES):
        return finding("NOT_EVALUATED", "unsupported_intent")
    if "structuredContent" not in result:
        if required:
            return finding("INCOMPATIBLE", "required_by_consumer")
        return finding("COMPATIBLE", "optional_absent")
    actual = root_type(result["structuredContent"])
    if revision == LEGACY and actual != "object":
        return finding("INCOMPATIBLE", "legacy_requires_object")
    if actual != expected and not (actual == "integer" and expected == "number"):
        return finding("INCOMPATIBLE", "root_type_mismatch")
    return finding("COMPATIBLE", "root_type_matches")


def evaluate(data):
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise InvalidFixture("invalid_json") from None
    try:
        envelope = parse_json(text)
    except InvalidFixture:
        raise
    if not isinstance(envelope, dict) or set(envelope) != {"schema", "cases"}:
        raise InvalidFixture("fixture_shape")
    if envelope["schema"] != SCHEMA or not isinstance(envelope["cases"], list):
        raise InvalidFixture("fixture_shape")
    cases = envelope["cases"]
    if not 1 <= len(cases) <= MAX_CASES:
        raise InvalidFixture("case_limit" if cases else "no_cases")
    findings = [outcome(case) for case in cases]
    if len({item["id"] for item in findings}) != len(findings):
        raise InvalidFixture("duplicate_id")
    findings.sort(key=lambda item: (item["id"], item["reason"]))
    statuses = {item["status"] for item in findings}
    overall = "INCOMPATIBLE" if "INCOMPATIBLE" in statuses else (
        "NOT_EVALUATED" if "NOT_EVALUATED" in statuses else "COMPATIBLE")
    return {"schema": SCHEMA, "status": overall, "cases": findings}


def markdown_cell(value):
    return "".join(
        char if char == " " or (char.isascii() and char.isalnum()) else f"&#{ord(char)};"
        for char in value
    )


def markdown(report):
    lines = [
        "# Compatibilidad de resultados MCP",
        "",
        f"Estado: {markdown_cell(report['status'])}",
        "",
        "| Caso | Estado | Motivo |",
        "| --- | --- | --- |",
    ]
    counts = Counter(case["status"] for case in report["cases"])
    for case in report["cases"]:
        cells = (markdown_cell(case[key]) for key in ("id", "status", "reason"))
        lines.append("| " + " | ".join(cells) + " |")
    statuses = ("COMPATIBLE", "INCOMPATIBLE", "NOT_EVALUATED")
    lines += ["", "Conteo: " + ", ".join(f"{markdown_cell(state)}: {counts[state]}" for state in statuses)]
    return "\n".join(lines)


def _silence_stdout():
    try:
        sys.stdout.close()
    except OSError:
        pass
    try:
        sys.stdout = open(os.devnull, "w")
    except OSError:
        pass


def main(argv=None):
    argv_list = sys.argv[1:] if argv is None else list(argv)
    if argv_list[:1] == ["matrix"]:
        return matrix_main(argv_list[1:])
    if argv_list[:1] == ["corpus"]:
        return corpus_main(argv_list[1:])
    if argv_list[:1] == ["diff"]:
        return diff_main(argv_list[1:])
    if argv_list[:1] == ["report"]:
        return report_main(argv_list[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", metavar="CASES.json")
    parser.add_argument("--formato", choices=("json", "md"), default="json", help=argparse.SUPPRESS)
    args = parser.parse_args(argv_list)
    try:
        report = evaluate(read_file(args.fixture))
    except (InvalidFixture, OSError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, InvalidFixture) else "unreadable_or_unsafe"
        report = {"schema": SCHEMA, "status": "INVALID", "reason": reason, "cases": []}
    code = {"COMPATIBLE": 0, "INCOMPATIBLE": 1, "INVALID": 2, "NOT_EVALUATED": 3}[report["status"]]
    try:
        if args.formato == "md" and report["status"] != "INVALID":
            print(markdown(report))
        else:
            print(json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
        sys.stdout.flush()
    except OSError:
        _silence_stdout()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
