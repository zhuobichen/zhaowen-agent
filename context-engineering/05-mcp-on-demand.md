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

`special` 里写的东西有两种形态，判定走同一个函数：

- **MCP server 名**（`pinky`）→ 匹配 `mcp__pinky__*`；
- **原生工具前缀**（`blender` / `team_task`）→ 匹配 `blender_*` / `team_task_*`；
- **精确工具名**（`subagent_fork`）→ 只匹配它自己。

| 谁 | 怎么放 | 要不要审批 |
|---|---|---|
| 规则 | 会话**标题**或**工作目录**命中 `config.rules` | 不要（规则是人写的，等于人预先审过映射） |
| 人 | `/gate mcp on <name>` | 不要（人就是审批者） |
| 模型 | `mcp_enable({server})` | 默认**不要**（自助）；`approval: true` 时才走 `ctx.approval.request` |

外加：`maxEnabled: 2`（单会话最多同时 2 个）、`mcp_disable` 收回、
`mcp-state.json` 记着每个会话放行了什么（**事后可审的台账**）。

```yaml
- id: plugin-gate
  config:
    special: [pinky, aram-mayhem, mathmodeling, blender, team_task, ig5, subagent_fork, weflow]
    rules:
      - { title: [手机管理, 设备管理], enable: [pinky] }
      - { title: [数学建模, 数模], enable: [mathmodeling] }
      - { title: [海斗, 大乱斗], enable: [aram-mayhem] }
      - { title: [建模, Blender], enable: [blender] }
      - { title: [weflow, 微信, 公众号], enable: [weflow] }
    approval: false
    maxEnabled: 2
```

### 规则也能按「工作目录」命中（2026-12-08 补）

一开始 `rules` 只认会话标题。真用起来发现有个坑：

> **「个人管理」是一个 workspace（`D:\总管`），不是会话标题。**
> 按 title 匹配永远命中不了——你没法为了让它命中而给每个会话改名。

所以 `rules` 现在两种都认，命中任一即可：

```yaml
rules:
  - cwd: ['D:\总管']              # 工作目录前缀，含子目录
    enable: [tencent-docs-doc]
```

匹配细节（都是踩过的）：

- **前缀命中**：`D:\总管` 命中自己以及 `D:\总管\子目录`，不会误吃 `D:\总管备份`；
- **大小写与斜杠不敏感**：`d:/总管` 等价；
- **尾部反斜杠会被削掉**，不用纠结写不写；
- **路径片段兜底**：写 `\总管` 这种片段也能命中（路径形式不统一时用）；
- **没有 cwd 的会话不误放行**（子代理、旧的 fork 可能没有这个字段）。

配套：`mcp_list` 现在同时报 `auto_by_title` 和 `auto_by_cwd`。
不报后者的话，看到「没配标题却注入了」会怀疑有 bug。

### 一个附带用法：把大 MCP 按模块拆成小 MCP

同一套机制还能解决「一个 server 里 251 个工具，我只要其中一个模块」：

- 上游清单改不了（托管服务），但**你能在本地再包一层**，只放行你关心的前缀；
- 例：腾讯文档 251 个工具里，`doc` 只占 47 个（59,199 字符 ≈ 21k token），
  单独包成一个 server，再用 `special` + `cwd` 规则只让它在你真正写文档的工作区出现。

结果是「默认 0 token，进那个工作区才 21k」，而不是「每个会话无条件 114k」。

### 「不注入」必须配一条找回路径

只把工具从目录里拿掉，模型就真的看不见它了——所以门禁同时常驻三个元工具（约 300 token）：

```
mcp_list    → 列出所有按需能力：工具数 / 估算 token / 本会话是否已注入
mcp_enable  → 注入到本会话（下一轮生效）
mcp_disable → 收回
```

再加一段常驻提示（约 60 token，`hint: true` 可关）：

> 有些能力是「按需注入」的：它们默认不在工具目录里，但**不代表不存在**。需要时先调 `mcp_list` ……
> 看到 `unknown tool` 时，先 `mcp_list` 确认它是不是某个按需能力里的工具，而不是换一个近似的工具硬做。

**为什么只能靠提示**：模型调一个不存在的工具时，DSH 核心在 `createExecution()` 里就抛
`ToolNotFoundError`，`tools/pre-execute` 在那之后才跑——插件拦不到那个点，没法把
`unknown tool` 改写成「它存在，用 mcp_enable」。所以「缺工具就自动提示」在插件层做不到，
只能靠常驻提示 + 一个永远可见的索引工具把找回率提上去。

## 实测

| | 改前 | 第一版 | 现在 |
|---|---:|---:|---:|
| 本会话工具数 | 248 | 167 | **103** |
| 工具 JSON 字符 | 214,413 | 147,949 | **~90,000** |

