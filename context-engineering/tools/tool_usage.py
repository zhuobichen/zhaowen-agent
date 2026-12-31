#!/usr/bin/env python3
"""统计工具的真实调用次数，和「常驻成本」交叉，决定哪些该做成按需。

用法：
    # 1) 先拿到当前工具目录（含 token 成本）
    python ctx_audit.py <某个会话> --dump-tools tools.json

    # 2) 数调用（默认扫整个 sessions 根目录）
    python tool_usage.py tools.json
    python tool_usage.py tools.json --days 30
    python tool_usage.py tools.json --root "$DSH_HOME/sessions"

⚠ 一条实测教训（写这个脚本的直接原因）：
   **只数 `tool/call`，不要数工具名在日志里出现的次数。**
   第一版按字符串搜 `mcp__pinky__`，得到「196 个会话用过它」——那其实是
   `request/header` 里的工具定义，是「被注入」的证据，不是「被调用」。
   两者差了十几倍，据此做决策会把该按需的全留下。

输出三档（文档 05 的「怎么挑哪些该按需」用的就是这张表）：

    0 次调用      → 最该按需（但要按用途过一遍，见下）
    1–50 次       → 看情况
    >50 次        → 常驻

⚠ 第二课：**0 次的那批不都该删**。
   `tdocs_schema` / `tdocs_call` 是两步调用的第二步、`list_mcp_resources` 是结构件、
   `qqmail_get_message` 是另一个会话在读邮件——计数为 0 可能是「真的没用」，
   也可能是「它是别的工具的下游」。圈之前按用途过一遍，别只看数字。

⚠ 第三课：**「读到 EOF」不等于「读完了」**。
   会话日志是**多帧** zstd（本机 402 份会话实测每份 2–29,424 帧，中位 49），活跃会话写入过程中崩溃或截断
   会留下残帧。`stream_reader()` 对截断是静默的：只返回已解出的部分，不抛异常——
   于是「少算了多少条调用」会被记成「这个会话完整读完了」。
   现在逐帧校验帧结束标记，截断/坏帧的会话**整份跳过并单独报出**，不计入「完整读完的会话数」；
   判据与理由见 `_FrameStream` 的 docstring。
"""
from __future__ import annotations

import argparse
import glob
import io
import json
import os
import sys
import time
from collections import Counter, defaultdict

try:
    import zstandard
except ImportError:
    sys.exit("需要 zstandard：pip install zstandard")

A, C = 1 / 3.6, 1 / 1.45   # ASCII / CJK 的 chars-per-token 初值
SCALE = 1.08               # 与 plugin-gate 的 estimateTokens 对齐（实测 ±1%）


class IncompleteSession(Exception):
    """会话日志读到一半就没了（截断帧 / 坏帧 / 尾部残字节），不能算「完整读完」。"""


