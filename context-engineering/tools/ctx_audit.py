#!/usr/bin/env python3
"""把一个 DSH 会话的上下文拆到 token 级。

用法：
    python ctx_audit.py <session.v4.jsonl.zstd | 会话目录 | sessions 根目录>
    python ctx_audit.py <...> --dump-tools tools.json     # 供 gate_sim / tool_usage 用

（早期这里还写过 `--all`「汇总目录下所有会话」，但**那个参数从来没实现**——
2026-12-08 把这条假承诺删掉了。跨会话统计请用 tool_usage.py。）

它读两样东西：
    request/header      → 当次请求完整的工具定义数组（name / description / parameters）
    assistant/message   → usage.inputTokens / cacheReadTokens（真实 prompt token）

prompt tokens = inputTokens + cacheReadTokens；totalTokens 含输出，不能当 prompt。
字符→token 用「ASCII/3.6 + CJK/1.45」的双参数模型，再用实测 prompt 总量归一，
所以各分项的**占比**可信，绝对值误差几个百分点。
"""
from __future__ import annotations

import argparse
import glob
import io
import json
import os
import sys
import tempfile
from collections import defaultdict

try:
    import zstandard
except ImportError:
    sys.exit("需要 zstandard：pip install zstandard")

# ── 字符分类与估算 ──────────────────────────────────────────────────────
def cjk_count(s: str) -> int:
    return sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff")


A, C = 1 / 3.6, 1 / 1.45  # ASCII、CJK 的 chars/token 初值

def raw_tokens(s: str) -> float:
    c = cjk_count(s)
    return (len(s) - c) * A + c * C


def read_session(path: str) -> list[dict]:
    d = zstandard.ZstdDecompressor()
    with open(path, "rb") as f:
        # 帧头没有 content size，必须流式解压，不能 decompress()
        with d.stream_reader(f) as r:
            text = r.read().decode("utf-8", "replace")
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
            if isinstance(event, dict) and isinstance(event.get("data"), dict):
                out.append(event)
        except json.JSONDecodeError:
            pass
    return out


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b["text"] for b in content
                       if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


def bucket(name: str) -> str:
    if name.startswith("mcp__"):
        parts = name.split("__")
        return "mcp:" + (parts[1] if len(parts) > 1 else "?")
    return "native:" + name.split("_")[0]


def classify(text: str) -> str:
    if "<available_skills>" in text:
        return "skill 清单（system-reminder）"
    if text.startswith("<system-reminder>"):
        return "会话/环境提醒"
    if text.startswith("Time sampled"):
        return "时间上下文"
    if text.startswith("You are an AI agent"):
        return "系统提示"
    return "用户消息"


def pick_file(target: str) -> str:
    if os.path.isfile(target):
        return target
    hits = sorted(glob.glob(os.path.join(target, "**", "session.v4.jsonl.zstd"), recursive=True),
                  key=os.path.getmtime)
    if not hits:
        sys.exit(f"没找到会话日志：{target}")
    return hits[-1]


