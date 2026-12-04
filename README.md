# zhaowen-agent

智能体控制经验的笔记本 —— 不是成型产品，是我在真机上把 Agent 跑起来时踩出来的东西：
上下文怎么量、怎么砍，MCP 怎么按需挂，改了配置到底要不要重启，等等。
另有一些练习性质的小工具、小服务，随手做完就放这里。

## 目录

| 目录 | 是什么 |
|---|---|
| [`context-engineering/`](context-engineering/) | **上下文管理**：一个会话的 prompt 到底被谁吃掉、怎么量、三条可用的杠杆、热重载与冷重启的边界 |
| [`mcp-index/tencent-docs-index/`](mcp-index/tencent-docs-index/) | 练习产品：把「251 个工具 / 11.5 万 token」的远端 MCP 收成 3 个工具的索引 + 分派器 |

## 一句话结论（上下文那件事）

一个 DSH 会话的首个请求实测 **185,541 token**，其中：

- **工具 schema 96.7%**（473 个工具，514,494 字符）
- skill 清单 1.6%（29 条，6,831 字符）
- 系统提示 1.5%

所以——**要砍的是工具目录，不是 skill 描述**。一个腾讯文档 MCP 就占了总 prompt 的 62%。
把它的 251 个工具收起、改成 3 个工具的索引 + 分派器之后，新会话落到约 7 万 token（6.7% 窗口）。

细节与复现方法见 [`context-engineering/README.md`](context-engineering/README.md)。
