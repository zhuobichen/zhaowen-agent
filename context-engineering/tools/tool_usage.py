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
    # Stream all zstd frames. Do not hold a whole session in memory.
    with open(path, "rb") as f, zstandard.ZstdDecompressor().stream_reader(f) as stream:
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


def collect_calls(paths: list[str], verbose: bool) -> tuple[Counter, int]:
    """返回 (工具名 → 调用次数, 扫过的会话数)。"""
    calls: Counter = Counter()
    scanned = 0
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
        except (OSError, zstandard.ZstdError) as error:
            if verbose:
                print(f"  跳过 {os.path.basename(os.path.dirname(p))}：{error}", file=sys.stderr)
            continue
        if not any_events:
            continue
        scanned += 1
        calls.update(session_calls)
        if verbose and i % 20 == 0:
            print(f"  已扫 {i}/{len(paths)} 个会话…", file=sys.stderr)
    return calls, scanned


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
    calls, scanned = collect_calls(paths, args.verbose)

    if not scanned:
        sys.exit("所有会话读取失败，不能推断工具未使用")
    if scanned < len(paths):
        print(f"注意：只成功读取 {scanned}/{len(paths)} 个会话，以下为部分统计", file=sys.stderr)

    # ── 按工具列表做三档 ──
    buckets = {"0 次": [], "1–50 次": [], ">50 次": []}
    total_calls = 0
    for t in tools:
        n = calls.get(t["name"], 0)
        total_calls += n
        key = "0 次" if n == 0 else ("1–50 次" if n <= 50 else ">50 次")
        buckets[key].append((n, t))

    print(f"\n扫过 {scanned} 个会话，累计 tool/call {sum(calls.values()):,} 次，其中目录内 {total_calls:,} 次；"
          f"当前工具目录 {len(tools)} 个\n")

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
