"""Corpus validator, profile coverage, malformed payloads, and CLI exits."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from mcp_result_compat.corpus import (
    CORPUS_SCHEMA,
    CORPUS_VERSION,
    CorpusInvalid,
    default_corpus_path,
    load_corpus,
    validate_corpus,
)
from mcp_result_compat.matrix import PROFILE_IDS, evaluate_profile, evaluate_records

ROOT = Path(__file__).resolve().parents[1]
CORPUS = load_corpus()
CASES = CORPUS["cases"]
CASE_IDS = [case["id"] for case in CASES]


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


def test_builtin_corpus_is_versioned_and_complete():
    assert CORPUS["schema"] == CORPUS_SCHEMA
    assert CORPUS["version"] == CORPUS_VERSION
    assert CORPUS["profiles"] == list(PROFILE_IDS)
    assert default_corpus_path().is_file()
    fixture = ROOT / "fixtures" / "corpus" / "v1.json"
    assert fixture.read_text(encoding="utf-8") == default_corpus_path().read_text(encoding="utf-8")
    kinds = {case["kind"] for case in CASES}
    assert kinds == {"interop", "breaking", "malformed"}
    assert len(CASES) >= 24
    assert CASE_IDS == sorted(CASE_IDS)


@pytest.mark.parametrize("case", CASES, ids=CASE_IDS)
def test_each_corpus_case_matches_frozen_expectation(case):
    report = validate_corpus()
    finding = next(item for item in report["cases"] if item["id"] == case["id"])
    assert finding["status"] == "PASS"
    assert finding["reason"] == "ok"
    if case["kind"] == "malformed":
        assert case["expect"]["status"] == "INVALID"
        return
    if "result" in case:
        observed = evaluate_records([{"id": case["id"], "result": case["result"]}])
        by_profile = {item["id"]: item for item in observed["results"][0]["profiles"]}
        for profile in PROFILE_IDS:
            assert by_profile[profile]["status"] == case["expect"]["profiles"][profile]["status"]
            assert by_profile[profile]["reason"] == case["expect"]["profiles"][profile]["reason"]


@pytest.mark.parametrize("profile", PROFILE_IDS)
def test_every_profile_has_compatible_and_incompatible_corpus_coverage(profile):
    statuses = set()
    for case in CASES:
        if case["kind"] == "malformed":
            continue
        statuses.add(case["expect"]["profiles"][profile]["status"])
        if "result" in case:
            finding = evaluate_profile(profile, case["result"])
            assert finding["id"] == profile
            assert finding["status"] in {"COMPATIBLE", "INCOMPATIBLE"}
    assert statuses == {"COMPATIBLE", "INCOMPATIBLE"}


def test_validate_corpus_is_compatible_and_redacted():
    report = validate_corpus()
    dumped = json.dumps(report)
    assert report["status"] == "COMPATIBLE"
    assert report["counts"] == {"PASS": len(CASES), "FAIL": 0}
    assert "structuredContent" not in dumped
    assert "synthetic weather" not in dumped
    assert "[truncated]" not in dumped


def test_mutated_expectation_is_a_regression():
    document = json.loads(default_corpus_path().read_text(encoding="utf-8"))
    target = next(case for case in document["cases"] if case["id"] == "plain_text")
    target["expect"]["profiles"]["client-strict"] = {
        "status": "INCOMPATIBLE",
        "reason": "unknown_field",
    }
    target["expect"]["status"] = "INCOMPATIBLE"
    report = validate_corpus(document)
    assert report["status"] == "REGRESSION"
    failed = [item for item in report["cases"] if item["status"] == "FAIL"]
    assert failed == [{
        "id": "plain_text",
        "kind": "interop",
        "status": "FAIL",
        "reason": "profile_mismatch",
        "profile": "client-strict",
    }]


@pytest.mark.parametrize(
    "payload,profile,reason",
    [
        (text_result("ok"), "client-strict", "ok"),
        ({"content": [{"type": "text", "text": "x"}], "structuredContent": {"n": 1}}, "client-strict", "is_error_required"),
        (text_result("[1]", structuredContent=[1]), "spec-2025-11-25", "structured_not_object"),
        (text_result("[1]", structuredContent=[1]), "spec-2026-07-28", "ok"),
        (text_result("ok", structuredContent={"n": 1}), "legacy-2024-11-05", "structured_forbidden"),
        ({"content": [{"type": "image", "data": "QQ==", "mimeType": "image/png"}], "isError": False}, "client-text-only", "non_text_content"),
        (text_result("partial [truncated]"), "client-size-capped", "truncated_content"),
        (text_result("\ud800"), "json-utf8-safe", "unsafe_unicode"),
        ({"content": "nope", "isError": False}, "spec-2025-11-25", "content_not_array"),
        ({"isError": False}, "legacy-2024-11-05", "missing_content"),
    ],
)
def test_profile_edge_payloads(payload, profile, reason):
    finding = evaluate_profile(profile, payload)
    expected = "COMPATIBLE" if reason == "ok" else "INCOMPATIBLE"
    assert finding == {"id": profile, "status": expected, "reason": reason}


def test_corpus_cli_default_exits_zero_and_is_deterministic():
    first = run_cli("corpus")
    second = run_cli("corpus", "--format", "json")
    assert (first.returncode, first.stderr) == (0, b"")
    assert first.stdout == second.stdout
    report = json.loads(first.stdout)
    assert report["status"] == "COMPATIBLE"
    assert report["counts"]["FAIL"] == 0


@pytest.mark.parametrize("fmt", ["json", "markdown", "html"])
def test_corpus_cli_formats_are_deterministic(fmt):
    first = run_cli("corpus", "--format", fmt)
    second = run_cli("corpus", "--format", fmt)
    assert (first.returncode, first.stderr) == (0, b"")
    assert first.stdout == second.stdout
    text = first.stdout.decode("utf-8")
    if fmt == "json":
        assert json.loads(text)["mode"] == "corpus"
    elif fmt == "markdown":
        assert text.startswith("# MCP compatibility regression corpus")
        assert "plain&#95;text" in text
    else:
        assert text.startswith("<!DOCTYPE html>")
        assert "<script" not in text.lower()
        assert "src=" not in text.lower()
        assert "plain_text" in text


def test_corpus_cli_fixture_copy_matches_builtin():
    proc = run_cli("corpus", "--corpus", "fixtures/corpus/v1.json")
    builtin = run_cli("corpus")
    assert (proc.returncode, proc.stderr) == (0, b"")
    assert proc.stdout == builtin.stdout


def test_corpus_cli_invalid_inputs_exit_two_without_leaks(tmp_path):
    missing = tmp_path / "secret-corpus-path.json"
    proc = run_cli("corpus", "--corpus", str(missing), "--format", "html")
    assert (proc.returncode, proc.stderr) == (2, b"")
    assert b"secret-corpus-path" not in proc.stdout
    report = json.loads(proc.stdout)
    assert report["status"] == "INVALID"

    bad = tmp_path / "bad.json"
    bad.write_text('{"schema":"nope"}', encoding="utf-8")
    proc = run_cli("corpus", "--corpus", str(bad), "--format", "markdown")
    assert proc.returncode == 2
    assert json.loads(proc.stdout)["reason"] == "corpus_shape"

    proc = run_cli("corpus", "--format", "xml")
    assert proc.returncode == 2
    assert json.loads(proc.stdout)["status"] == "INVALID"


def test_load_corpus_rejects_symlink(tmp_path):
    link = tmp_path / "alias.json"
    link.symlink_to(default_corpus_path())
    with pytest.raises(CorpusInvalid, match="^unreadable_or_unsafe$"):
        load_corpus(link)