class _FrameStream(io.RawIOBase):
    """把「多帧拼接的 zstd 文件」按帧拼成一条字节流，不完整就抛 IncompleteSession。

    为什么不用 `ZstdDecompressor().stream_reader()`：
      它会静默吞掉截断和坏帧。实测（zstandard 0.23.0）末帧截到 70% 时
      `stream_reader(...).read()` 只返回前几帧解出的字节，**不抛 ZstdError**；
      据此统计会把「少算了 50 条调用」当成「这个会话完整读完」，正是要修掉的静默漏算。

    「读完但没读全」的判据（只用稳定的公开 API：decompressobj 的 .eof / .unused_data，
    不依赖 read_across_frames 的默认值——那个默认值在版本之间变过，0.23.0 默认就会跨帧读）：

      1. 截断：每一帧都必须自己走到 zstd 的**帧结束标记**（decompress 后 `.eof` 变 True）。
         文件读到 EOF（read 返回 b''）时当前帧 `.eof` 还是 False → 该帧被截断 → 报错。
      2. 坏字节：帧头 magic 不对、块数据坏、未知帧——`decompressobj()` / `decompress()`
         抛 `zstandard.ZstdError` → 转成 IncompleteSession 报错。
      3. 尾部残字节：上一帧 `.unused_data` 里的字节会当成下一帧的开头继续解；
         它若解不开，就落到第 2 条。所以「文件读到了 EOF 却还有没消费完的字节」
         不会伪装成读完。

    不拿「解压字节数 vs 帧头声明长度」做判据：流式写出的帧可以省略 content size，
    声明长度常常不存在；「这一帧收尾了没有」的权威标记是帧结束标记（.eof），不是长度。
    """

    CHUNK = 1 << 16   # 压缩数据一次喂 64 KiB，解压出的量交给 pending 分次交付

    def __init__(self, path: str):
        super().__init__()
        self._path = path
        self._file = open(path, "rb")
        self._decompressor = zstandard.ZstdDecompressor()
        self._obj = None      # 当前帧的解压对象；None = 该开新帧了
        self._fed = False     # 当前帧是否已经喂进过字节
        self._carry = b""     # 上一帧结束后多读进来的字节（属于下一帧）
        self._pending = b""   # 已解出、还没交给调用方的字节
        self._finished = False

    def readable(self) -> bool:
        return True

    def close(self) -> None:
        try:
            self._file.close()
        finally:
            super().close()

    def readinto(self, buffer) -> int:
        view = memoryview(buffer)
        while True:
            if self._pending:
                n = min(len(self._pending), len(view))
                view[:n] = self._pending[:n]
                self._pending = self._pending[n:]
                return n
            if self._finished:
                return 0
            data = self._pump()
            if data is None:          # 干净读到文件末尾（最后一帧已收尾）
                self._finished = True
                return 0
            self._pending = data

    def _pump(self):
        """推进一帧，返回下一段解压字节；返回 None 表示干净结束。"""
        if self._obj is None:
            self._obj = self._decompressor.decompressobj()
            self._fed = False
        chunk = self._carry or self._file.read(self.CHUNK)
        if not chunk:
            # 文件到底了：只有「当前帧已经收到帧结束标记」才算完整读完
            if self._obj is not None and self._fed:
                raise IncompleteSession(
                    f"最后一帧不完整：读到文件末尾仍没有帧结束标记（截断）：{self._path}")
            self._obj = None
            self._carry = b""
            return None
        self._carry = b""
        try:
            data = self._obj.decompress(chunk)
        except zstandard.ZstdError as error:
            raise IncompleteSession(
                f"帧解压失败（坏字节/未知帧）：{error}：{self._path}") from error
        self._fed = True
        if self._obj.eof:
            # 这一帧收尾了；unused_data 是下一帧的开头（可能为空）
            self._carry = self._obj.unused_data
            self._obj = None
        return data


def cjk_count(s: str) -> int:
    return sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff")


def est_tokens(obj: dict) -> float:
    s = json.dumps(obj, ensure_ascii=False)
    c = cjk_count(s)
    return ((len(s) - c) * A + c * C) * SCALE


def default_root():
    home = os.getenv("DSH_HOME") or os.path.expanduser("~/.dsh")
    return os.path.join(home, "sessions")


def read_events(path: str):
    # 逐帧流式读（不把整个会话读进内存）；帧截断/损坏会抛 IncompleteSession，
    # 绝不把「读到一半」当成「读完」。见 _FrameStream 的判据说明。
    with io.BufferedReader(_FrameStream(path)) as stream:
        with io.TextIOWrapper(stream, encoding="utf-8", errors="replace") as lines:
            for line in lines:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict) and isinstance(event.get("data"), dict):
                    yield event


def source_of(name: str) -> str:
    if name.startswith("mcp__"):
        parts = name.split("__")
        return "mcp:" + (parts[1] if len(parts) > 1 else "?")
    return "native:" + name.split("_")[0]


