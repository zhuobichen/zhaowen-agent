# 03 · 三条杠杆：预设 / 门闸 / 索引

同一个问题（「不要让每个会话都背 11.5 万 token」）有三种解法，粒度、生效方式、代价都不同。
三条可以叠着用。

## A. agent 预设（composition 层）

**做法**：把 MCP 的 entry 从宿主 bundle 撤下，写进某个预设的 `agent.cordis.yml`。
只有「建会话时选了这个预设」的会话才会挂它。

```yaml
# ~/.agent-presets/docs/agent.cordis.yml（= standard 的拷贝 + 一行）
- id: tencent-docs-mcp
  name: '@deepseek-ai/dsh-mcp-client'
  config:
    serverName: tencent-docs
    transport: streamable-http
    url: https://docs.qq.com/openapi/mcp
    headers: { Authorization: !!js process.env.TENCENT_DOCS_TOKEN }
```

- **优点**：最彻底。不选它的会话是 **0**，连工具名都看不见。
- **缺点**：预设是 standard 的**快照**，上游升级不会自动同步；要靠人记得选；
  预设只能在会话创建时 mount（`recompose` 只对「还没产出过内容」的空会话有效）。
- **什么时候用**：一整套能力只在特定场景要（Blender、手机、海斗、微信这种）。

## B. 会话门闸（plugin-gate，工具注册表层）

**做法**：`tools.restrict({allow})`，按会话把工具目录裁到一个子集。
配置在 `profiles/<p>/cordis.patch.yml` 的 `plugin-gate.profiles` 里，会话内 `/gate on <名字>`。

匹配串两种写法都认：

```yaml
profiles:
  docs-read:
    - 'mcp__tencent-docs__doc_get_*'      # 工具名前缀通配（推荐，哈希后缀变了也不失配）
    - '@deepseek-ai/dsh-mcp-client'       # 或者插件包名：放行它注册的全部工具
```

- **优点**：不动插件树，纯运行时；可以是任意子集；改动是热的。
- **缺点**：它是 **allow 白名单**——默认 `off` 时谁都全量，要「默认就窄」得反过来
  `defaultMode: allow` + 把所有其他插件列进 profile，那会变成一长串容易漏的清单
  （新装插件默认不可见）。所以它适合「临时收紧」，不适合「默认收紧」。
- 细节：`unattributed: hide` 时归属认不出的工具会被裁掉；preset 自己挂的 `pwsh/fs/skill`
  那一层裁不到。

## C. 索引 + 分派器（MCP 层，远端不可改时的正解）

**做法**：写一个本地 stdio MCP，连远端、缓存完整工具目录，对外只暴露 3 个工具：

| 工具 | 作用 | 什么时候付 token |
|---|---|---|
| `tdocs_search` | 按关键词/模块检索，只回「名字 + 一行说明」 | 每次几行 |
| `tdocs_schema` | 取某个工具的完整 `inputSchema` | 只在真要调这个工具时 |
| `tdocs_call` | 原样转发给远端 `tools/call` | 调用本身 |

- **优点**：常驻成本从 11.5 万降到 ~300 token，**能力不减**（251 个工具全部经 `tdocs_call` 可达）；
  这就是「渐进式披露」在客户端补出来的那一层。
- **缺点**：三步走（搜 → 取 schema → 调），比直连多一到两次往返；
  通用 `arguments` 是 `object`，模型必须自觉先取 schema，否则容易传错。
- **什么时候用**：远端 MCP 工具爆炸且改不了（托管服务基本都是），或者你想让「索引」常驻、
  「原工具」按需。

## 组合：我最终用的（2026-12-07 已落地）

```
常驻（所有会话）  C：3 个工具的索引                        ≈ 460 token
按需（会话内自助） B：special + mcp_enable({server})      251 个工具 ≈ 114k token
```

实测闭环（同一个会话，看相邻两代 request/header）：

```
162 tools  ← 默认：251 个被 plugin-gate deny，只剩索引的 3 个
413 tools  ← mcp_enable({server:"tencent-docs"}) 之后
162 tools  ← mcp_disable，mcp-state.json 同时清空
```

理由：C 覆盖 80% 的日常（查文件、读正文、插一段、导出一份），
B 留给「密集连续调 slide/smartsheet 细节」——那种时候每次多一步取 schema 反而更慢，
直接开原工具更顺。**比原来的 A（预设）更好用**：不用建会话时选预设，
会话中途也能开合，且不占预设槽。

> ⚠ 这条路能成立的前提是门禁真的扣得掉工具。第一版没扣掉（162 → 413 直接漏），
> 根因是「工具晚于 agent/created 注册」时补算范围不对，见 [05 篇第 4 个坑](05-mcp-on-demand.md)。

## 选型一句话

| 你的诉求 | 用哪个 |
|---|---|
| 这套能力只在某个场景要，且可以「建会话时决定」 | A 预设 |
| 能力要常驻可调，但**默认不想付它的 token** | B 门闸（`special` + `defaultMode: off`） |
| 远端工具太多、又改不了，但要保留全部能力且不想开合 | C 索引 + 分派器 |
| 想「新会话默认就窄」 | **B**（2026-12-07 更正：`special` 让 B 可以默认窄，不必换预设） |

> 更正说明：早先这里写「想默认就窄，不要指望 B」——那是当时的 B 只有 `allow` 白名单模式，
> 想默认窄就得把其他插件一条条列进 profile，容易漏。加了 `special` 之后，
> B 变成「只点名要扣的」，默认窄是天然行为，不需要枚举。
