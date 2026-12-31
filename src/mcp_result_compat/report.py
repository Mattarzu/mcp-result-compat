"""Deterministic JSON, Markdown, and self-contained HTML report exporters."""
from html import escape
import json

REPORT_FORMATS = ("json", "markdown", "html")
CORPUS_SCHEMA = "mcp-result-corpus/v1"
MATRIX_SCHEMA = "mcp-result-matrix/v1"
PROFILE_IDS = (
    "legacy-2024-11-05",
    "spec-2025-11-25",
    "spec-2026-07-28",
    "client-strict",
    "client-text-only",
    "client-size-capped",
    "json-utf8-safe",
)

_HTML_STYLE = (
    "body{font-family:sans-serif;margin:1.5rem;color:#111;background:#fff}"
    "table{border-collapse:collapse;width:100%;margin:1rem 0}"
    "th,td{border:1px solid #ccc;padding:.35rem .5rem;text-align:left}"
    "th{background:#f4f4f4}"
    ".COMPATIBLE,.PASS{color:#0a0}"
    ".INCOMPATIBLE,.REGRESSION,.FAIL{color:#a00}"
    ".INVALID{color:#a60}"
)


def markdown_cell(value):
    if type(value) is int:
        value = f"#{value}"
    return "".join(
        char if char == " " or (char.isascii() and char.isalnum()) else f"&#{ord(char)};"
        for char in str(value)
    )


def html_text(value):
    """Escape a report cell for HTML text and quoted attributes."""
    if type(value) is int:
        value = f"#{value}"
    return escape(str(value), quote=True)


def render_json(report):
    return json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def render_matrix_markdown(report):
    lines = [
        "# MCP tool-result compatibility matrix",
        "",
        f"Estado: {markdown_cell(report['status'])}",
        f"Mode: {markdown_cell(report['mode'])}",
        "",
    ]
    if report.get("profiles") != list(PROFILE_IDS):
        lines += ["Perfiles elegidos · " + ", ".join(map(markdown_cell, report["profiles"])), ""]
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
            lines.append("|  | none |  |  |")
        if report["current"]["status"] == "INCOMPATIBLE":
            lines += [
                "",
                "## Incompatibilidades actuales",
                "",
                "| Result | Profile | Reason |",
                "| --- | --- | --- |",
            ]
            for result in report["current"]["results"]:
                for profile in result["profiles"]:
                    if profile["status"] == "INCOMPATIBLE":
                        cells = (result["id"], profile["id"], profile["reason"])
                        lines.append("| " + " | ".join(map(markdown_cell, cells)) + " |")
    return "\n".join(lines)


def _html_table(headers, rows):
    head = "".join(f"<th>{html_text(name)}</th>" for name in headers)
    body = []
    for row in rows:
        cells = "".join(f"<td>{html_text(cell)}</td>" for cell in row)
        body.append(f"<tr>{cells}</tr>")
    if not body:
        span = len(headers)
        body.append(f'<tr><td colspan="{span}">none</td></tr>')
    return (
        "<table><thead><tr>" + head + "</tr></thead><tbody>"
        + "".join(body) + "</tbody></table>"
    )


def _html_document(title, status, sections):
    status_class = html_text(status)
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8">',
        f"<title>{html_text(title)}</title>",
        f"<style>{_HTML_STYLE}</style></head><body>",
        f"<h1>{html_text(title)}</h1>",
        f'<p>Status: <strong class="{status_class}">{html_text(status)}</strong></p>',
    ]
    parts.extend(sections)
    parts.append("</body></html>")
    return "".join(parts)


def render_matrix_html(report):
    sections = [f"<p>Mode: {html_text(report.get('mode', ''))}</p>"]
    profiles = report.get("profiles") or []
    if profiles and profiles != list(PROFILE_IDS):
        sections.append(
            "<p>Profiles: " + ", ".join(html_text(item) for item in profiles) + "</p>"
        )
    if report.get("mode") == "compare":
        rows = [
            (item["id"], item["kind"], item.get("profile", ""), item["reason"])
            for item in report.get("regressions") or []
        ]
        sections.append("<h2>Regressions</h2>")
        sections.append(_html_table(("Result", "Kind", "Profile", "Reason"), rows))
        current = report.get("current") or {}
        fail_rows = []
        for result in current.get("results") or []:
            for profile in result.get("profiles") or []:
                if profile.get("status") == "INCOMPATIBLE":
                    fail_rows.append((result["id"], profile["id"], profile["reason"]))
        if fail_rows:
            sections.append("<h2>Current incompatibilities</h2>")
            sections.append(_html_table(("Result", "Profile", "Reason"), fail_rows))
    else:
        rows = []
        for result in report.get("results") or []:
            for profile in result.get("profiles") or []:
                rows.append((result["id"], profile["id"], profile["status"], profile["reason"]))
        sections.append(_html_table(("Result", "Profile", "Status", "Reason"), rows))
    return _html_document("MCP tool-result compatibility matrix", report["status"], sections)


def render_corpus_markdown(report):
    lines = [
        "# MCP compatibility regression corpus",
        "",
        f"Estado: {markdown_cell(report['status'])}",
        f"Corpus: {markdown_cell(report.get('corpus', ''))}",
        f"Version: {markdown_cell(report.get('version', ''))}",
        "",
        "| Case | Kind | Status | Reason |",
        "| --- | --- | --- | --- |",
    ]
    for case in report.get("cases") or []:
        cells = (
            markdown_cell(case["id"]),
            markdown_cell(case["kind"]),
            markdown_cell(case["status"]),
            markdown_cell(case["reason"]),
        )
        lines.append("| " + " | ".join(cells) + " |")
    counts = report.get("counts") or {}
    lines += [
        "",
        "Conteo: "
        + ", ".join(
            f"{markdown_cell(name)}: {markdown_cell(str(counts.get(name, 0)))}"
            for name in ("PASS", "FAIL")
        ),
    ]
    return "\n".join(lines)


def render_corpus_html(report):
    rows = [
        (case["id"], case["kind"], case["status"], case["reason"])
        for case in report.get("cases") or []
    ]
    sections = [
        f"<p>Corpus: {html_text(report.get('corpus', ''))}</p>",
        f"<p>Version: {html_text(report.get('version', ''))}</p>",
        _html_table(("Case", "Kind", "Status", "Reason"), rows),
    ]
    return _html_document("MCP compatibility regression corpus", report["status"], sections)


def _is_corpus(report):
    return report.get("schema") == CORPUS_SCHEMA or report.get("mode") == "corpus"


def render_markdown_report(report):
    if _is_corpus(report):
        return render_corpus_markdown(report)
    return render_matrix_markdown(report)


def render_html(report):
    if _is_corpus(report):
        return render_corpus_html(report)
    return render_matrix_html(report)


def render_report(report, fmt):
    if fmt == "json" or report.get("status") == "INVALID":
        return render_json(report)
    if fmt == "markdown":
        return render_markdown_report(report)
    if fmt == "html":
        return render_html(report)
    raise ValueError("invalid_format")
