import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
import zstandard
import ctx_audit
import tool_usage


class IntegrityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / "session.v4.jsonl.zstd"
        self.tools = self.root / "tools.json"
        self.header = {"type": "request/header", "data": {"header": {"tools": [{"name": "demo"}]}}}
        self.usage = {"type": "assistant/message", "data": {"usage": {"inputTokens": 10, "cacheReadTokens": 5}}}
        self.write([self.header, self.usage])

    def write(self, events):
        body = "\n".join(json.dumps(e) for e in events).encode()
        self.log.write_bytes(zstandard.ZstdCompressor().compress(body))

    def test_dump_cannot_overwrite_session(self):
        before = self.log.read_bytes()
        with self.assertRaises(SystemExit):
            ctx_audit.analyze(str(self.log), str(self.log))
        self.assertEqual(before, self.log.read_bytes())

    def test_malformed_usage_and_block_do_not_mask_valid_prompt(self):
        bad = {"type": "assistant/message", "data": {"usage": {"inputTokens": "bad"}}}
        msg = {"type": "user/message", "data": {"content": [{"text": None}, {"text": "ok"}]}}
        self.write([self.header, msg, bad, self.usage])
        with redirect_stdout(io.StringIO()) as out:
            ctx_audit.analyze(str(self.log), None)
        self.assertIn("15 tokens", out.getvalue())

    def test_unknown_calls_count_towards_total(self):
        self.tools.write_text('[{"name":"demo"}]')
        self.write([{"type": "tool/call", "data": {"name": n}} for n in ("demo", "other")])
        with patch("sys.argv", ["usage", str(self.tools), "--root", str(self.root)]), \
                redirect_stdout(io.StringIO()) as out:
            tool_usage.main()
        self.assertIn("累计 tool/call 2 次", out.getvalue())

    def test_bad_tool_catalog_cannot_produce_a_report(self):
        for invalid in [[{"name": "demo"}] * 2, [None], {"name": "demo"}]:
            self.tools.write_text(json.dumps(invalid))
            with patch("sys.argv", ["usage", str(self.tools), "--root", str(self.root)]), \
                    self.assertRaises(SystemExit):
                tool_usage.main()

    def test_default_root_matches_the_env_or_home(self):
        with patch.dict("os.environ", {"DSH_HOME": str(self.root)}):
            self.assertEqual(Path(tool_usage.default_root()), self.root / "sessions")

    def test_concatenated_frames_keep_all_records(self):
        self.write([{"type": "tool/call", "data": {"name": "one"}}])
        with self.log.open("ab") as f:
            f.write(zstandard.ZstdCompressor().compress(b'\n{"type":"tool/call","data":{"name":"two"}}'))
        calls, scanned = tool_usage.collect_calls([str(self.log)], False)
        self.assertEqual((scanned, calls["one"], calls["two"]), (1, 1, 1))