分步减的：腾讯文档 251 个工具先撤（−251）、MCP 三个 server 按需（−84）、
blender/team_task（−19）、ig5/subagent_fork（−9）、weflow（−36）。

往返也验证过多次：`mcp_enable` → 下一轮目录里真的多出对应工具 → `mcp_disable` → 回到基线，台账清空。

## 怎么挑「哪些该按需」

不是拍脑袋，是数出来的：把当前目录和近 N 天 `tool/call` 交叉，分三档。
脚本在 [`tools/tool_usage.py`](tools/tool_usage.py)（2026-12-08 补上——之前这篇引用了它，
但仓库里其实没有，等于方法不可复现）：

```bash
python tools/ctx_audit.py <某个会话> --dump-tools tools.json   # 先拿到当前目录
python tools/tool_usage.py tools.json --days 30                 # 再数调用
```

历史某次的结果（目录 248 个）：

| 档 | 工具数 | 每轮 token |
|---|---:|---:|
| 0 次调用 | 52 | 12,706 |
| 1–50 次 | 71 | 18,007 |
| >50 次 | 25 | 8,450 |

一个反直觉的结论：**0 次的那 52 个不是都该删**——`tdocs_schema`/`tdocs_call` 是两步调用的第二步，
`qqmail_get_message` 是另一个会话在读邮件、`list_mcp_resources` 是结构件。所以「圈掉」之前要按用途过一遍，
不能只看计数。

### 反过来也要当心：低调用量 ≠ 该按需

`tool_usage.py` 数的是**窗口内的调用次数**，而窗口里某些服务可能正好是坏的：

- `weflow` 在 30 个会话里只有 **1 次**调用——因为它那 30 个会话里大部分时间
  `command` 路径是错的、压根没连上（见 [09](09-local-desktop-mcp-reconnect.md)）；
- 同理，今天刚挂上的 `tencent-docs-doc` 在这个窗口里是 **0 次**，纯属「还没被用」。

**拿一个刚修好或刚上线的服务的历史低调用量当「该按需」的证据，是错的。**
数调用之前先确认它在这段窗口里是**可用的**。

## 四个坑（都是实测踩出来的）

1. **`restrict({allow})` 不能拿来做「只去掉几个」**。`allow` 是白名单，一旦用
   `schemas()` 全量枚举，preset 那层挂的 `pwsh / read / write / plugin_manager` 不在
   `schemas()` 里，会被一起裁掉——实测**误伤 35 个工具**。正确做法是 `restrict({ deny })`，
   只 deny 该 deny 的。
2. **`defineTool` 必须有 `output.schema` + `output.render`**。少一个，fiber 直接 `failed`，
   而失败发生在 apply 阶段时会把整棵 include 树带崩（技能目录清空、`plugin_manager` 消失）。
   所以这类插件要**按 bundle 冷启动加载**，不要热插 profile patch。
3. **改完先跑冒烟测试**：`node test/mcp-gate.test.mjs`（44 项，假 ctx，含
   「off 模式不发 allow」「原生前缀/精确名都能独立注入」「提示已注册」「晚注册工具补算」
   「cwd 规则」「中文 token 估算」这些回归断言）+ 原有 `node test/gate.test.mjs`（真 cordis 的端到端）。
4. **「工具晚注册」会让整套门禁静默失效**（2026-12-07 补）。这是最难发现的一个：
   `tools/change` 的补算如果只遍历「已经带上限制的 agent」，就会漏掉一类 agent——
   MCP client 是**异步**注册工具的，往往晚于 `agent/created`。那一刻目录里还没有
   这些工具，`sync()` 判 `blocked.size === 0` 直接 `release`，agent 就不在
   `applied` 里了；等 251 个工具真注册上来时，没人重算，**整批漏进目录**。
   实测：配好 `special: [tencent-docs]` 之后，会话工具数 **162 → 413**，一个没拦住。
   修法：补算时取「agents 服务全量」与「applied」的并集（`sync` 有签名判等，幂等）。
   回归用例要专门模拟「先 agent/created、后注册工具」，并且**做变异验证**
   （退回旧实现时它有 3 条断言失败，说明测的是真东西）。

## 和「预设」「索引」的分工

- **预设**（composition 层）：整套能力只在某个场景要 → 挂进预设，不选就是 0；
- **门闸**（本篇）：能力常驻注册，但**默认不进目录**，按会话/规则/自助放行；
- **索引 + 分派器**（[02 篇](02-case-tencent-docs.md) 那个腾讯文档案例）：远端工具爆炸且改不了，
  用 3 个入口工具替掉 251 个。

三者不冲突：常驻用门闸、成块的场景用预设、改不了的服务端用索引。
