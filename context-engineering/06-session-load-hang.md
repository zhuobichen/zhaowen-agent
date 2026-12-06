# 打开会话卡死（载入历史…）· 真机调研与操作红线

> 2026-12-06 在一台 6 核 / 31GB 的 Windows 机器上实测。症状是「点进某个会话后一直显示『载入历史…』，
> 之后连其它会话也打不开，刷新页面无效，只有重启 DSH 才恢复」。
> 本文记录：卡死时到底发生了什么（有数据）、为什么最近才变严重、以及现在能怎么用。

## 一句话结论

**不是内存不够，是单线程被占满 + 客户端无限等待。**

- Node 跑 JS 只有一条主线程；GC 和同步解压/解析都在这条线程上。
- 冷打开一个大会话时，服务端要把整份日志读完、逐行 `JSON.parse`、再把投影从 seq 0 全量重放，
  **这些全部发生在"第一帧"发出之前**。期间主线程无暇处理任何请求（连 `GET /` 都会超时）。
- 客户端 `doOpen()` 在等第一帧时**没有超时**，而且只有「网关错误」才会落成 error 态；
  其它异常被直接 `throw` 出去，`openState` 永远停在 `loading` —— UI 就永远转圈。
- 打开的会话在这份实现里是**常驻内存**的，没有 `session/close` 之类接口（实测 404），
  所以开得越多越沉，重启是唯一释放手段。

## 卡死现场（采样记录，1 分钟一条）

一份进程从健康到卡死的完整曲线（pid 30456）：

```
19:11 rss= 670MB cpu= 39s list=0.35s live=3   ← 正常
19:12 rss=1112MB cpu= 50s list=0.36s live=3   ← +442MB（打开一个会话）
19:13 rss=2058MB cpu= 77s list=0.33s live=4   ← 再 +946MB（又打开一个）
19:14 rss=2651MB cpu= 92s list=0.33s live=4
19:15 rss=2163MB cpu= 97s list=0.32s live=4   ← GC 回收 488MB
19:16~19:30 rss≈2200-2460MB  list≈0.3s        ← 看起来还好，只是"重"
19:31 rss=2977MB cpu=210s list=超时 ❌         ← 危险点：一分钟烧 55 秒
19:33~19:39 rss≈3041MB cpu 每分钟 +60s  list 全部超时 ❌
19:40 重启（新 pid）
```

三个判读：

1. **点几个会话就是几百 MB～1GB 的分配**：19:12 +442MB、19:13 +946MB。
2. **卡住时 CPU 固定在"一分钟烧 60 秒"**，也就是**一整个核被吃满**，而内存停在 3.0GB 不动。
   这是典型的「主线程被持续占用」（GC 抖动或热循环），不是 OOM。
3. **`list` 从 0.3s 变超时的那一刻，就是全站不可用的那一刻**——因为它是走 HTTP 的一元接口，
   不经过流通道。它都超时，说明主线程真的没在干活了。

排除项：同一时间段的 stderr 几乎没有增长（19:16→19:26 只多了 110 字节），
所以**不是 MCP 反复崩溃导致的重试风暴**。

## 冷加载有多贵（实测）

用 `/api/session/page` 直接量（等价于服务端"读一页"的最小成本，还不含投影）：

| 会话大小 | 首次（冷） | 第二次（热） | 倍率 |
|---|---|---|---|
| 1 MB | 0.07s | 0.06s | 1.3× |
| 3 MB | 0.18s | 0.02s | 7.8× |
| 8 MB | 0.38s | 0.02s | 16× |
| 20 MB | 1.75s | 0.07s | 25× |
| 55 MB | 2.34s | 0.04s | 66× |
| 66 MB | 2.64s | 0.02s | **150×** |

界面的打开路径比这更贵：它还要 `projectionMode: 'all'`（全量投影）+ 绑定 Agent（promote）。
所以「点开一个 60MB 的会话」= 几百 MB 分配 + 秒级主线程占用。
连点几个，就叠加成上面那条曲线。

## 为什么"最近才有"

同一条机制一直都在，变的是**每次请求要背的东西**。从不同月份的会话里取最后一条 `request/header`：

| 会话日期 | 工具数 | header.tools |
|---|---|---|
| 10-18 | 76 | 86 KB |
| 10-19 | 63 | 76 KB |
| 10-23 | 68 | 78 KB |
| 12-03 | 129 | 140 KB |
| 12-06 | 168 | **176 KB** |

**工具从 63–76 涨到 168（2.3 倍），每次请求要记的 header 从 76KB 涨到 176KB。**
每一轮对话都往日志里写一份，于是：日志增长速度 ×2.3、冷加载分配 ×2.3、内存尖峰 ×2.3。
十月份那种"顺手点几下"的操作，现在正好越过阈值。

另外 DSH 本体在 **11-21 升级到 0.2.2-rc.5**（留有 `_backup-toolchain-20261120`），时间线也对得上。

## 日志里 25–85% 是「重复的工具定义」

`request/header` 事件的 `data.header.tools` 就是**整份工具目录**（实测 449 个工具 ≈ 627KB/条）。
它只是"这次请求发了什么"的留痕，不是对话内容。按事件类型拆一个 55MB 的会话：

| 事件类型 | 占比 |
|---|---|
| `request/header`（>7 天） | **63.8%** |
| `request/header`（近 7 天） | 22.3% |
| `assistant/message` | 6.5% |
| `tool/result` | 2.1% |

所以「删旧工具输出」收益很小（实测只有 7.8MB），**真正的大头是这个重复的 header**。

## 能做的四件事

### 1. 红线（最有效，零改动）

