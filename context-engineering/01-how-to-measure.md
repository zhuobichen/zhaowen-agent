# 01 · 怎么量到 token 级

## 有没有现成工具

有半个：`dsh_capability_audit` 会给每个 skill 一个 `contextCost`
（`charsPerTurn` / `tokensPerTurn` / `cumulativeEstTokens`），口径是「清单行的字符数 ÷ 2.5」。
它回答「哪个 skill 清单贵」，但**不回答工具 schema 的占量**，也没有整段 prompt 的账。

所以完整拆解只能从**会话日志**里取。下面这套是精确的：工具 JSON 是原文，token 是上游返回的真实值。

## 日志在哪

```
$DSH_HOME/sessions/<cwd 的 slug>/session-<id>/session.v4.jsonl.zstd
```

- `<cwd 的 slug>`：工作目录路径，非 ASCII 字符会被转成 `~XXXX~` 这种形式，`C:\` → `--C-`。
- 文件是 **zstd 流**，且帧头里没有 content size —— `zstd.decompress()` 会直接报错，
  必须用 `stream_reader`（Python 的 `zstandard` 库）。

## 两个关键事件

一行一个 JSON，`type` 字段区分。要的是这两个：

| 事件 | 里面有什么 |
|---|---|
| `request/header` | `data.header.tools` —— **当次请求完整的工具定义数组**（name / description / parameters），`data.reason` 是 `initial` 或 `change` |
| `assistant/message` | `data.usage` —— `inputTokens` / `cacheReadTokens` / `outputTokens` / `totalTokens` |

还有 `request/context`（`model`、`contextWindow`）、`system/message`（系统提示正文）、
`user/message`（用户消息 **以及** 注入的 `<system-reminder>` 块 —— skill 清单就是从这里进来的）。

## 公式

```
当次 prompt tokens = inputTokens + cacheReadTokens
```

`totalTokens` 还包含输出，别拿它当 prompt。缓存只是计费便宜，**窗口占用一点没少**：
185,541 里有 182,016 是 cacheRead，照样占 17.7% 的窗口。

同一个会话里 `request/header` 可能有多条（`reason=change`），每次工具目录变了就新长一代前缀。
量「现在有多大」看最后一条，量「基线有多大」看 `reason=initial` 那条。

## 字符 → token 的换算

工具 JSON 是英文字段为主 + 中文描述，直接按 4 字符/token 会低估。用一个双参数模型再归一：

```python
tokens ≈ (ascii_chars / 3.6 + cjk_chars / 1.45) * scale
scale = 实测 prompt tokens / Σ 上式
```

实测里 `scale` 落在 1.05 附近（说明模型形状对）。归一之后各分项的占比是可信的，
绝对值的误差在几个百分点。要更准就得有对应的 tokenizer，一般不值得。

### 同一个坑在插件里又踩了一次（2026-12-08）

`plugin-gate` 的 `mcp_list` 原来用 `JSON.stringify(tools).length / 3.3` 估 token。
看着合理，其实错得很隐蔽：**JS 的 `JSON.stringify` 不转义非 ASCII**，一个汉字只算
1 字符；而它在 tokenizer 里约 1.45 token，英文才约 0.28。除以 3.3 等于把汉字
按 0.3 token 计价，中文越多的 schema 低估得越狠：

| 工具集 | 实测 | 旧估算 | 误差 |
|---|---:|---:|---:|
| 腾讯文档 251 个 | 114,262 | 91,529 | **-19.9%** |
| 其中 doc 模块 47 个 | 21,443 | 17,472 | **-18.5%** |

改成上面同一个双参数模型、`scale` 定在 1.08 之后：

| 工具集 | 实测 | 新估算 | 误差 |
|---|---:|---:|---:|
| 腾讯文档 251 个 | 114,262 | 113,965 | **-0.3%** |
| doc 模块 47 个 | 21,443 | 21,263 | **-0.8%** |

**教训**：`字符数 / 常数` 这种估法，只要文本里混了 CJK 就会系统性偏低，
而且偏低的方向还「看起来合理」（9 万 vs 11 万，不容易发现）。要么分语种计价，
要么至少拿两个已知点验证一下。

**不要**拿不同会话横向比工具成本：首条用户消息长度差异比工具差异还大，会得出「工具几乎不花 token」的假结论
（我第一版就踩了这个坑：斜率算出来 10.9 字符/token）。要跨会话比，只能用同一会话的前后两代 header。

## 用脚本

```bash
# 1) 找最新的会话
ls -t "$DSH_HOME/sessions"/*/session-*/session.v4.jsonl.zstd | head -1

# 2) 算占比（顺便把工具 JSON 落盘，给 gate_sim 用）
python tools/ctx_audit.py <session.v4.jsonl.zstd> --dump-tools tools.json

# 3) 现在的工具目录里，某个能力集放行多少工具、多少 token
python tools/gate_sim.py <cordis.patch.yml> tools.json --profile docs-read
```

输出形如：

```
=== 工具侧 按来源 ===
  114,804 tok  251 tools  317,352 chars  mcp:tencent-docs
   12,142 tok   19 tools   41,790 chars  mcp:pinky
    6,552 tok   44 tools   16,027 chars  mcp:aram-mayhem
```

## 脚本自身的两个坑（2026-12-07 实测，已修）

`ctx_audit.py` 原来会在两种正常会话上直接崩，报错都指向 `usage`：

1. **`usage` 全 0 的占位消息**。DSH 会先发一条 `assistant/message`，其 `usage` 是
   `{inputTokens: 0, outputTokens: 0, totalTokens: 0}`，真正的首个请求在**第二**条。
   原代码见 `usage is None` 就收，于是 `prompt = 0`，接着
   `TypeError: unsupported format string passed to NoneType.__format__`。
   修法：只收 `inputTokens` 或 `cacheReadTokens` > 0 的那条。
2. **`cacheReadTokens` 字段缺失**。首请求（没有缓存命中时）这个键**根本不存在**，
   不是 0。`usage.get('cacheReadTokens')` 返回 `None`，`:,.0f` 格式化照样崩。
   修法：`(usage.get('cacheReadTokens') or 0)`。

顺带一条读法：脚本报的「实测首个 prompt」是**初始**那一代 header 的量。
改了工具目录之后，会话里会多出一条 `reason=change` 的 header——想量「现在多大」，
要按最后一条 header 重算，别拿脚本的首行当现状。

## 只想看「工具目录从多大变成多大」

`ctx_audit.py` 只打首尾两代，且首行永远是初始值。要看逐代的变迁，单独数 header：

```python
import json, zstandard
d = zstandard.ZstdDecompressor()
with open(p, 'rb') as f, d.stream_reader(f) as r:
    evs = [json.loads(l) for l in r.read().decode('utf-8', 'replace').splitlines() if l.strip()]

for e in (x for x in evs if x.get('type') == 'request/header'):
    tools = e['data']['header'].get('tools') or []
    raw = json.dumps(tools, ensure_ascii=False)
    print(e['data'].get('reason'), len(tools), 'tools', len(raw), 'chars')
```

实测输出（本次改动前后，同一个会话）：

```
initial  346 tools  392,812 chars
change   346 tools  392,812 chars   ← 只是换了模型，目录没动
change    98 tools   76,226 chars   ← patch 热生效，原 251 个工具已撤
```

**同一条会话里 `initial` 和后来某条 `change` 的字符数完全一样，说明那次改动没生效**——
这比「看工具名对不对」快得多，适合改完立刻确认。

