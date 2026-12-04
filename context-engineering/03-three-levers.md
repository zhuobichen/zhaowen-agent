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

## 组合：我最终用的

```
常驻（所有会话）  C：3 个工具的索引            ≈ 300 token
按需（建会话选）  A：预设里的原 251 个工具      11.5 万 token
临时再收紧        B：/gate on docs-read        39 个工具 ≈ 9.7k
```

理由：C 覆盖 80% 的日常（查文件、读正文、插一段、导出一份），
A 留给「密集连续调 slide/smartsheet 细节」的会话，B 用于在 A 里再压一层。

## 选型一句话

| 你的诉求 | 用哪个 |
|---|---|
| 这套能力只在某个场景要 | A 预设 |
| 已经有全量，只想这个会话别看见某些工具 | B 门闸 |
| 远端工具太多、又改不了，但要保留全部能力 | C 索引 + 分派器 |
| 想「新会话默认就窄」 | A（+ 把默认预设换掉），不要指望 B |
