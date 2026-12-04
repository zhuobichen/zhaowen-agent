# 02 · 案例：一个 MCP 吃掉 62% 的上下文

## 事实

腾讯文档的远端 MCP（`https://docs.qq.com/openapi/mcp`，托管 HTTP，本地只是 `dsh-mcp-client` 转接）
一次 `tools/list` 下发：

- **251 个工具**
- 工具 JSON **317,352 字符**
- 折算 **114,804 token**
- 占全量工具目录（473 个 / 514,494 字符 / 179,494 token）的 **64%**，占总 prompt 的 **62%**

按模块拆：

| 模块 | 工具数 | | 模块 | 工具数 |
|---|---:|---|---|---:|
| slide | 76 | | create | 6 |
| doc | 47 | | flowchart | 5 |
| smartsheet | 41 | | aicanvas | 3 |
| sheet | 25 | | ocr | 3 |
| manage | 18 | | query / get / scrape | 2 + 2 + 2 |
| smartcanvas | 17 | | upload / delete / check / report | 各 1 |

## 为什么会长成这样

1. **清单不在本地**。它是托管的，工具名、数量、schema 全由服务端决定；本地那一侧只有
   `serverName / transport / url / headers`，没有 `includeTools` / `excludeTools` 这类过滤开关
   （翻过 `dsh-mcp-client` 的实现，确认没有）。
2. **把平台摊平成一张表**。一个原子动作一个 tool，不合并：插文本 / 插段落 / 插表格 / 插图
   各算一个，`slide.*` 就有 76 个。
3. **schema 自动展开、没抽公共定义**。`formatter` / `lookup` / `property_*` 那棵嵌套对象
   在多个工具里各内联一份。

第 3 条是最贵的：

| 工具 | 字符 | ≈token |
|---|---:|---:|
| `smartsheet.add_fields` | 25,036 | 9,528 |
| `smartsheet.update_fields` | 24,890 | 9,456 |
| `smartsheet.update_field_type` | 19,165 | 7,317 |
| 合计 | 69,091 | **26,301** |

**三个几乎同构的工具 = 全 prompt 的 14%**，比 29 个 skill 清单（2,950）贵 9 倍。

## 一个坑：名字会被改写

远端用点号命名（`doc.insert_table`、`smartsheet.add_records`）。DSH 侧会把它变成
合法的工具名：点 → 下划线，再补 12 位短哈希，即 `mcp__tencent-docs__doc_insert_table_<hash>`。
251 个里 159 个带这种后缀。

后果：**白名单不能写死名字**，只能用前缀通配（`mcp__tencent-docs__doc_get_*`），
否则服务端换个版本就对不上。写索引/代理时也一样，要能把哈希剥回去。

## 账

| | 改前 | 撤下原工具 | 换成索引 |
|---|---:|---:|---:|
| 工具数 | 473 | 222 | 225 |
| 工具 JSON | 515,440 字符 | 197,586 | 198,854 |
| 工具目录 token | ~179,500 | ~64,700 | ~65,000 |
| 新会话整段 prompt | 185,541（17.7%） | ~70k（6.7%） | ~70k（6.7%） |

索引本身只占 1,139 字节（≈300 token），且 251 个远端工具一个不少、全部可调。
做法见 [03-three-levers.md](03-three-levers.md) 的「索引 + 分派器」，
实现在 [`../mcp-index/tencent-docs-index/`](../mcp-index/tencent-docs-index/)。
