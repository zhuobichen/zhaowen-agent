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

2026-12-08 把 251 个工具的完整 schema 落盘做了量化，结论比凭印象更具体。

### 数量多 ≠ 没合并

先证伪一个直觉：**「一个原子动作一个 tool、不合并」不是数量大的主因**。
把工具名按「模块 + 对象」归并（先剥模块前缀、再剥动词），只从 251 压到 **187 组**，省 64 个。
而这 187 组里有 **151 组只对应一个工具**——`slide.get_master_info`、
`slide.list_builtin_themes`、`scrape_progress` 这类细粒度能力，本来就没有第二个动作可合。

真正的原因是**面宽**：一个 endpoint 后面是 6 个产品。

| 模块 | 工具数 | 模块 | 工具数 |
|---|---:|---|---:|
| slide | 76 | smartcanvas | 17 |
| doc | 47 | create / flowchart | 6 / 5 |
| smartsheet | 41 | aicanvas / ocr | 3 / 3 |
| sheet | 25 | 零散（query / get / scrape / upload…） | 9 |
| manage | 18 | | |

`slide` 一个模块就占 30%。**不用幻灯片的人，76 个工具全是净浪费。**

### 命名不统一：它是多批拼出来的

251 个里 **159 个用点号**（`doc.insert_table`），**92 个用下划线**（`slide_add_slide`）。
同一个 server 两种命名风格，说明这些工具是不同团队/不同时期各自加的，没有一次统一设计。

另有 **6 组单复数并存**——这些才是真该合的：

```
add_slide      / add_slides          add_shape     / add_shapes
add_text       / add_texts           add_line_shape/ add_line_shapes
delete_table   / delete_tables       delete_dashboard_component(s)
```

### 体积大是另一个问题：三个巨型 schema + 不抽公共定义

字符数分布极不均匀，中位数只有 809 字符，但：

| 分位 | 占总额 |
|---|---:|
| 前 1 个工具 | 8.0% |
| 前 3 个 | **22.2%** |
| 前 10 个 | 30.9% |
| 前 50 个 | 53.2% |

前三名全是 smartsheet，而体积几乎全部来自**一个参数**：

| 工具 | 总字符 | 罪魁参数 | 该参数字符 | 节点数 | 嵌套深度 |
|---|---:|---|---:|---:|---:|
| `smartsheet.add_fields` | 25,005 | `fields` | 24,392 | **776** | **16** |
| `smartsheet.update_fields` | 24,859 | `fields` | 24,386 | **776** | **16** |
| `smartsheet.update_field_type` | 19,134 | `lookup` + `formula` | 9,083 + 7,039 | 284 / 223 | 13 / 10 |

两个 `fields` 参数是 **24,392 vs 24,386 字符——只差 6 个字符，等于完全重复内联了一遍**。
它是一棵 776 节点、**深 16 层**的字段类型联合（文本/数字/日期/选项/查找/公式/自动编号/引用…），
每种字段类型都把整棵子结构展开一次。

对照 `doc.insert_table`：**921 字符**。同一个 server 里差 27 倍。

> 深度 16 不只是 token 问题：函数调用时模型要在这么深的树里选对字段，准确率会被拖累。

第三个原因：**公共定义完全没抽**。`file_id` 出现在 **217/251** 个工具里，`file_url` 119 个，
`version_info` 48 个。完全相同的参数片段被重复内联，累计冗余 **41,241 字符（13.3%）**：

```
{"description":"文档ID，与 file_url 二选一", ...}        73 字符 × 70 次
{"description":"在线幻灯片URL，与 file_id 二选一", ...}   77 字符 × 62 次
{"description":"版本参数", ...}                        200 字符 × 44 次
```

### 所以

- **本地改不了**：清单由服务端决定，`dsh-mcp-client` 没有 `includeTools` / `excludeTools`
  （翻过实现，确认没有）。
- **要砍只能三选一**：不装 / 索引+分派器 / 按需门闸。取舍见 [03 篇](03-three-levers.md)。

## 一个坑：名字会被改写

远端用点号命名（`doc.insert_table`、`smartsheet.add_records`）。DSH 侧会把它变成
合法的工具名：点 → 下划线，再补 12 位短哈希，即 `mcp__tencent-docs__doc_insert_table_<hash>`。
251 个里 159 个带这种后缀。

后果：**白名单不能写死名字**，只能用前缀通配（`mcp__tencent-docs__doc_get_*`），
否则服务端换个版本就对不上。写索引/代理时也一样，要能把哈希剥回去。

## 账（2026-12-08 更新）

| | 原始 | 现在（默认） | 现在（会话内 mcp_enable） |
|---|---:|---:|---:|
| 工具数 | 346 | **162** | 413 |
| 工具 JSON | 392,812 字符 | **122,605** | 440,459 |
| 工具目录 token | 137,999 | **39,090** | ~140k |
| 整段 prompt | 146,236（14.6%） | **47,327（4.7%）** | ~151k（15%） |

拆开看：

| 组成 | 工具数 | 字符 | ≈token |
|---|---:|---:|---:|
| tencent-docs-index（索引常驻） | 3 | 1,268 | 461 |
| tencent-docs（按需，默认被扣） | 251 | 317,352 | 114,262 |
| zotero | 29 | 32,119 | 9,288 |
| weflow | 35 | 14,260 | 5,564 |
| tencent-qqmail | 3 | 1,809 | 523 |
| 原生工具 | 95 | ~75,000 | ~24,000 |

索引本身只占 **1,268 字符（≈461 token）**，且 251 个远端工具一个不少、全部可调。
三层怎么配合见 [03-three-levers.md](03-three-levers.md)「索引 + 分派器」与
[05-mcp-on-demand.md](05-mcp-on-demand.md)；
实现在 [zhaowen-dsh/packages/dsh-tencent-docs-index](https://github.com/zhuobichen/zhaowen-dsh/tree/main/packages/dsh-tencent-docs-index)。

> 回头看第一版那个「185,541 token / 473 个工具」的记录仍然成立，只是当时的原生工具
> 是 222 个。现在原生缩到 95 个，**如果还挂着 251 个远程工具，占比会升到 78%**——
> 分母变小，问题反而更尖锐。
