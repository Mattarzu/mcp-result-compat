"""Offline compatibility check for a small, versioned fixture format."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import stat
import sys

MAX_BYTES = 65_536
MAX_CASES = 100
SCHEMA = "mcp-result-compat/v1"
LEGACY = "2025-11-25"
CURRENT = "2026-07-28"
ROOT_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}
SAFE_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")
_WS = frozenset(" \t\r\n")
_NUMBER_RE = re.compile(
    r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?",
)


class InvalidFixture(ValueError):
    """Carries a constant reason code, never data from the input."""


class JsonNumber:
    """JSON number token; classifies integer-ness without Decimal conversion."""

    __slots__ = ("_token",)

    def __init__(self, token):
        self._token = token

    def is_integer(self):
        token = self._token
        index = 1 if token[0] == "-" else 0
        int_start = index
        while index < len(token) and token[index].isdigit():
            index += 1
        int_digits = token[int_start:index]
        frac_digits = ""
        if index < len(token) and token[index] == ".":
            index += 1
            frac_start = index
            while index < len(token) and token[index].isdigit():
                index += 1
            frac_digits = token[frac_start:index]
        exponent = 0
        if index < len(token) and token[index] in "eE":
            index += 1
            sign = 1
            if token[index] == "-":
                sign = -1
                index += 1
            elif token[index] == "+":
                index += 1
            exp_start = index
            while index < len(token) and token[index].isdigit():
                index += 1
            exponent = sign * int(token[exp_start:index])
        digits = int_digits + frac_digits
        point = len(int_digits) + exponent
        if point >= len(digits):
            return True
        if point <= 0:
            return all(digit == "0" for digit in digits)
        return all(digit == "0" for digit in digits[point:])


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
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise InvalidFixture("not_regular")
            if info.st_size > MAX_BYTES:
                raise InvalidFixture("size_limit")
            with os.fdopen(fd, "rb") as handle:
                fd = -1
                data = handle.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise InvalidFixture("size_limit")
                return data
        finally:
            if fd >= 0:
                os.close(fd)
    finally:
        os.close(directory)


def _parse_hex4_escape(text, u_index):
    """Parse ``uXXXX`` starting at the ``u``; return (code_unit, index_after)."""
    hex_digits = text[u_index + 1:u_index + 5]
    if len(hex_digits) != 4 or any(
        digit not in "0123456789abcdefABCDEF" for digit in hex_digits
    ):
        raise InvalidFixture("invalid_json")
    return int(hex_digits, 16), u_index + 5


def _parse_string(text, start):
    if start >= len(text) or text[start] != '"':
        raise InvalidFixture("invalid_json")
    index = start + 1
    chunks = []
    while index < len(text):
        char = text[index]
        if char == '"':
            return "".join(chunks), index + 1
        if ord(char) < 0x20:
            raise InvalidFixture("invalid_json")
        if char == "\\":
            index += 1
            if index >= len(text):
                raise InvalidFixture("invalid_json")
            escaped = text[index]
            if escaped in '"\\/':
                chunks.append(escaped)
            elif escaped == "b":
                chunks.append("\b")
            elif escaped == "f":
                chunks.append("\f")
            elif escaped == "n":
                chunks.append("\n")
            elif escaped == "r":
                chunks.append("\r")
            elif escaped == "t":
                chunks.append("\t")
            elif escaped == "u":
                code_unit, index = _parse_hex4_escape(text, index)
                # Match json.loads: a high surrogate immediately followed by \uXXXX
                # low surrogate becomes a single Unicode scalar value.
                if 0xD800 <= code_unit <= 0xDBFF and text[index:index + 2] == "\\u":
                    low, end = _parse_hex4_escape(text, index + 1)
                    if 0xDC00 <= low <= 0xDFFF:
                        code_unit = (
                            0x10000
                            + ((code_unit - 0xD800) << 10)
                            + (low - 0xDC00)
                        )
                        index = end
                chunks.append(chr(code_unit))
                continue
            else:
                raise InvalidFixture("invalid_json")
            index += 1
            continue
        chunks.append(char)
        index += 1
    raise InvalidFixture("invalid_json")


def _parse_number(text, start):
    match = _NUMBER_RE.match(text, start)
    if match is None:
        raise InvalidFixture("invalid_json")
    end = match.end()
    if end < len(text) and text[end] in "0123456789.+-eE":
        raise InvalidFixture("invalid_json")
    return JsonNumber(match.group(0)), end


def _attach(stack, value):
    kind, container, key = stack[-1]
    if kind == "list":
        container.append(value)
        return
    if key in container:
        raise InvalidFixture("duplicate_key")
    container[key] = value
    stack[-1] = ("dict", container, None)


def parse_json(text):
    """RFC 8259 JSON parser using an explicit stack (no recursive construction)."""
    length = len(text)
    index = 0

    def skip_ws():
        nonlocal index
        while index < length and text[index] in _WS:
            index += 1

    stack = []
    root_holder = []

    def push_value(value):
        if not stack:
            if root_holder:
                raise InvalidFixture("invalid_json")
            root_holder.append(value)
            return
        _attach(stack, value)

    skip_ws()
    if index >= length:
        raise InvalidFixture("invalid_json")

    # Seed: parse the root by entering the main loop with an empty stack.
    # We use a sentinel loop that repeatedly either starts a value or closes/continues
    # a container until the stack is empty after the first value is complete.
    need_value = True
    started = False

    while need_value or stack:
        skip_ws()
        if need_value:
            if index >= length:
                raise InvalidFixture("invalid_json")
            char = text[index]
            if char == "[":
                value = []
                index += 1
                push_value(value)
                stack.append(("list", value, None))
                started = True
                skip_ws()
                if index < length and text[index] == "]":
                    index += 1
                    stack.pop()
                    need_value = False
                else:
                    need_value = True
                continue
            if char == "{":
                value = {}
                index += 1
                push_value(value)
                started = True
                skip_ws()
                if index < length and text[index] == "}":
                    stack.append(("dict", value, None))
                    index += 1
                    stack.pop()
                    need_value = False
                    continue
                if index >= length or text[index] != '"':
                    raise InvalidFixture("invalid_json")
                key, index = _parse_string(text, index)
                skip_ws()
                if index >= length or text[index] != ":":
                    raise InvalidFixture("invalid_json")
                index += 1
                stack.append(("dict", value, key))
                need_value = True
                continue
            if char == '"':
                value, index = _parse_string(text, index)
                push_value(value)
                started = True
                need_value = False
                continue
            if char == "t":
                if text[index:index + 4] != "true":
                    raise InvalidFixture("invalid_json")
                index += 4
                push_value(True)
                started = True
                need_value = False
                continue
            if char == "f":
                if text[index:index + 5] != "false":
                    raise InvalidFixture("invalid_json")
                index += 5
                push_value(False)
                started = True
                need_value = False
                continue
            if char == "n":
                if text[index:index + 4] != "null":
                    raise InvalidFixture("invalid_json")
                index += 4
                push_value(None)
                started = True
                need_value = False
                continue
            if char == "-" or ("0" <= char <= "9"):
                value, index = _parse_number(text, index)
                push_value(value)
                started = True
                need_value = False
                continue
            raise InvalidFixture("invalid_json")

        # Value complete: close or continue the innermost container, or finish.
        if not stack:
            break
        skip_ws()
        if index >= length:
            raise InvalidFixture("invalid_json")
        kind, container, _key = stack[-1]
        char = text[index]
        if kind == "list":
            if char == ",":
                index += 1
                need_value = True
                continue
            if char == "]":
                index += 1
                stack.pop()
                need_value = False
                continue
            raise InvalidFixture("invalid_json")
        if char == ",":
            index += 1
            skip_ws()
            if index >= length or text[index] != '"':
                raise InvalidFixture("invalid_json")
            key, index = _parse_string(text, index)
            skip_ws()
            if index >= length or text[index] != ":":
                raise InvalidFixture("invalid_json")
            index += 1
            stack[-1] = ("dict", container, key)
            need_value = True
            continue
        if char == "}":
            index += 1
            stack.pop()
            need_value = False
            continue
        raise InvalidFixture("invalid_json")

    if not started or not root_holder:
        raise InvalidFixture("invalid_json")
    skip_ws()
    if index != length:
        raise InvalidFixture("invalid_json")
    return root_holder[0]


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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", metavar="CASES.json")
    parser.add_argument("--formato", choices=("json", "md"), default="json", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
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
