# 04 · 改完要不要重启：热重载与冷重启

结论一句话：**写进 `cordis.patch.yml`（profile 层或 home 层）就是热的；写进 bundle 的一律是冷的。**

## 机制（有代码依据）

DSH 起完插件树后会做两件事（`profile-boot` 的 `runProfile`）：

```js
// 1) 如果没有 HMR，就装一个
await ctx.loader.create({ name: "@deepseek-ai/cordis-plugin-hmr", config: { root: [] } })

// 2) 对「profile 的 patch」和「home 的 patch」各注册一个文件监听
await watchUserPatches(ctx, { filename: composed.profile.patchPath, compose: composeLive })
await watchUserPatches(ctx, { filename: homePatchPath(),              compose: composeLive })
```

`composeLive()` 读的是：

```
bundledPatches（boot 时抓进内存，不重读）
+ profile/cordis.patch.yml（重读）
+ $DSH_HOME/cordis.patch.yml（重读）
+ overlays（boot 时抓进内存）
```

文件一变 → `hmr.registerConfig` 的回调重读该 patch → `entry.update({ config: { patches } })`
→ loader 按 `id` 做 diff：新增的 entry 现起、删掉的现停、只改 `config` 的只重启那一条。

于是工具注册表发出 `tools/change`，**下一个请求**重建工具定义与 prompt 前缀
（会话日志里 `request/header` 的 `reason` 从 `initial` 变成 `change`）。
正在跑的那一轮不受影响 —— 有时候新 schema 会在同一轮中途就推下来。

## 实测

同一个会话、没重启过进程，两次改配置：

| 时间 | reason | 工具数 | 工具 JSON | 说明 |
|---|---|---:|---:|---|
| 18:51:52 | initial | 473 | 515,440 字符 | 原样（含 251 个腾讯文档工具） |
| 19:06:57 | change | 222 | 197,586 字符 | 在 profile patch 里把原 server 设 `disabled: true` |
| 19:16:48 | change | 225 | 198,854 字符 | 在 profile patch 里加索引 server（+3 个工具） |

两次都只改文件、没重启。

## 对照表

**热重载（不重启进程）**

| 改什么 | 机制 |
|---|---|
| `profiles/<p>/cordis.patch.yml` | HMR 监听 → 即时重组 |
| `$DSH_HOME/cordis.patch.yml`（home 层） | 同上 |
| 插件代码 / 客户端 bundle | `cordis-plugin-hmr` 热替换；客户端插件还要 `pnpm run dev:web` 在跑才会即时重建 |
| agent 预设目录 | `list()/resolve()` 每次读盘（unmemoized），新建的预设立刻可见；但只在**建会话**时 mount |
| 工具目录变化 | `tools/change` → 下一请求重建，`request/header` reason=change |

**冷重启（要重启进程）**

| 改什么 | 为什么 |
|---|---|
| **bundle 的 `cordis.patch.yml`** | `bundlePatches` 在 boot 时就被抓进内存，`composeLive()` 不重读 |
| `package.json` 的 `dsh.profile.bundles` | 启动时组装 |
| 装 / 升级 / 卸插件包 | 走 `plugin_manager`，它会回 `nextStep` |
| DSH 自身、electron 主进程、渲染层 | 要 rebuild + 刷页面 |

## 两个容易踩的

1. **`profiles/<p>/cordis.yml` 是启动时生成的全量树**，手改无效，下次启动会被覆盖。
   要改永远改 `cordis.patch.yml`。
2. **放在 bundle 里的 entry 想热改**：把它挪到 profile patch 里（`insert` 一条同 `id` 的），
   原来的 bundle 那条留着不动或者设 `disabled`。我就是先写进 bundle → 半天不生效 →
   挪到 profile patch → 立刻生效。

## 判断流程

```
改完 → 读会话日志最后一条 request/header
        ├─ reason 变 change、工具数变了 → 热生效，别重启
        └─ 没变化 → 你改的是冷层（bundle / bundles 列表 / 包本身），重启
```
