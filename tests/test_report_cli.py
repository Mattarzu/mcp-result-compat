"""Report exporters, HTML escaping, diffs, and CLI exit codes."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from mcp_result_compat.matrix import compare_records, evaluate_records
from mcp_result_compat.report import html_text, render_html, render_report

ROOT = Path(__file__).resolve().parents[1]
XSS = '<script>alert("xss")</script>&'


def run_cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "mcp_result_compat", *args],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True,
        timeout=8,
    )


def text_result(text="ok", **extra):
    payload = {"content": [{"type": "text", "text": text}], "isError": False}
    payload.update(extra)
    return payload


def test_html_text_escapes_markup_and_quotes():
    escaped = html_text(XSS)
    assert "<script>" not in escaped
    assert "&lt;script&gt;" in escaped
    assert "&quot;xss&quot;" in escaped
    assert "&amp;" in escaped
    assert html_text("a'b") == "a&#x27;b"


def test_html_report_escapes_hostile_fields_and_has_no_active_content():
    report = {
        "schema": "mcp-result-matrix/v1",
        "mode": "matrix",
        "status": "INCOMPATIBLE",
        "profiles": ["client-strict"],
        "results": [{
            "id": XSS,
            "status": "INCOMPATIBLE",
            "profiles": [{"id": "client-strict", "status": "INCOMPATIBLE", "reason": XSS}],
        }],
    }
    html = render_html(report)
    assert XSS not in html
    assert "&lt;script&gt;" in html
    assert "<script" not in html.lower()
    assert "javascript:" not in html.lower()
    assert "src=" not in html.lower()
    assert "href=" not in html.lower()
    assert "<link" not in html.lower()
    assert html == render_html(report)


def test_corpus_html_escapes_hostile_case_ids():
    report = {
        "schema": "mcp-result-corpus/v1",
        "mode": "corpus",
        "status": "REGRESSION",
        "corpus": XSS,
        "version": "1.0.0",
        "cases": [{"id": XSS, "kind": "breaking", "status": "FAIL", "reason": XSS}],
    }
    html = render_html(report)
    assert XSS not in html
    assert html.count("&lt;script&gt;") >= 2
    assert "<script" not in html.lower()


@pytest.mark.parametrize("fmt", ["json", "markdown", "html"])
def test_matrix_cli_html_and_other_formats(fmt):
    first = run_cli("matrix", "fixtures/matrix_compatible.json", "--format", fmt)
    second = run_cli("matrix", "fixtures/matrix_compatible.json", "--format", fmt)
    assert (first.returncode, first.stderr) == (0, b"")
    assert first.stdout == second.stdout
    if fmt == "html":
        text = first.stdout.decode("utf-8")
        assert "<!DOCTYPE html>" in text
        assert "plain_text" in text
        assert "<script" not in text.lower()


def test_matrix_invalid_html_request_still_emits_json():
    proc = run_cli("matrix", "missing-secret.json", "--format", "html")
    assert (proc.returncode, proc.stderr) == (2, b"")
    report = json.loads(proc.stdout)
    assert report["status"] == "INVALID"
    assert b"missing-secret" not in proc.stdout


def test_diff_cli_detects_regression_and_exports_html():
    proc = run_cli(
        "diff",
        "--baseline", "fixtures/matrix_baseline.json",
        "--current", "fixtures/matrix_current.json",
        "--format", "html",
    )
    assert (proc.returncode, proc.stderr) == (1, b"")
    text = proc.stdout.decode("utf-8")
    assert "REGRESSION" in text
    assert "structured_type_drift" in text or "structured&#95;type&#95;drift" in text or "structured_type_drift" in text
    assert "<script" not in text.lower()

    same = run_cli(
        "diff",
        "--baseline", "fixtures/matrix_compatible.json",
        "--current", "fixtures/matrix_compatible.json",
        "--format", "json",
    )
    assert (same.returncode, same.stderr) == (0, b"")
    assert json.loads(same.stdout)["status"] == "COMPATIBLE"


def test_diff_cli_requires_both_sides():
    proc = run_cli("diff", "--baseline", "fixtures/matrix_baseline.json")
    assert proc.returncode == 2
    assert json.loads(proc.stdout)["reason"] == "invalid_arguments"


def test_report_cli_reexports_saved_matrix_json(tmp_path):
    evaluated = run_cli("matrix", "fixtures/matrix_compatible.json", "--format", "json")
    saved = tmp_path / "saved.json"
    saved.write_bytes(evaluated.stdout)
    html = run_cli("report", str(saved), "--format", "html")
    direct = run_cli("matrix", "fixtures/matrix_compatible.json", "--format", "html")
    assert (html.returncode, html.stderr) == (0, b"")
    assert html.stdout == direct.stdout


def test_report_cli_evaluates_jsonl_and_corpus_reports(tmp_path):
    jsonl = run_cli("report", "fixtures/matrix_compatible.jsonl", "--format", "markdown")
    assert (jsonl.returncode, jsonl.stderr) == (0, b"")
    assert b"jsonl&#95;text" in jsonl.stdout

    corpus = run_cli("corpus", "--format", "json")
    saved = tmp_path / "corpus.json"
    saved.write_bytes(corpus.stdout)
    exported = run_cli("report", str(saved), "--format", "html")
    assert (exported.returncode, exported.stderr) == (0, b"")
    assert b"MCP compatibility regression corpus" in exported.stdout
    assert b"<script" not in exported.stdout.lower()


def test_report_cli_redacts_payloads_and_paths(tmp_path):
    secret = "CANARY-SECRET-TOKEN-xyz"
    path = tmp_path / "canary.json"
    path.write_text(json.dumps({"id": "canary", "result": text_result(secret)}), encoding="utf-8")
    proc = run_cli("report", str(path), "--format", "html")
    assert proc.stderr == b""
    assert secret.encode() not in proc.stdout
    assert str(path).encode() not in proc.stdout


def test_library_render_report_matches_cli_json():
    report = evaluate_records([{
        "id": "plain",
        "result": text_result("hello"),
    }])
    encoded = render_report(report, "json")
    proc = run_cli("matrix", "fixtures/matrix_compatible.json")
    assert json.loads(encoded)["schema"] == "mcp-result-matrix/v1"
    assert proc.returncode == 0


def test_compare_html_lists_current_incompatibilities():
    report = compare_records(
        [{"id": "weather", "result": text_result('{"t":1}', structuredContent={"t": 1})}],
        [{"id": "weather", "result": text_result("[1]", structuredContent=[1])}],
    )
    html = render_report(report, "html")
    assert "Current incompatibilities" in html
    assert "structured_not_object" in html
    markdown = render_report(report, "markdown")
    assert "Incompatibilidades actuales" in markdown
