# 会话里引用本地文件/图片：路径该写相对还是绝对

> 2026-12-07 的事故收口：会话里三张候选图全显示「图片无法预览」。
> 文件是好的（PNG 签名正常），错的是**路径的参照系**。

## 一句话

**相对路径是对的，但参照系必须是「会话的工作目录（cwd）」，不是"生成文件时的 shell 目录"。**
两个目录不一样时，相对路径就会指到一个不存在的地方。

## 机制（前端代码原文，`dsh-client-ui-chat`）

```js
const cwd = useSessions(s => s.byId[sessionId]?.cwd)     // 会话 cwd
resolve: path => fileMediaUrl(document.baseURI, resolveWorkspacePath(cwd, path))

function resolveWorkspacePath(cwd, path) {
  if (isAbsoluteWorkspacePath(path)) return path          // 绝对：原样用
  return `${cwd}/${path}`                                 // 相对：拼到会话 cwd 后面
}

function fileMediaUrl(base, path) {
  // 只接受绝对路径，拼成 /api/file?path=<绝对路径>
  return new URL(`api/file?path=${encodeURIComponent(path)}`, base).href
}
```

后端 `/api/file` 的注释写明：**路径和 MIME 类型都不限制访问**，只由连接鉴权和沙箱权限把关。
也就是说——两种写法**能力上完全一样**，差别只在「可移植性 vs 出错率」。

## 本次实例

| | 值 |
|---|---|
| 会话 cwd | `D:\github_project\ZhaoWen_GitHub维护` |
| 助手写的 markdown | `![候选 A](tmp_test/wordmark/preview-a.png)` |
| 实际去取 | `…\维护\tmp_test\wordmark\preview-a.png` → **不存在** |
| 真实文件 | `…\维护\weflow-cli\tmp_test\wordmark\preview-a.png` → 存在（17–20KB，PNG 头正常） |

原因：助手当时在 `weflow-cli` 目录里跑脚本生成图片，写 markdown 时按**当时的 shell 目录**写了相对路径；
而渲染时按**会话 cwd** 拼。两个 cwd 不是同一个 → 404 → 「图片无法预览」。

## 规则（按场景）

| 场景 | 写法 |
|---|---|
| 文件在**会话工作区内** | 相对会话 cwd（首选：可移植、导出不泄露本机路径） |
| 文件在**工作区外**（别的盘、`AppData`、别的项目） | **绝对路径**（相对只能靠 `..` 绕，脆且丑） |
| **仓库文档**里（README / docs，GitHub 渲染） | **一律相对**，绝对路径等于死链 |

同一套解析也用于**视频 / 音频 / 普通文件链接**（`fileMediaUrl`）和 `@路径` 引用，所以规则通用。

## 写完必须验一次

```python
import os
abs_path = r"D:\github_project\ZhaoWen_GitHub维护\weflow-cli\tmp_test\wordmark\preview-a.png"
cwd      = r"D:\github_project\ZhaoWen_GitHub维护"        # 会话 cwd，不是 shell cwd
print(os.path.relpath(abs_path, cwd))
# → weflow-cli\tmp_test\wordmark\preview-a.png
```

贴 `relpath` 的结果，就一定是"相对会话 cwd"的。**不要凭手感写。**

## 两个补充事实

1. **绝对路径在界面上不会显得很丑**：DSH 有个 `relativizeToCwd(text, cwd)`（注释写明 *display only*），
   会把以 cwd 开头的绝对路径在**展示**时缩短，但链接本身仍是绝对的。所以"怕难看"不是选相对的理由。
2. **沙箱仍会拦**：路径写得再对，如果落在 `fs` 访问策略之外，`/api/file` 会返回
   `FS_SANDBOX_DENIED`（403）而不是 404。**404 与 403 要分开看**：
   - 404 → 路径拼错了（本次这种）
   - 403 → 路径对，但没权限（沙箱/策略）

## 给 Agent 的硬规则（可直接抄进提示词）

> 在消息里贴本地图片/文件时：
> 1. 先用 `os.path.relpath(绝对路径, 会话cwd)` 算出相对路径；
> 2. 该路径不以 `..` 开头 → 用相对；否则用绝对；
> 3. 贴之前确认目标文件存在（`os.path.exists`）；
> 4. 仓库文档里永远用相对。