class ScanResult:
    """一次扫描的完整结果：完整读完的会话数、被跳过的会话，以及各自的原因。"""

    def __init__(self):
        self.calls: Counter = Counter()
        self.complete = 0        # 每一帧都收到帧结束标记的会话数（只有这些才累加调用）
        self.incomplete = 0      # 截断 / 坏帧，整份跳过
        self.unreadable = 0      # 打不开 / 读取 IO 失败，整份跳过
        self.empty = 0           # 读完了，但一条有效事件都没有（与旧行为一致：不计入）
        self.problems: list[tuple[str, str]] = []

    @property
    def skipped(self) -> int:
        return self.incomplete + self.unreadable


def scan_calls(paths: list[str], verbose: bool = False) -> ScanResult:
    """扫一遍会话，返回 ScanResult。

    只有「完整读完」的会话才计入 calls / complete；截断或坏帧的会话**整份跳过**并计入
    incomplete，原因放进 problems——不做「读到哪算哪」的部分统计，
    因为那正是调用次数被静默少算的来源。
    """
    result = ScanResult()
    for i, p in enumerate(paths, 1):
        session_calls = Counter()
        any_events = False
        try:
            for event in read_events(p):
                any_events = True
                if event.get("type") == "tool/call":
                    name = event["data"].get("name")
                    if isinstance(name, str) and name:
                        session_calls[name] += 1
        except IncompleteSession as error:
            result.incomplete += 1
            result.problems.append((p, str(error)))
            if verbose:
                print(f"  跳过 {os.path.basename(os.path.dirname(p))}：{error}", file=sys.stderr)
            continue
        except zstandard.ZstdError as error:
            result.incomplete += 1
            result.problems.append((p, f"ZstdError：{error}"))
            if verbose:
                print(f"  跳过 {os.path.basename(os.path.dirname(p))}：{error}", file=sys.stderr)
            continue
        except OSError as error:
            result.unreadable += 1
            result.problems.append((p, f"读取失败：{error}"))
            if verbose:
                print(f"  跳过 {os.path.basename(os.path.dirname(p))}：{error}", file=sys.stderr)
            continue
        if not any_events:
            result.empty += 1
            continue
        result.complete += 1
        result.calls.update(session_calls)
        if verbose and i % 20 == 0:
            print(f"  已扫 {i}/{len(paths)} 个会话…", file=sys.stderr)
    return result


