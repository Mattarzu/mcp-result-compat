"""Shared offline JSON parsing and nofollow file reads."""
from decimal import Context, Decimal, MAX_EMAX
import math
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

    def _parts(self):
        mantissa, _, exponent = self._token.lstrip("-").lower().partition("e")
        whole, _, fraction = mantissa.partition(".")
        return whole + fraction, len(whole), exponent or "0"

    def _digits_and_point(self):
        digits, point, exponent = self._parts()
        return digits, point + int(exponent)

    def comparison_key(self):
        """Exact sign, significant digits and power of ten, without expansion."""
        digits, point, exponent = self._parts()
        trimmed = digits.rstrip("0")
        if not trimmed:
            return (False, "0", 0)
        shift = point - len(trimmed)
        # Use Decimal only for integer addition on long exponent strings, not
        # for the JSON value: even its exponent may exceed Decimal's range.
        if len(exponent) < 20:
            power = int(exponent) + shift
        else:
            context = Context(prec=len(self._token) + 1, Emax=MAX_EMAX)
            power = context.add(Decimal(exponent), Decimal(shift))
        return self._token.startswith("-"), trimmed.lstrip("0"), power

    def is_integer(self):
        digits, point = self._digits_and_point()
        if point >= len(digits):
            return True
        if point <= 0:
            return all(digit == "0" for digit in digits)
        return all(digit == "0" for digit in digits[point:])

    def bounded_integer(self, max_chars):
        """Return an exact integer or None. Bound both token and expansion."""
        if len(self._token) > max_chars:
            return None
        digits, point = self._digits_and_point()
        if not digits.strip("0"):
            return 0
        sign = "-" if self._token.startswith("-") else ""
        if point <= 0 or digits[point:].strip("0"):
            return None
        whole = digits[:point].lstrip("0")
        padding = max(0, point - len(digits))
        if len(sign) + len(whole) + padding > max_chars:
            return None
        return int(sign + whole + "0" * padding)


def json_number_key(value):
    """Compare parsed tokens and native library inputs by their JSON spelling."""
    if isinstance(value, JsonNumber):
        return value.comparison_key()
    if isinstance(value, int):
        # Decimal converts native integers without Python's int-to-str limit.
        return JsonNumber(str(Decimal(value))).comparison_key()
    if math.isfinite(value):
        return JsonNumber(repr(float(value))).comparison_key()
    return None


def read_file(path, max_bytes=MAX_BYTES):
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
            if info.st_size > max_bytes:
                raise InvalidFixture("size_limit")
            with os.fdopen(fd, "rb") as handle:
                fd = -1
                data = handle.read(max_bytes + 1)
                if len(data) > max_bytes:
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