- `RSS > 2.2GB` 或 `/api/session/list` > 1 秒 → **重启**，别硬撑
- 大会话（>20MB）**一次只开一个**，等它完全显示再点下一个
- 别在重进程里连点几个大会话

### 2. 抬高 V8 堆上限（缓解，不是根治）

默认 V8 堆上限固定 4288MB（与机器内存无关）。用 8GB 的上限 + 更大的新生代：

```
--max-old-space-size=8192 --max-semi-space-size=64
```

本机做法：复制 `dsh.cmd` 成 `dsh-tuned.cmd`，只加这两个 flag，不动原启动器。
实测 `heap_size_limit` 从 4288MB → 8384MB。注意：机器空闲内存不足时不要抬太高，
GC 期间触发换页会比现在更惨。

### 3. 瘦身会话日志（已实现，可回滚）

**只能改内容，不能删事件**：DSH 读取器要求 `event.seq` 稠密，删一条就是
`seq gap in committed region` → 整个会话判损坏。

正确做法：把旧 `request/header` 里的 `tools` 键**删掉**（不是置空数组——校验器明确拒绝
`tools: []`，报 "must omit empty tools"），事件条数 / seq / time / 正文全部保持原样。

**一个必须避开的坑**：`developer/message` 带 `tool-addition` 时会用 `data.headerSeq`
引用某条 header，校验器要求那条 header 里能**找到恰好一个同名工具且定义完整**
（`description` 是字符串、`parameters` 是对象）。所以：

> **被 `headerSeq` 引用的 request/header 一律不能动。**
> 第一次没做这个判断，直接把 tools 删了，会话立刻变成
> `stored session is corrupt: developer/message tool-addition "xxx" must name exactly one tool in headerSeq ...`

本机实测（7 天前、未被引用的 header）缩了多少：

| 会话 | 前 | 后 | 省 |
|---|---|---|---|
| weflow_主linux | 76.2 MB | 46.5 MB | 39% |
| weflow | 66.8 MB | 34.5 MB | 48% |
| 插件管理 | 55.6 MB | 16.6 MB | 70% |
| qq助手 | 41.1 MB | 18.5 MB | 55% |
| 安卓开发 | 27.7 MB | 13.8 MB | 50% |

三道验收关（缺一不可）：

1. 字节级对比：事件数一致、**非 request/header 事件逐字节相同**、seq 稠密
2. 用 DSH **自己**的校验器跑一遍：`@deepseek-ai/dsh-session` 的 `validateSessionEventData`
3. 让正在跑的 DSH 真读一次（RPC `session/page` 返回 ok）

坑：重压后可能比原文件**更大**（原文件帧更碎、或用了长程匹配）。必须加兜底：
**压不小就不覆盖**。本机 `weflow_2` / `weflow独立审核` 就是这样被跳过的。

### 4. 减工具（同时省 token、日志、内存）

168 个工具里真正每天用的不到 30 个。工具目录同时决定三件事：

- 每轮 prompt 的 token（工具 schema，之前实测占首请求 96.7%）
- 每轮写进日志的 header 大小（176KB/次）
- 冷加载时要分配的内存

这三件事是同一件事。**砍工具是唯一同时改善三者的动作。**

> **落地后回看（2026-12-06 晚）**：按需门禁上线当天，工具数 168 → **107**，
> 每条 header 从 176KB 降到 **~103KB**（−41%）。按上面那张冷加载表，日志增长速度、
> 冷加载分配、内存尖峰都同比例下降——但**这只削峰，不解决根因**（全量物化 + 主线程阻塞仍在）。

## 社区已有的同题讨论（不是孤例）

- [deepseek-harness#1550](https://github.com/deepseek-ai/deepseek-harness/discussions/1550)：
  冷加载大会话会全量物化、阻塞主线程、让整个 Web 服务不可用（维护者已确认）
- [deepseek-harness#4416](https://github.com/deepseek-ai/deepseek-harness/discussions/4416)：
  根因清单——`maxMessages` 只限返回不限读取、投影每次从 seq 0 全放、冷缓存只有 5 个槽、
  损坏会话无负缓存
- 社区还整理了「载入历史」四条根因与补丁集（含 `waitForSocket` 无超时兜底、
  `hasIntrinsicConstructor` 在 Gecko/WebKit 恒假等），以及会话裁剪类工具

## 最终定案（2026-12-06 22:46）

后面的调查抓到了 CPU profile，结论是：**主线程被一个「事件自激循环」占满**，
不是 GC、不是内存、也不是会话太大。

```
tools/change → sync() → release()/restrict() → 同步 emit tools/change → sync() → …
```

每轮都会全量枚举工具 schema 并做一次无损 JSON 校验，所以 CPU 恒定满一个核、RSS 却不涨。
完整根因、指纹和改法见 [07-event-self-excitation.md](07-event-self-excitation.md)，
问答版事故报告见 [zhaowen-dsh/docs](https://github.com/zhuobichen/zhaowen-dsh/blob/main/docs/%E4%BA%8B%E6%95%85%E6%8A%A5%E5%91%8A-QA-%E4%BC%9A%E8%AF%9D%E6%89%93%E5%BC%80%E5%8D%A1%E6%AD%BB-2026-12-06.md)。

本文前面 §1–§9 的内容仍然成立（冷加载确实全量物化、大会话确实是放大器），
但它们只解释"为什么慢"，不解释"为什么会永远卡住"。

## 附：本机体检/观测脚本

- 每分钟采样 `rss / cpu / list 延迟 / 常驻会话数` → `dsh/logs/mem.log`（Windows 计划任务，约 2MB 上限）
- 每次启动的 stderr 存到 `dsh/logs/history/`（原来每次启动都被覆盖，等于没有历史）
