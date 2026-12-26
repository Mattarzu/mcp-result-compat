"""Offline MCP result compatibility helpers."""

from mcp_result_compat.corpus import load_corpus, validate_corpus
from mcp_result_compat.matrix import compare_records, evaluate_records, load_results
from mcp_result_compat.report import render_report

__all__ = [
    "compare_records",
    "evaluate_records",
    "load_corpus",
    "load_results",
    "render_report",
    "validate_corpus",
]
