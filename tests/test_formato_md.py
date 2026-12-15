"""Byte-level compatibility and Markdown examples for the CLI."""
import os
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]


class FormatoMd(unittest.TestCase):
    def run_cli(self, *args):
        proc = subprocess.run(
            [sys.executable, "-m", "mcp_result_compat", *args],
            cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            capture_output=True, timeout=5,
        )
        return proc.returncode, proc.stdout, proc.stderr

    def test_compatible(self):
        fixture = "fixtures/compatible.json"
        expected_json = (
            "{\"cases\":[{\"id\":\"array_new\",\"reason\":\"root_type_matches\",\"status\":\"COMPATIBLE\"},{\"id\":\"null_new\",\"reason\":\"root_type_matches\",\"status\":\"COMPATIBLE\"},{\"id\":\"object_legacy\",\"reason\":\"root_type_matches\",\"status\":\"COMPATIBLE\"},{\"id\":\"object_new\",\"reason\":\"root_type_matches\",\"status\":\"COMPATIBLE\"}],\"schema\":\"mcp-result-compat/v1\",\"status\":\"COMPATIBLE\"}\n"
        ).encode("utf-8")
        expected_md = (
            "# Compatibilidad de resultados MCP\n"
            "\n"
            "Estado: COMPATIBLE\n"
            "\n"
            "| Caso | Estado | Motivo |\n"
            "| --- | --- | --- |\n"
            "| array&#95;new | COMPATIBLE | root&#95;type&#95;matches |\n"
            "| null&#95;new | COMPATIBLE | root&#95;type&#95;matches |\n"
            "| object&#95;legacy | COMPATIBLE | root&#95;type&#95;matches |\n"
            "| object&#95;new | COMPATIBLE | root&#95;type&#95;matches |\n"
            "\n"
            "Conteo: COMPATIBLE: 4, INCOMPATIBLE: 0, NOT&#95;EVALUATED: 0\n"
        ).encode("utf-8")
        self.assertEqual(self.run_cli(fixture), (0, expected_json, b""))
        self.assertEqual(self.run_cli("--formato", "json", fixture), (0, expected_json, b""))
        self.assertEqual(self.run_cli(fixture, "--formato", "md"), (0, expected_md, b""))

    def test_comparacion(self):
        fixture = "fixtures/comparacion.json"
        expected_json = (
            "{\"cases\":[{\"id\":\"full_schema\",\"reason\":\"full_schema\",\"status\":\"NOT_EVALUATED\"},{\"id\":\"missing_required\",\"reason\":\"required_by_consumer\",\"status\":\"INCOMPATIBLE\"},{\"id\":\"not_number\",\"reason\":\"root_type_mismatch\",\"status\":\"INCOMPATIBLE\"},{\"id\":\"null_present\",\"reason\":\"root_type_matches\",\"status\":\"COMPATIBLE\"},{\"id\":\"same_array_new\",\"reason\":\"root_type_matches\",\"status\":\"COMPATIBLE\"},{\"id\":\"same_array_old\",\"reason\":\"legacy_requires_object\",\"status\":\"INCOMPATIBLE\"},{\"id\":\"synthetic_canary\",\"reason\":\"root_type_matches\",\"status\":\"COMPATIBLE\"},{\"id\":\"unmodeled\",\"reason\":\"unknown_revision\",\"status\":\"NOT_EVALUATED\"}],\"schema\":\"mcp-result-compat/v1\",\"status\":\"INCOMPATIBLE\"}\n"
        ).encode("utf-8")
        expected_md = (
            "# Compatibilidad de resultados MCP\n"
            "\n"
            "Estado: INCOMPATIBLE\n"
            "\n"
            "| Caso | Estado | Motivo |\n"
            "| --- | --- | --- |\n"
            "| full&#95;schema | NOT&#95;EVALUATED | full&#95;schema |\n"
            "| missing&#95;required | INCOMPATIBLE | required&#95;by&#95;consumer |\n"
            "| not&#95;number | INCOMPATIBLE | root&#95;type&#95;mismatch |\n"
            "| null&#95;present | COMPATIBLE | root&#95;type&#95;matches |\n"
            "| same&#95;array&#95;new | COMPATIBLE | root&#95;type&#95;matches |\n"
            "| same&#95;array&#95;old | INCOMPATIBLE | legacy&#95;requires&#95;object |\n"
            "| synthetic&#95;canary | COMPATIBLE | root&#95;type&#95;matches |\n"
            "| unmodeled | NOT&#95;EVALUATED | unknown&#95;revision |\n"
            "\n"
            "Conteo: COMPATIBLE: 3, INCOMPATIBLE: 3, NOT&#95;EVALUATED: 2\n"
        ).encode("utf-8")
        self.assertEqual(self.run_cli(fixture), (1, expected_json, b""))
        self.assertEqual(self.run_cli("--formato", "json", fixture), (1, expected_json, b""))
        self.assertEqual(self.run_cli(fixture, "--formato", "md"), (1, expected_md, b""))

    def test_inexistente(self):
        fixture = "fixtures/no-existe.json"
        expected_json = (
            "{\"cases\":[],\"reason\":\"unreadable_or_unsafe\",\"schema\":\"mcp-result-compat/v1\",\"status\":\"INVALID\"}\n"
        ).encode("utf-8")
        expected_md = expected_json
        self.assertEqual(self.run_cli(fixture), (2, expected_json, b""))
        self.assertEqual(self.run_cli("--formato", "json", fixture), (2, expected_json, b""))
        self.assertEqual(self.run_cli(fixture, "--formato", "md"), (2, expected_md, b""))

    def test_formato_desconocido_es_error_argparse(self):
        code, stdout, stderr = self.run_cli("fixtures/compatible.json", "--formato", "xml")
        self.assertEqual((code, stdout), (2, b""))
        self.assertIn(b"argument --formato: invalid choice: 'xml'", stderr)

    def test_ayuda_historica(self):
        expected = "usage: __main__.py [-h] CASES.json\n\nOffline compatibility check for a small, versioned fixture format.\n\npositional arguments:\n  CASES.json\n\noptions:\n  -h, --help  show this help message and exit\n"
        code, stdout, stderr = self.run_cli("--help")
        self.assertEqual((code, stderr), (0, b""))
        program_names = {"__main__.py"}
        if sys.version_info >= (3, 14):
            major, minor = sys.version_info[:2]
            for name in ("python", f"python{major}.{minor}", Path(sys.executable).name):
                program_names.add(f"{name} -m mcp_result_compat")
        self.assertIn(stdout, {
            expected.replace("usage: __main__.py ", f"usage: {prog} ", 1).encode("utf-8")
            for prog in program_names
        })
