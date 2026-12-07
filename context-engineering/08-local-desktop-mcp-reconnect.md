# 08 · 本地桌面端 MCP：有限重试预算 = 启动顺序依赖

> 2026-12-07 排查「Zotero MCP 有时候识别不到」的定案记录。
> 代码位置与具体行号在 zhaowen-dsh 的 `packages/dsh-zotero-mcp/cordis.patch.yml` 注释里，
> 这里只记可迁移的部分。

## 用户眼里的症状

「Zotero 的 MCP 有时候能用，有时候不行，重启一下就好了。」

听起来像随机故障、像网络抖、像 Zotero 插件不稳。实际是**确定性的**，只取决于一件事：
**Zotero 比 DSH 先开还是后开。**

## 现场数据

| 时刻 | 事件 |
|---|---|
| 12-03 20:14 | DSH web 启动，Zotero 没开 → MCP 连接失败 |
| 12-03 20:22 | 20 次重试耗尽（1+2+4+8+16s，之后每 30s），`reason=gave-up`，工具被 unregister |
| 12-07 14:47 | 用户打开 Zotero。端口 23120 正常，`tools/list` 返回 29 个工具 |
| 12-07 15:00 | 会话里仍然是 `mcp-client(zotero): server is disconnected` |

也就是说：**服务端一直是好的，客户端在 90 小时前就已经放弃了，再也不会问一次。**

## 机制

`dsh-mcp-client` 的 `reconnect` 有 `maxAttempts`，超了就：

```
state = 'failed', reason = 'gave-up'
→ clearTools()（把已注册的工具全撤掉）
→ 不再排任何 timer
```

日志原话：

```
giving up after N consecutive failed reconnect attempts — tools unregistered;
reload the plugin or restart the Host to reconnect
```

算一下放弃时间（`initialDelayMs=1000, maxDelayMs=30000`）：

| maxAttempts | 退避序列 | 放弃时间 |
|---:|---|---:|
| 10（默认） | 1+2+4+8+16+…+30×5 | ≈ 3.5 分钟 |
| 20 | 1+2+4+8+16+30×15 | **≈ 8 分钟** |

**任何有限预算都会撞上**，因为桌面端应用本来就会关掉再开，而 DSH 可能连续跑几天。

## 规则

> 凡是「背后有个会关掉的桌面程序」的 MCP（Zotero、Obsidian、各种本地 agent 端口），
> `maxAttempts` **不要设有限值**。

```yaml
reconnect:
  enabled: true
  initialDelayMs: 1000
  maxDelayMs: 30000
  maxAttempts: 1000000   # 1000000 × 30s ≈ 347 天；delay 封顶 30s
```

为什么不是「调大一点」：调大只是把边界推到更远处，用户照样会在第 11 天中奖。
`maxDelayMs` 封顶 30s 意味着「打开 Zotero 后最多等半分钟」，
而 30s 一次的 localhost 连接尝试成本可以忽略。

## 反过来：stdio 型不要照抄

DSH **自己 spawn** 的 stdio MCP（`command: node xxx`），连不上通常不是「对方没开」，
而是「命令/路径根本不存在」——这种无限重试只是刷日志，正解是修路径或 `disabled: true`。

同一次排查里撞见两个，结论不同：

```yaml
# weflow：路径全是另一台机器的 → 改成本机路径后恢复（35 个工具）
weflow          command: D:\Node_js\node.exe             → 不存在
                args:    D:\github_project\...\weflow-cli\... → 不存在
                # 本机实际：C:\Program Files\nodejs\node.exe + E:\CodeProject\weflow-cli

# craft-anything：二进制本机根本没装 → 保持 disabled，不需要「修」
craft-anything  command: ...\craft-anything-cli.exe      → 不存在
                disabled: true                            → 已经是 true，是对的
```

教训有两条：

1. **`disabled: true` 的条目不算故障**。先看清楚是「想开但开不了」还是「本来就关着」，
   别把后者也记成一笔事故（我第一版就写错了）。
2. **路径型故障修好之后，照样要配无限重连**。weflow 读的是本机微信库，
   微信没开或库被锁的时候照样连不上——它属于「随时会回来」那一类，
   和 zotero 是同一个性质。**判断依据不是 transport 类型，是「对面那个东西会不会关掉」。**

## 排查清单

1. 先分型：**HTTP 型**（对方是常驻程序）还是 **stdio 型**（我们 spawn 的）？
2. HTTP 型报 disconnected → 先 `Test-NetConnection 127.0.0.1 <port>`，
   端口通就直接查 `reconnect` 预算，别怀疑 Zotero。
3. 拿一个裸客户端去 `tools/list`，能列出工具就证明「服务端无罪，是客户端放弃了」。
4. stdio 型报 disconnected → 先 `Test-Path` 那个 command，多半是路径问题。
5. 改完 `maxAttempts` 后触发热重载，看工具数有没有涨；涨了才算真连上。
   （本例：98 → 127（+zotero）→ 162（+weflow））
6. **改 bundle 里的 `cordis.patch.yml` 不会自动重载**，要动一下
   `profiles/<p>/cordis.patch.yml`（哪怕只加一行注释）来触发重新合成。
