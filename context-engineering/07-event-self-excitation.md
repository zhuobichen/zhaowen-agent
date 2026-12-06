# 插件里的事件自激：`sync()` ↔ `tools/change` 事故复盘

> 2026-12-06 的事故收口记录。前面那篇 [06-session-load-hang.md](06-session-load-hang.md) 记的是
> "现象 + 排除法"，这篇记的是**最后定案的根因**和**以后怎么不再犯**。
> 完整问答版报告在 [zhaowen-dsh/docs/事故报告-QA-会话打开卡死-2026-12-06.md](https://github.com/zhuobichen/zhaowen-dsh/blob/main/docs/%E4%BA%8B%E6%95%85%E6%8A%A5%E5%91%8A-QA-%E4%BC%9A%E8%AF%9D%E6%89%93%E5%BC%80%E5%8D%A1%E6%AD%BB-2026-12-06.md)。

## 一句话

**监听事件 → 改状态 → 改状态的动作又同步触发同一事件。** 一旦闭环，就是永不停止的微任务链，
主线程被占满、所有 HTTP 全超时、只有重启能清空。

## 事故现场的形状

```
tools/change
  → sync()
  → release()   ── dispose 同步 emit tools/change ─┐
  → restrict()  ── 挂载同步 emit tools/change ─────┤
  ↑                                               │
  └────────── 微任务再排一轮 sync ←────────────────┘
```

`ScopedLayers.effect()` 在**挂载（action 之后）和 dispose 时都会同步调用 onChange**，
而 `dsh-tools` 把 onChange 直接接到了 `ctx.emit('tools/change')`。

## 稳态指纹（比热点排序更早发现问题）

| 信号 | 自激循环 | 一次性重活 |
|---|---|---|
| CPU | **恒定每分钟 +60 秒**（正好一个核） | 起伏，跑完就落 |
| RSS | **几乎不动**（不分配新对象） | 明显上涨 |
| 依赖接口 | 全部超时（一元 HTTP 也超时） | 慢但能回 |
| 重启后 | 1–20 分钟内复发 | 不再出现 |

**记住这条**：CPU 恒定满一个核 + 内存平整 = 先怀疑循环，别先怀疑内存。

## 为什么"降低单轮成本"没用

第一次修复只做了三件事：`titleOf` 不再全量物化事件、`enabledServersFor` 记忆化、
`schemas()` 加缓存。上线后指纹**一模一样**，因为：

1. 循环还在跑，单轮再快也会把核吃满；
2. "按 revision 缓存"在这个场景天然失效——缓存正好被自己每轮 emit 的 `tools/change` 打掉。

**先修性能、不断环，等于没修。**

## 正确改法（两条都做，最好再加一条用例）

1. **幂等判等**：改状态前先算"最终结果"（本例是 `mode + allow + deny + notice` 的签名），
   与"当前已生效的结果"相同就直接 return，不要"先撤再上"。
2. **自触发抑制**：执行改状态的动作期间置标志（本例 `applyingRestriction`），
   监听器看到标志就忽略——那是自己发出来的事件。
3. **回归用例**：触发一次 `agent/created`，断言限制**只施加一次**。
   变异验证很有用：退回旧行为时，一次事件实测触发 **22 次且还在增长**。

## 审查清单（新增/修改插件时逐条过）

- [ ] 我监听的事件，会不会被我的处理逻辑**同步**再触发一次？
- [ ] 我调用的 API（`restrict()` / `register()` / `dispose()` / `prompt.context()` / `emit()`）里，
      哪些会回调 `onChange` 或发事件？
- [ ] 会的话：**幂等判等**做了吗？**自触发标志**加了吗？
- [ ] 回归测试里有没有"触发一次事件，断言处理只跑一次"的用例？
- [ ] 排障时，我先看的是**稳态指纹**（CPU 恒定 / 内存平 / 计数还在涨），还是只看了热点排序？

## 顺带记住的三件事

1. **热点排序 ≠ 根因**。profile 只告诉你时间花在哪，不告诉你是不是在转圈。
   这次的 profile 里 `schemas → projectToolSchema → snapshotJsonValue → walkJsonValue` 占 58%，
   那只是循环的**体重**。
2. **客户端没有超时会放大伤害**。DSH 的 `doOpen()` 等第一帧可以无限等，
   只有"网关错误"才进 error 态，其它异常直接抛出 → `openState` 永远停在 loading。
3. **留证要自动化**。这次能定案靠两样：每分钟采样（rss/cpu/接口延迟/常驻会话数）、
   以及"检测到接口超时且 inspector 在听就自动抓 8 秒 CPU profile"。
   靠"卡住时叫人"是抓不到的——人会先重启。
