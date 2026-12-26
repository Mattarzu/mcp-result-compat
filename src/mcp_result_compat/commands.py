"""CLI entry points for corpus validation, report export, and baseline diffs."""
import argparse
import os
import sys

from mcp_result_compat.codec import InvalidFixture, parse_json, read_file
from mcp_result_compat.matrix import (
    MATRIX_SCHEMA,
    MAX_MATRIX_BYTES,
    PROFILE_IDS,
    MatrixInvalid,
    compare_records,
    evaluate_records,
    invalid_report,
    load_results,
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


def _as_saved_report(value):
    if not isinstance(value, dict):
        return None
    schema = value.get("schema")
    mode = value.get("mode")
    status = value.get("status")
    if schema == MATRIX_SCHEMA and mode in {"matrix", "compare"} and isinstance(status, str):
        return value
    if schema == CORPUS_SCHEMA and mode == "corpus" and isinstance(status, str):
        return value
    return None


def diff_main(argv=None):
    parser = _Parser(description="Diff two MCP tool-result fixtures.", add_help=True, allow_abbrev=False)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--current", required=True)
    parser.add_argument("--profile", action="append", choices=PROFILE_IDS)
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
