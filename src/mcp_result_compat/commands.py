"""CLI entry points for corpus validation, report export, and baseline diffs."""
import argparse
from collections import Counter
import os
import sys

from mcp_result_compat.codec import InvalidFixture, JsonNumber, parse_json, read_file
from mcp_result_compat.corpus import MAX_CORPUS_CASES
from mcp_result_compat.matrix import (
    AVAILABLE_PROFILE_IDS,
    MATRIX_SCHEMA,
    MAX_MATRIX_BYTES,
    MatrixInvalid,
    compare_records,
    evaluate_records,
    invalid_report,
    load_results,
    normalize_result_id,
    records_from_value,
)
from mcp_result_compat.report import CORPUS_SCHEMA, REPORT_FORMATS, render_report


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


def _decode(data):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise MatrixInvalid("invalid_json") from None


def _load_json(path):
    try:
        data = read_file(path, MAX_MATRIX_BYTES)
    except InvalidFixture as exc:
        reason = str(exc)
        if reason in {"unsafe_path", "not_regular"}:
            raise MatrixInvalid("unreadable_or_unsafe") from None
        raise MatrixInvalid(reason) from None
    except OSError:
        raise MatrixInvalid("unreadable_or_unsafe") from None
    try:
        return parse_json(_decode(data))
    except InvalidFixture as exc:
        raise MatrixInvalid(str(exc)) from None


def _restore_ids(rows, *, unique=True):
    # A comparison can list multiple regressions for the same result.
    if not isinstance(rows, list):
        raise MatrixInvalid("report_shape")
    seen = set()
    for row in rows:
        key = normalize_result_id(row["id"], allow_integer=True)
        if unique and key in seen:
            raise MatrixInvalid("duplicate_id")
        seen.add(key)
        row["id"] = key


def _restore_counts(report):
    counts = report["counts"]
    cases = report["cases"]
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_CORPUS_CASES:
        raise MatrixInvalid("report_shape")
    actual = Counter(case["status"] for case in cases)
    if not isinstance(counts, dict) or set(counts) != {"PASS", "FAIL"}:
        raise MatrixInvalid("report_counts")
    if actual.keys() - counts.keys():
        raise MatrixInvalid("report_counts")
    digits = len(str(MAX_CORPUS_CASES))
    for name, token in counts.items():
        if not isinstance(token, JsonNumber) or token.bounded_integer(digits) != actual[name]:
            raise MatrixInvalid("report_counts")
        counts[name] = actual[name]


def _as_saved_report(value):
    if not isinstance(value, dict):
        return None
    schema = value.get("schema")
    mode = value.get("mode")
    matrix = schema == MATRIX_SCHEMA and mode in ("matrix", "compare")
    corpus = schema == CORPUS_SCHEMA and mode == "corpus"
    if not (matrix or corpus):
        return None
    if value.get("status") not in ("COMPATIBLE", "INCOMPATIBLE", "REGRESSION", "INVALID"):
        raise MatrixInvalid("report_shape")
    # The offline parser preserves numeric tokens. Restore integers only in
    # report fields, without rounding IDs or changing raw fixture payloads.
    try:
        if mode == "compare":
            _restore_ids(value["baseline"]["results"])
            _restore_ids(value["current"]["results"])
            _restore_ids(value["regressions"], unique=False)
        elif mode == "matrix":
            _restore_ids(value["results"])
        elif value["status"] != "INVALID":
            _restore_counts(value)
    except (KeyError, TypeError):
        raise MatrixInvalid("report_shape") from None
    # No other v1 report fields are numeric. Never pass an unconverted
    # token to the JSON encoder or stringify its object address in a cell.
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, JsonNumber):
            raise MatrixInvalid("report_shape")
    return value


def diff_main(argv=None):
    parser = _Parser(description="Diff two MCP tool-result fixtures.", add_help=True, allow_abbrev=False)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--current", required=True)
    parser.add_argument("--profile", action="append", choices=AVAILABLE_PROFILE_IDS)
    parser.add_argument("--require-id", action="store_true")
    parser.add_argument("--format", choices=REPORT_FORMATS, default="json")
    try:
        args = parser.parse_args(argv)
        report = compare_records(
            load_results(args.baseline, require_id=args.require_id),
            load_results(args.current, require_id=args.require_id),
            profiles=args.profile,
        )
        fmt = args.format
    except MatrixInvalid as exc:
        report = invalid_report(str(exc))
        fmt = "json"
    except (InvalidFixture, OSError, ValueError):
        report = invalid_report("unreadable_or_unsafe")
        fmt = "json"
    code = 0 if report["status"] == "COMPATIBLE" else (2 if report["status"] == "INVALID" else 1)
    _emit(report, fmt)
    return code


def report_main(argv=None):
    parser = _Parser(
        description="Export a saved matrix/corpus report or evaluate results offline.",
        add_help=True,
        allow_abbrev=False,
    )
    parser.add_argument("fixture", nargs="?", metavar="REPORT.json")
    parser.add_argument("--input", dest="input_path")
    parser.add_argument("--format", choices=REPORT_FORMATS, default="json")
    try:
        args = parser.parse_args(argv)
        if args.input_path is not None and args.fixture is not None:
            raise MatrixInvalid("invalid_arguments")
        path = args.input_path if args.input_path is not None else args.fixture
        if not path:
            raise MatrixInvalid("invalid_arguments")
        try:
            loaded = _load_json(path)
        except MatrixInvalid as exc:
            if str(exc) != "invalid_json":
                raise
            report = evaluate_records(load_results(path))
        else:
            saved = _as_saved_report(loaded)
            report = saved if saved is not None else evaluate_records(records_from_value(loaded))
        fmt = args.format
    except MatrixInvalid as exc:
        report = invalid_report(str(exc))
        fmt = "json"
    except (InvalidFixture, OSError, ValueError):
        report = invalid_report("unreadable_or_unsafe")
        fmt = "json"
    code = 0 if report["status"] == "COMPATIBLE" else (2 if report["status"] == "INVALID" else 1)
    _emit(report, fmt)
    return code
