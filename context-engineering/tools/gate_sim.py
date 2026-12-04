#!/usr/bin/env python3
"""算一个 gate 能力集会放行多少工具、多少 token。

配合 ctx_audit.py --dump-tools 产出的工具目录用：

    python ctx_audit.py <session> --dump-tools tools.json
    python gate_sim.py /path/to/cordis.patch.yml tools.json --profile docs-read
    python gate_sim.py /path/to/cordis.patch.yml tools.json --all

它复刻 plugin-gate 的 planFor 语义：
    specs = profile 的条目 + alwaysOn
    逐条工具：keepTools 命中 → 放行；
             否则看归属，spec 命中工具名或插件包名/fiber → 放行；
             认不出的按 unattributed 策略。
匹配串支持 `xxx*` 前缀通配（服务端给名字加哈希后缀时，写死具体名字会失配）。

两个已知局限：
  * 只按**工具名**匹配，不模拟「按插件包名/fiber 归属」放行（那需要运行时信息）。
  * tools.json 要是**还含那些工具**的目录，否则自然算出 0。
    所以先 `ctx_audit.py <旧会话>` 或者直连远端的会话里 dump，再模拟。
"""
from __future__ import annotations

import argparse
import json
import sys

try:
    import yaml
except ImportError:
    sys.exit("需要 pyyaml：pip install pyyaml")

A, C, SCALE = 1 / 3.6, 1 / 1.45, 1.046


def cjk_count(s: str) -> int:
    return sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff")


def tok(obj) -> float:
    s = json.dumps(obj, ensure_ascii=False)
    c = cjk_count(s)
    return ((len(s) - c) * A + c * C) * SCALE


class Loader(yaml.SafeLoader):
    """放过 !!js 表达式（cordis patch 里用来读环境变量）。"""


Loader.add_multi_constructor("tag:yaml.org,2002:js", lambda l, s, n: l.construct_scalar(n))
Loader.add_multi_constructor("!", lambda l, s, n: l.construct_scalar(n))


def matches(spec: str, value: str) -> bool:
    """plugin-gate 的匹配规则：前缀通配 / 路径包含 / 全等。"""
    if not spec or not value:
        return False
    if spec.endswith("*"):
        return value.startswith(spec[:-1])
    if "/" in spec and ("/" in value or "\\" in value):
        return spec in value
    return spec == value


def find_gate(rows: list) -> dict:
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get("id") == "plugin-gate":
            return row.get("config") or {}
        for item in row.get("insert") or []:
            if isinstance(item, dict) and item.get("id") == "plugin-gate":
                return item.get("config") or {}
    sys.exit("这份 patch 里没有 plugin-gate 配置")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("patch", help="cordis.patch.yml")
    ap.add_argument("tools", help="ctx_audit.py --dump-tools 写出的工具目录 json")
    ap.add_argument("--profile", action="append", default=[], help="要模拟的能力集，可重复")
    ap.add_argument("--all", action="store_true", help="模拟全部能力集")
    args = ap.parse_args()

    with open(args.patch, encoding="utf-8") as f:
        cfg = find_gate(yaml.load(f, Loader=Loader))
    with open(args.tools, encoding="utf-8") as f:
        tools = json.load(f)

    profiles = cfg.get("profiles") or {}
    names = list(profiles) if args.all else args.profile
    if not names:
        sys.exit("用 --profile <名字> 或 --all")

    total = sum(tok(t) for t in tools)
    print(f"工具目录：{len(tools)} 个 / ≈{total:,.0f} tok\n")

    for name in names:
        if name not in profiles:
            print(f"{name}: 配置里没有这个能力集（有：{', '.join(profiles)}）")
            continue
        specs = list(profiles[name]) + list(cfg.get("alwaysOn") or [])
        allow = [t for t in tools if any(matches(s, t["name"]) for s in specs)]
        t = sum(tok(x) for x in allow)
        print(f"{name}: {len(allow)} 个工具 ≈ {t:,.0f} tok（省 {total - t:,.0f}）")
        for x in sorted(allow, key=tok, reverse=True)[:15]:
            print(f"    {tok(x):8,.0f}  {x['name']}")
        print()


if __name__ == "__main__":
    main()