def analyze(path: str, dump: str | None) -> None:
    if dump and os.path.exists(dump) and os.path.samefile(path, dump):
        sys.exit("导出目标不能与源日志相同")
    events = read_session(path)

    header = None           # 第一条（初始基线）
    header_last = None      # 最后一条（当前状态）
    msgs: list[tuple[str, str]] = []
    usage = None
    first_request_open = True   # 只收首个请求里的消息，之后的不算基线
    for o in events:
        t = o.get("type")
        if t == "request/header" and isinstance(o["data"].get("header"), dict):
            if header is None:
                header = o["data"]["header"]
            header_last = o["data"]["header"]
        elif t == "assistant/message":
            u = o["data"].get("usage") or {}
            if not isinstance(u, dict):
                continue
            # 跳过占位 usage（全 0）：DSH 会先发一条空 usage 的 assistant/message
            counts = [u.get(key, 0) for key in ("inputTokens", "cacheReadTokens")]
            if not all(type(n) is int and n >= 0 for n in counts):
                continue
            if usage is None and sum(counts) > 0:
                usage = u
                first_request_open = False
        elif not first_request_open:
            continue
        elif t == "system/message" and isinstance(o["data"].get("message"), dict):
            msgs.append(("system", text_of(o["data"]["message"].get("content"))))
        elif t == "user/message":
            msg = o["data"].get("message") or o["data"]
            if isinstance(msg, dict):
                msgs.append(("user", text_of(msg.get("content"))))

    if header is None or usage is None:
        sys.exit("这个会话里没有 request/header 或 usage，无法拆解")

    for item in (header, header_last):
        catalog = item.get("tools", [])
        if not isinstance(catalog, list) or any(
                not isinstance(tool, dict) or not isinstance(tool.get("name"), str)
                or not tool["name"].strip() for tool in catalog):
            sys.exit("工具目录格式不正确，已停止统计")
    tools = header.get("tools") or []
    prompt = (usage.get("inputTokens") or 0) + (usage.get("cacheReadTokens") or 0)

    # 分项字符
    tool_items = [(t["name"], json.dumps(t, ensure_ascii=False)) for t in tools]
    msg_groups: dict[str, list[str]] = defaultdict(list)
    for _, text in msgs:
        msg_groups[classify(text)].append(text)

    total_raw = sum(raw_tokens(j) for _, j in tool_items) + sum(
        raw_tokens(x) for texts in msg_groups.values() for x in texts)
    scale = (prompt / total_raw) if total_raw else 1.0
    tok = lambda s: raw_tokens(s) * scale

    print(f"会话：{os.path.basename(os.path.dirname(path))}")
    print(f"实测首个 prompt：{prompt:,} tokens"
          f"（input={usage.get('inputTokens') or 0:,} + cacheRead={usage.get('cacheReadTokens') or 0:,}）")
    print(f"校准 scale = {scale:.3f}\n")

    print("=== 消息侧 ===")
    msg_total = 0.0
    for k, texts in sorted(msg_groups.items(), key=lambda kv: -sum(tok(x) for x in kv[1])):
        v = sum(tok(x) for x in texts)
        msg_total += v
        print(f"{v:9,.0f} tok  {sum(len(x) for x in texts):8,d} chars  {k}")

    print("\n=== 工具侧（按来源）===")
    agg: dict[str, list] = defaultdict(lambda: [0, 0, 0.0])
    for name, js in tool_items:
        b = bucket(name)
        agg[b][0] += 1
        agg[b][1] += len(js)
        agg[b][2] += tok(js)
    tool_total = sum(v[2] for v in agg.values())
    for b, (n, chars, t) in sorted(agg.items(), key=lambda kv: -kv[1][2]):
        print(f"{t:9,.0f} tok  {n:3d} tools  {chars:8,d} chars  {b}")

    print(f"\n工具合计 {tool_total:,.0f} tok（{tool_total / prompt * 100:.1f}%）")
    print(f"消息合计 {msg_total:,.0f} tok（{msg_total / prompt * 100:.1f}%）")

    print("\n=== top 10 单个工具 ===")
    for t, (name, js) in sorted(((tok(js), (name, js)) for name, js in tool_items), reverse=True)[:10]:
        print(f"{t:8,.0f} tok  {len(js):7,d} ch  {name}")

    if header_last is not header:
        n_last = len(header_last.get("tools") or [])
        print(f"\n（该会话有多次头：初始 {len(tools)} 个工具，当前 {n_last} 个）")

    if dump:
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(dump)))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(header_last.get("tools") or [], f, ensure_ascii=False, indent=1)
            os.replace(tmp, dump)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        print(f"\n已写出当前工具目录：{dump}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("target", help="会话日志、会话目录，或 sessions 根目录")
    ap.add_argument("--dump-tools", metavar="PATH", default=None)
    args = ap.parse_args()
    analyze(pick_file(args.target), args.dump_tools)


if __name__ == "__main__":
    main()
