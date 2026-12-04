# tencent-docs-index

练习产品 / 也可直接当工具用：把腾讯文档远端 MCP 的 **251 个工具**收成 **3 个工具**。

背景数据见 [`../../context-engineering/02-case-tencent-docs.md`](../../context-engineering/02-case-tencent-docs.md)：
远端 `https://docs.qq.com/openapi/mcp` 一次 `tools/list` 下发 251 个工具、
约 48 万字符 schema（≈11.5 万 token）。任何会话只要挂了这台 server，就无条件付这笔钱。
而它本地的配置里**没有** `includeTools` / `excludeTools` 这类开关，改不了清单。

## 思路

保留全部能力，只把「披露」拆成三步：

| 工具 | 作用 | 成本 |
|---|---|---|
| `tdocs_search` | 按关键词或模块检索远端 251 个工具，只回「名字 + 一行说明」 | 每次几行 |
| `tdocs_schema` | 取某个工具的完整 `inputSchema` | 只在真要调它时付（有的 2.5 万字符） |
| `tdocs_call` | 把 `name` + `arguments` 原样转发给远端 `tools/call` | 调用本身 |

3 个工具合计约 **1.1 KB / ≈300 token**，从 11.5 万降到 300，能力一个不少。

## 名字的坑

远端用点号命名（`doc.insert_table`），DSH 侧会改成 `doc_insert_table_<12位哈希>`。
所以 `tdocs_schema` / `tdocs_call` 会剥掉哈希、点与下划线互认，两种写法都收。

## 跑起来

```bash
npm install          # 只有 @modelcontextprotocol/sdk
export TENCENT_DOCS_TOKEN=...   # 远端 Authorization 头
node index.mjs       # stdio MCP
```

挂进 DSH 的 profile patch（`cordis.patch.yml`，热生效的一层）：

```yaml
- insert:
    - id: tencent-docs-index-mcp
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: tencent-docs-index
        transport: stdio
        command: 'node'
        args: ['<绝对路径>/index.mjs']
        env:
          TENCENT_DOCS_TOKEN: !!js process.env.TENCENT_DOCS_TOKEN
          TDOCS_INDEX_CACHE: '<绝对路径>/.cache/tools.json'
          TDOCS_INDEX_TTL_MS: '21600000'
        failOnStartupError: false
```

| 环境变量 | 说明 |
|---|---|
| `TENCENT_DOCS_TOKEN` | 必填，远端 `Authorization` 头 |
| `TDOCS_INDEX_CACHE` | 工具目录缓存文件；默认不落盘 |
| `TDOCS_INDEX_TTL_MS` | 缓存有效期，默认 6 小时 |
| `TDOCS_ENDPOINT` | 覆盖远端地址（调试用） |

## 实测

```
tdocs_search {}                    → slide(76) doc(47) smartsheet(41) sheet(25) …
tdocs_search {"query":"插入表格"}   → doc.insert_table — 在 Word 文档指定位置插入表格…
tdocs_schema {"name":"doc.set_table_layout"} → 1,971 字符
tdocs_call {"name":"query_space_list"}       → 真实数据
tdocs_schema {"name":"doc.insert_tabel"}     → 相近的 8 个（错字也有救）
```

## 什么时候别用它

密集连续调 `slide.*` / `smartsheet.*` 的细节时，每次多一步取 schema 反而更慢。
那种场景把这台 server 原样挂进一个 agent 预设，只让那个会话付 11.5 万。