def collect_calls(paths: list[str], verbose: bool) -> tuple[Counter, int]:
    """返回 (工具名 → 调用次数, 完整读完的会话数)。

    截断/坏帧的会话不在这里体现；需要知道跳过了几个、为什么跳过，用 scan_calls。
    """
    result = scan_calls(paths, verbose)
    return result.calls, result.complete


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("tools", help="ctx_audit.py --dump-tools 写出的工具目录 json")
    ap.add_argument("--root", default=default_root(),
                    help="会话根目录，默认 $DSH_HOME/sessions 或 ~/.dsh/sessions")
    ap.add_argument("--days", type=float, default=0, help="只看最近 N 天有更新的会话（0=全部）")
    ap.add_argument("--limit", type=int, default=0, help="最多扫多少个最新会话（0=全部）")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    root = os.path.expandvars(args.root)
    with open(args.tools, encoding="utf-8") as stream:
        tools = json.load(stream)
    if not isinstance(tools, list) or any(
            not isinstance(t, dict) or not isinstance(t.get("name"), str)
            or not t["name"].strip() for t in tools):
        sys.exit("工具目录必须是含非空 name 的对象列表")
    names = {t["name"] for t in tools}
    if len(names) != len(tools):
        sys.exit("工具目录存在重复名称，无法可靠地统计调用")
    paths = sorted(glob.glob(os.path.join(root, "**", "session.v4.jsonl.zstd"), recursive=True),
                   key=os.path.getmtime, reverse=True)
    if args.days > 0:
        cutoff = time.time() - args.days * 86400
        paths = [p for p in paths if os.path.getmtime(p) >= cutoff]
    if args.limit > 0:
        paths = paths[: args.limit]
    if not paths:
        sys.exit(f"没找到会话日志：{root}")

    print(f"扫描 {len(paths)} 个会话（root={root}）…", file=sys.stderr)
    report = scan_calls(paths, args.verbose)
    calls, scanned = report.calls, report.complete

    if not scanned:
        sys.exit("所有会话读取失败，不能推断工具未使用")
    if report.skipped:
        print(f"注意：{report.incomplete} 个会话截断/帧损坏、{report.unreadable} 个读取失败——"
              f"已整份跳过，不计入统计（只有每一帧都完整读到的会话才累加）：", file=sys.stderr)
        for path, reason in report.problems[:5]:
            print(f"        {os.path.basename(os.path.dirname(path))}：{reason}", file=sys.stderr)
        if len(report.problems) > 5:
            print(f"        …另有 {len(report.problems) - 5} 个", file=sys.stderr)
    elif scanned < len(paths):
        print(f"注意：只成功读取 {scanned}/{len(paths)} 个会话，以下为部分统计", file=sys.stderr)

    # ── 按工具列表做三档 ──
    buckets = {"0 次": [], "1–50 次": [], ">50 次": []}
    total_calls = 0
    for t in tools:
        n = calls.get(t["name"], 0)
        total_calls += n
        key = "0 次" if n == 0 else ("1–50 次" if n <= 50 else ">50 次")
        buckets[key].append((n, t))

    print(f"\n扫过 {scanned} 个完整读完的会话，累计 tool/call {sum(calls.values()):,} 次，其中目录内 {total_calls:,} 次；"
          f"当前工具目录 {len(tools)} 个（另有 {report.skipped} 个会话因截断/损坏未计入）\n")

    print("=== 按调用次数分档 ===")
    print(f"{'档':10s} {'工具数':>6s} {'字符':>10s} {'≈token':>9s}")
    for key, items in buckets.items():
        chars = sum(len(json.dumps(t, ensure_ascii=False)) for _, t in items)
        tok = sum(est_tokens(t) for _, t in items)
        print(f"{key:10s} {len(items):6d} {chars:10,d} {tok:9,.0f}")

    # ── 按来源汇总（这个是「哪个 MCP 最贵」的答案）──
    print("\n=== 按来源 ===")
    agg = defaultdict(lambda: [0, 0, 0.0])   # 工具数 / 字符 / token
    called = defaultdict(int)
    for t in tools:
        s = source_of(t["name"])
        agg[s][0] += 1
        agg[s][1] += len(json.dumps(t, ensure_ascii=False))
        agg[s][2] += est_tokens(t)
        called[s] += calls.get(t["name"], 0)
    print(f"{'来源':26s} {'工具':>5s} {'≈token':>9s} {'调用':>7s}  {'每个工具被调':>12s}")
    for s, (n, chars, tok) in sorted(agg.items(), key=lambda kv: -kv[1][2])[:15]:
        per = called[s] / n if n else 0
        print(f"{s:26s} {n:5d} {tok:9,.0f} {called[s]:7,d}  {per:12.1f}")

    # ── 0 次但成本最高的 Top ──
    zero = sorted(buckets["0 次"], key=lambda x: -est_tokens(x[1]))[:15]
    if zero:
        print("\n=== 0 次调用里最贵的 15 个（按用途过一遍再决定）===")
        for _, t in zero:
            print(f"  {est_tokens(t):7,.0f} tok  {t['name']}")

    unknown = [n for n in calls if n not in names]
    if unknown:
        print(f"\n（另有 {len(unknown)} 个工具本次被调用但不在当前目录里，仅计入总数；"
              f"如 {', '.join(unknown[:3])}）")


if __name__ == "__main__":
    main()
