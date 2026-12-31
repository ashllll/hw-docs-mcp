"""Unit tests for hw-docs-mcp security & engine fixes (HD-01..HD-07)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))


class TestHwDocsSecurityAndEngine(unittest.TestCase):
    def test_hd05_reject_xml_dtd_and_entities(self) -> None:
        # Import only the helper safely without requiring optional FastAPI/httpx
        import ast

        src = (ROOT / "app" / "engine.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        fn_node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_reject_xml_dtd_or_entities")
        mod = ast.Module(body=[fn_node], type_ignores=[])
        ns: dict = {}
        exec(compile(mod, "engine.py", "exec"), ns)
        reject = ns["_reject_xml_dtd_or_entities"]

        with tempfile.TemporaryDirectory() as td:
            bad_dtd = Path(td) / "bad.svd"
            bad_dtd.write_text('<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY x "y">]><device/>', encoding="utf-8")
            with self.assertRaises(ValueError):
                reject(str(bad_dtd))

            # HD-R2-01: DTD past 256 KiB must still be rejected
            late_dtd = Path(td) / "late_bad.svd"
            pad = " " * (260 * 1024)
            late_dtd.write_text(f'<?xml version="1.0"?>{pad}<!DOCTYPE lol [<!ENTITY a "x">]><device/>', encoding="utf-8")
            with self.assertRaises(ValueError):
                reject(str(late_dtd))

            # HD-R2-01: Benign XML comment containing <!DOCTYPE text must be allowed
            comment_ok = Path(td) / "comment_ok.svd"
            comment_ok.write_text('<?xml version="1.0"?><!-- no <!DOCTYPE allowed --><device><name>OK</name></device>', encoding="utf-8")
            reject(str(comment_ok))

            # HD-R3-01: Malformed XML prefix + DOCTYPE must fail closed with ValueError
            for name, payload in (
                ("malformed_prefix.svd", '<?xml version="1.0"?><device><!-- unclosed? --> &bad; <!DOCTYPE lol [<!ENTITY a "x">]></device>'),
                ("unclosed_tag.svd", '<?xml version="1.0"?><root><a><!DOCTYPE lol [<!ENTITY a "x">]>'),
                ("trailing_junk.svd", '<?xml version="1.0"?><root><a/></root><!DOCTYPE lol [<!ENTITY a "x">]>'),
            ):
                bad_xml = Path(td) / name
                bad_xml.write_text(payload, encoding="utf-8")
                with self.assertRaises(ValueError, msg=name):
                    reject(str(bad_xml))

            good = Path(td) / "good.svd"
            good.write_text('<?xml version="1.0"?><device><name>TEST</name></device>', encoding="utf-8")
            reject(str(good))

    def test_hd01_hd02_hd03_hd04_static_and_logic_contracts(self) -> None:
        main_src = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn("PROTECT_REST_MUTATIONS = bool(MCP_AUTH_TOKEN)", main_src)
        self.assertIn("if not parsed_host or parsed_host not in allowed_hosts:", main_src)
        self.assertIn('replace("\\\\", "/")', main_src)
        self.assertIn("if TRUST_PROXY_HEADERS:", main_src)

        engine_src = (ROOT / "app" / "engine.py").read_text(encoding="utf-8")
        self.assertIn("def _probe_sqlite_extensions_locked", engine_src)
        self.assertIn("_reject_xml_dtd_or_entities(path)", engine_src)

        mjs_src = (ROOT / "clients" / "mcp" / "hw-docs-mcp.mjs").read_text(encoding="utf-8")
        self.assertIn("finally {\n        clearTimeout(t);", mjs_src)
        self.assertIn("firstErr?.status === 401 || firstErr?.status === 403", mjs_src)

        ui_src = (ROOT / "app" / "ui.py").read_text(encoding="utf-8")
        self.assertIn("sessionStorage.getItem('hw_docs_token')", ui_src)
        self.assertIn("authHeaders()", ui_src)


if __name__ == "__main__":
    unittest.main()
