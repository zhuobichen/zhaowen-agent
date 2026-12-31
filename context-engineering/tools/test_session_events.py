import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import zstandard
import ctx_audit
import tool_usage


class SessionTest(unittest.TestCase):
    def test_mixed_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.v4.jsonl.zstd"
            data = b'null\n[]\nnot json\n{"type":"tool/call","data":true}\n{"type":"tool/call","data":{"name":"demo"}}'
            path.write_bytes(zstandard.ZstdCompressor().compress(data))
            self.assertEqual(len(ctx_audit.read_session(path)), 1)
            calls, scanned = tool_usage.collect_calls([path], False)
            self.assertEqual((scanned, calls["demo"]), (1, 1))

    def test_all_invalid_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tools.json").write_text("[]")
            (root / "session.v4.jsonl.zstd").write_bytes(b"broken")
            with patch("sys.argv", ["usage", str(root / "tools.json"), "--root", tmp]):
                with self.assertRaisesRegex(SystemExit, "所有会话读取失败"):
                    tool_usage.main()
