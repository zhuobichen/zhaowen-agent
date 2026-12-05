# 05 · 按需 MCP：默认不进上下文，需要时才注进来

这是把「上下文成本」从**部署期**（改配置 + 重启）挪到**会话期**（谁需要谁有）的一次实操。
代码落在 `zhaowen-dsh/packages/dsh-plugin-gate`（复用已有的会话闸门，不新开包）。

## 问题：三个 MCP 吃掉 84 个工具、2 万 token/轮

`@deepseek-ai/dsh-mcp-client` 一启动就把 server 的全部工具注册成 `mcp__<server>__<tool>`，
之后**每个会话的每一次请求**都整份发给模型。

实测（354 个会话 / 60 天，只数 `tool/call`）：

| server | 工具 | token/轮 | 60 天里真被调用过的会话 |
|---|---:|---:|---:|
| pinky（手机） | 19 | 12,265 | 3 个（手机管理 117 次、设备管理 4+3 次） |
| aram-mayhem（海斗） | 44 | 4,612 | 2 个 |
| mathmodeling（数模） | 21 | 2,594 | 1 个（32 次） |

**354 个会话里只有 16 个真的用过它们**，其余 338 个每轮都在为这 ~21,000 token 付费。

> 统计教训：第一版按字符串数 `mcp__pinky__` 出现次数，得到「196 个会话用过」——那是
> `request/header` 里的工具定义，属于「被注入」的证据，不是「被调用」。要数 `type=tool/call`。

## 设计：默认 deny，三种放行方式

| 谁 | 怎么放 | 要不要审批 |
|---|---|---|
| 规则 | 会话标题命中 `config.rules` | 不要（规则是人写的，等于人预先审过映射） |
| 人 | `/gate mcp on <server>` | 不要（人就是审批者） |
| 模型 | `mcp_enable({server})` | 默认**不要**（自助）；`approval: true` 时才走 `ctx.approval.request` |

外加：`maxEnabled: 2`（单会话最多同时 2 个）、`mcp_disable` 收回、
`mcp-state.json` 记着每个会话放行了什么（**事后可审的台账**）。

```yaml
- id: plugin-gate
  config:
    special: [pinky, aram-mayhem, mathmodeling]
    rules:
      - { title: [手机管理, 设备管理], enable: [pinky] }
      - { title: [数学建模, 数模], enable: [mathmodeling] }
      - { title: [海斗, 大乱斗], enable: [aram-mayhem] }
    approval: false
    maxEnabled: 2
```

## 实测

| | 改前 | 改后 |
|---|---:|---:|
| 本会话工具数 | 248 | **167** |
| 工具 JSON | 214,413 字符 | **147,949 字符** |
| 三个特殊 server 的工具 | 19 / 44 / 21 | **0 / 0 / 0** |
| weflow（不纳入） | 36 | 36 |

每轮省 ≈66,464 字符 ≈ **2 万 token**。端到端也跑通了：
`mcp_enable mathmodeling` → 下一轮目录里真的多 21 个工具 → `mcp_disable` → 回到 167，台账清空。

## 三个坑（都是实测踩出来的）

1. **`restrict({allow})` 不能拿来做「只去掉几个」**。`allow` 是白名单，一旦用
   `schemas()` 全量枚举，preset 那层挂的 `pwsh / read / write / plugin_manager` 不在
   `schemas()` 里，会被一起裁掉——实测**误伤 35 个工具**。正确做法是 `restrict({ deny })`，
   只 deny 该 deny 的。
2. **`defineTool` 必须有 `output.schema` + `output.render`**。少一个，fiber 直接 `failed`，
   而失败发生在 apply 阶段时会把整棵 include 树带崩（技能目录清空、`plugin_manager` 消失）。
   所以这类插件要**按 bundle 冷启动加载**，不要热插 profile patch。
3. **改完先跑冒烟测试**：`node test/mcp-gate.test.mjs`（19 项，假 ctx，含
   「off 模式不发 allow」这条回归断言）+ 原有 `node test/gate.test.mjs`（真 cordis 的端到端）。

## 和「预设」「索引」的分工

- **预设**（composition 层）：整套能力只在某个场景要 → 挂进预设，不选就是 0；
- **门闸**（本篇）：能力常驻注册，但**默认不进目录**，按会话/规则/自助放行；
- **索引 + 分派器**（[02 篇](02-case-tencent-docs.md) 那个腾讯文档案例）：远端工具爆炸且改不了，
  用 3 个入口工具替掉 251 个。

三者不冲突：常驻用门闸、成块的场景用预设、改不了的服务端用索引。
