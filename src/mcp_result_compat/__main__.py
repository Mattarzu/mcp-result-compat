"""Offline compatibility check for a small, versioned fixture format."""
import argparse
from collections import Counter
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import stat

MAX_BYTES = 65_536
MAX_CASES = 100
SCHEMA = "mcp-result-compat/v1"
LEGACY = "2025-11-25"
CURRENT = "2026-07-28"
ROOT_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}
SAFE_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")


class InvalidFixture(ValueError):
    """Carries a constant reason code, never data from the input."""


def read_file(path):
    path = Path(path)
    parts = path.parts[1:] if path.is_absolute() else path.parts
    if not parts or ".." in parts or not hasattr(os, "O_NOFOLLOW"):
        raise InvalidFixture("unsafe_path")
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(path.anchor or ".", directory_flags)
    try:
        for component in parts[:-1]:
            child = os.open(component, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise InvalidFixture("not_regular")
            if info.st_size > MAX_BYTES:
                raise InvalidFixture("size_limit")
            data = handle.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise InvalidFixture("size_limit")
            return data
    finally:
        os.close(directory)


def unique_dict(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidFixture("duplicate_key")
        result[key] = value
    return result


def reject_constant(_value):
    raise InvalidFixture("invalid_json")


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
    return "integer" if value == value.to_integral_value() else "number"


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
        envelope = json.loads(data.decode("utf-8"), object_pairs_hook=unique_dict,
                              parse_int=Decimal, parse_float=Decimal, parse_constant=reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, InvalidOperation):
        raise InvalidFixture("invalid_json") from None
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", metavar="CASES.json")
    parser.add_argument("--formato", choices=("json", "md"), default="json", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        report = evaluate(read_file(args.fixture))
    except (InvalidFixture, OSError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, InvalidFixture) else "unreadable_or_unsafe"
        report = {"schema": SCHEMA, "status": "INVALID", "reason": reason, "cases": []}
    if args.formato == "md" and report["status"] != "INVALID":
        print(markdown(report))
    else:
        print(json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
    return {"COMPATIBLE": 0, "INCOMPATIBLE": 1, "INVALID": 2, "NOT_EVALUATED": 3}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
