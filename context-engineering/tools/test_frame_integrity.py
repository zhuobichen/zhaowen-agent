import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import zstandard
import tool_usage


def frame(name, count):
    """一帧 = count 条 tool/call，每条一行，帧以换行收尾（否则两帧会首尾粘成一行）。

    带 write_checksum=True：真实会话日志的帧头就是带校验和的（0x04），
    所以这里也按真实格式造数据。
    """
    body = "".join(json.dumps({"type": "tool/call", "data": {"name": name}}) + "\n"
                   for _ in range(count))
    return zstandard.ZstdCompressor(write_checksum=True).compress(body.encode())


class FrameIntegrityTest(unittest.TestCase):
    """回归：截断/坏帧的会话不能被当作「完整读完」静默计入。

    旧实现用 `stream_reader()`，它对截断和坏帧都是静默的：只返回已解出的部分，
    不抛异常，于是 `collect_calls` 返回 scanned=1、调用次数少算一截也没人知道。
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / "session.v4.jsonl.zstd"
        self.tools = self.root / "tools.json"
        self.tools.write_text('[{"name":"demo"}]')

    def scan(self, data):
        self.log.write_bytes(data)
        return tool_usage.scan_calls([str(self.log)], False)

    def test_clean_multi_frame_still_counts_exactly(self):
        result = self.scan(frame("demo", 50) + frame("demo", 50) + frame("demo", 50))
        self.assertEqual((result.complete, result.incomplete, result.skipped), (1, 0, 0))
        self.assertEqual(result.calls["demo"], 150)

    def test_truncated_tail_frame_is_reported_not_counted(self):
        whole = frame("demo", 50) + frame("demo", 50) + frame("demo", 50)
        result = self.scan(whole[: len(whole) - 60])
        self.assertEqual((result.complete, result.incomplete), (0, 1))
        self.assertEqual(dict(result.calls), {})
        self.assertIn("截断", result.problems[0][1])
        # 旧实现在这里返回 scanned=1、只统计前两帧（50 条静默丢失）
        calls, scanned = tool_usage.collect_calls([str(self.log)], False)
        self.assertEqual((scanned, dict(calls)), (0, {}))

    def test_corrupt_middle_frame_is_reported(self):
        bad = frame("demo", 50)
        middle = len(bad) // 2
        bad = bad[:middle] + bytes([bad[middle] ^ 0xFF]) + bad[middle + 1:]
        result = self.scan(frame("demo", 50) + bad + frame("demo", 50))
        self.assertEqual((result.complete, result.incomplete), (0, 1))
        self.assertEqual(dict(result.calls), {})
        self.assertIn("帧解压失败", result.problems[0][1])

    def test_incomplete_session_is_surfaced_in_report(self):
        good, bad = self.root / "good", self.root / "bad"
        good.mkdir()
        bad.mkdir()
        (good / "session.v4.jsonl.zstd").write_bytes(frame("demo", 10))
        (bad / "session.v4.jsonl.zstd").write_bytes(frame("demo", 10)[:-8])
        with patch("sys.argv", ["usage", str(self.tools), "--root", str(self.root)]), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            tool_usage.main()
        # 只有完整读完的那个会话进统计
        self.assertIn("累计 tool/call 10 次", out.getvalue())
        self.assertIn("1 个会话截断/帧损坏", err.getvalue())
        self.assertIn("已整份跳过", err.getvalue())
