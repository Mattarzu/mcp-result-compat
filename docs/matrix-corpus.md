# Compatibility matrix, corpus, and offline reports

Offline, deterministic checks for MCP tool-result envelopes. No network, no
server calls, and no payload values in the exported reports.

## One-command regression check

```sh
export PYTHONPATH=src
python -m mcp_result_compat corpus
python -m mcp_result_compat corpus --format markdown
python -m mcp_result_compat corpus --format html
```

The built-in corpus is `mcp-result-corpus` version `1.0.0`
(`src/mcp_result_compat/data/corpus_v1.json`, mirrored at
`fixtures/corpus/v1.json`). Each case freezes the expected status and reason
for every matrix profile. Exit `0` means every frozen expectation still holds.
Exit `1` means the evaluator drifted. Exit `2` means the corpus or invocation
is invalid.

## Matrix contract

Each envelope is scored against these profiles by default:

| Profile | Kind | Contract |
| --- | --- | --- |
| `legacy-2024-11-05` | strict | `content` blocks limited to `text`, `image`, `resource`; `structuredContent` is forbidden |
| `spec-2025-11-25` | spec | modern block types; `structuredContent` must be a JSON object when present |
| `spec-2026-07-28` | lenient spec | modern block types; any JSON `structuredContent`; `resultType` must be `complete` when present |
| `client-strict` | strict | known fields only, boolean `isError` required, object `structuredContent`, textual fallback |
| `client-text-only` | strict | every block must be `text` |
| `client-size-capped` | strict | at most 32 blocks, 8192-character text, no truncation markers |
| `json-utf8-safe` | lenient | reject NUL and unpaired UTF-16 surrogates |

`isError`, when present, must be a boolean on every profile except
`json-utf8-safe`. Reports list profile IDs, statuses, and constant reason
codes only.

`matrix` and `diff` also accept `--profile client-json-fallback` (library:
`profiles=["client-json-fallback"]`). This opt-in client checks modern content
blocks and, when `structuredContent` is present, requires one complete JSON
text block equal to it. Other blocks may contain prose. Duplicate keys invalidate
that candidate. Object order is ignored, array order and JSON types matter,
and numbers are compared exactly. The v1 corpus retains its seven profiles.

## Diff and report export

```sh
python -m mcp_result_compat matrix fixtures/matrix_compatible.json --format html
python -m mcp_result_compat diff --baseline fixtures/matrix_baseline.json --current fixtures/matrix_current.json --format markdown
python -m mcp_result_compat report fixtures/matrix_compatible.json --format html
```

`--format` accepts `json`, `markdown`, and `html`. HTML is a self-contained
document: inline CSS only, every interpolated value escaped, no scripts, and
no external assets. Invalid inputs still emit JSON so reason codes stay
machine-readable.

`report` accepts a results fixture, a JSONL capture, or a previously saved
matrix/corpus JSON report and re-exports it. `diff` compares two result
fixtures with the same regression rules as `matrix --baseline --current`.
