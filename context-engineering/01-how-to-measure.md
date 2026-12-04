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
