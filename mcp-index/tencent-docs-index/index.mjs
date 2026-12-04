#!/usr/bin/env node
/**
 * tencent-docs-index —— 腾讯文档 MCP 的「索引 + 分派器」。
 *
 * 远端 https://docs.qq.com/openapi/mcp 一次下发 251 个工具、约 48 万字符的 schema
 *（≈11.5 万 token）。这个进程把它变成一个 3 工具的小 MCP：
 *
 *   tdocs_search  索引检索：按关键词/模块找工具，只回「名字 + 一行业务说明」
 *   tdocs_schema  按需取一个字工具的完整 inputSchema（那 2.5 万字符只在真要调时才付）
 *   tdocs_call    分派：把调用原样转发给远端真实的 tools/call
 *
 * 好处：常驻上下文从 11.5 万 token 降到约 1 千；能力一个不少（照样能调任何工具）。
 * 远端名字带点（doc.set_table_layout），DSH 侧会把它变成 doc_set_table_layout_<hash>，
 * 这里两种写法都认。
 */
import { Server } from '@modelcontextprotocol/sdk/server/index.js'
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StreamableHTTPClientTransport } from '@modelcontextprotocol/sdk/client/streamableHttp.js'
import { readFileSync, writeFileSync, mkdirSync, statSync } from 'node:fs'
import { dirname } from 'node:path'
import {
  ListToolsRequestSchema,
  CallToolRequestSchema,
} from '@modelcontextprotocol/sdk/types.js'

const ENDPOINT = process.env.TDOCS_ENDPOINT ?? 'https://docs.qq.com/openapi/mcp'
const TOKEN = process.env.TENCENT_DOCS_TOKEN ?? ''
const CACHE = process.env.TDOCS_INDEX_CACHE ?? ''
const TTL_MS = Number(process.env.TDOCS_INDEX_TTL_MS ?? 6 * 60 * 60 * 1000)

// ── 目录缓存 ────────────────────────────────────────────────────────────
/** @type {{at:number, tools:Array<{name:string,description:string,inputSchema:any}>}|null} */
let catalog = null
let connecting = null

function loadCache() {
  if (catalog || CACHE === '') return
  try {
    const raw = JSON.parse(readFileSync(CACHE, 'utf8'))
    if (raw && Array.isArray(raw.tools) && raw.tools.length > 0) catalog = raw
  } catch { /* 没缓存就现拉 */ }
}

function saveCache() {
  if (CACHE === '' || catalog === null) return
  try {
    mkdirSync(dirname(CACHE), { recursive: true })
    writeFileSync(CACHE, JSON.stringify(catalog), 'utf8')
  } catch { /* 缓存写失败不影响功能 */ }
}

async function getCatalog(force = false) {
  loadCache()
  const fresh = catalog !== null && Date.now() - catalog.at < TTL_MS
  if (fresh && !force) return catalog
  if (connecting) return connecting
  connecting = (async () => {
    const transport = new StreamableHTTPClientTransport(new URL(ENDPOINT), {
      requestInit: { headers: TOKEN ? { Authorization: TOKEN } : {} },
    })
    const client = new Client({ name: 'tencent-docs-index', version: '0.1.0' }, { capabilities: {} })
    await client.connect(transport)
    const res = await client.listTools()
    catalog = {
      at: Date.now(),
      tools: res.tools.map(t => ({
        name: t.name,
        description: t.description ?? '',
        inputSchema: t.inputSchema ?? { type: 'object' },
      })),
    }
    await client.close().catch(() => {})
    saveCache()
    return catalog
  })()
  try {
    return await connecting
  } finally {
    connecting = null
  }
}

// ── 名字归一化 ─────────────────────────────────────────────────────────
/** DSH 会把 doc.set_table_layout 变成 doc_set_table_layout_<12hex>；这里剥回来。 */
function normalize(name) {
  return String(name).trim()
    .replace(/__/g, '.')
    .replace(/_([0-9a-f]{12})$/, '')
}

function variants(tool) {
  const n = tool.name
  return [n, n.replaceAll('.', '_'), n.replaceAll('.', '_') + '_' + hash12(n)]
}

function hash12(s) {
  // 和 DSH 侧一样的短哈希不可复现也没关系：只用于「认得出来」的模糊提示
  let h = 0
  for (let i = 0; i < s.length; i += 1) h = (h * 31 + s.charCodeAt(i)) >>> 0
  return h.toString(16).padStart(8, '0').slice(0, 8)
}

function familyOf(name) {
  const dot = name.indexOf('.')
  if (dot > 0) return name.slice(0, dot)
  const us = name.indexOf('_')
  return us > 0 ? name.slice(0, us) : name
}

function oneLine(text, max = 110) {
  const s = String(text ?? '').replace(/\s+/g, ' ').trim()
  return s.length > max ? s.slice(0, max - 1) + '…' : s
}

function findTool(name) {
  const want = normalize(name)
  const tools = catalog.tools
  return tools.find(t => t.name === want)
    ?? tools.find(t => t.name.replaceAll('.', '_') === want.replaceAll('.', '_'))
    ?? tools.find(t => t.name.endsWith('.' + want) || t.name === want.split('_').join('.'))
    ?? null
}

// ── MCP 服务端 ─────────────────────────────────────────────────────────
const server = new Server(
  { name: 'tencent-docs-index', version: '0.1.0' },
  { capabilities: { tools: {} } },
)

const TOOLS = [
  {
    name: 'tdocs_search',
    description: '腾讯文档工具索引。远端有 251 个工具（doc.* / slide.* / smartsheet.* / sheet.* / '
      + 'smartcanvas.* / flowchart / ocr / 文件管理等），这里按关键词或模块检索，只返回「工具名 + 一行说明」，'
      + '不返回 schema。找到目标后用 tdocs_schema 取参数格式，再用 tdocs_call 执行。'
      + '不带参数时返回模块总览（每个模块多少工具）。',
    inputSchema: {
      type: 'object',
      properties: {
        query: { type: 'string', description: '关键词：中文/英文都行，如「插入表格」「导出」「智能表 记录」' },
        family: { type: 'string', description: '只看某个模块，如 doc / slide / smartsheet / sheet / manage' },
        limit: { type: 'number', description: '最多返回几条，默认 15，上限 60' },
      },
    },
  },
  {
    name: 'tdocs_schema',
    description: '取腾讯文档某个工具的完整参数 schema（JSON Schema）。只在准备调用某个工具时用，'
      + '因为部分工具（如 smartsheet.add_fields）的 schema 有 2.5 万字符。',
    inputSchema: {
      type: 'object',
      properties: {
        name: { type: 'string', description: '工具名，tdocs_search 返回的那个（doc.set_table_layout 或 doc_set_table_layout 都认）' },
      },
      required: ['name'],
    },
  },
  {
    name: 'tdocs_call',
    description: '执行腾讯文档工具：把 name + arguments 原样转发给远端 MCP。参数格式先用 tdocs_schema 查。'
      + '返回就是远端工具的结果文本。',
    inputSchema: {
      type: 'object',
      properties: {
        name: { type: 'string', description: '工具名（远端原名，带点也可以）' },
        arguments: { type: 'object', description: '该工具的参数对象' },
      },
      required: ['name'],
    },
  },
]

server.setRequestHandler(ListToolsRequestSchema, async () => ({ tools: TOOLS }))

server.setRequestHandler(CallToolRequestSchema, async (req) => {
  const { name, arguments: args = {} } = req.params
  try {
    if (name === 'tdocs_search') return await doSearch(args)
    if (name === 'tdocs_schema') return await doSchema(args)
    if (name === 'tdocs_call') return await doCall(args)
    return { content: [{ type: 'text', text: `未知工具 ${name}；可用 tdocs_search / tdocs_schema / tdocs_call` }], isError: true }
  } catch (error) {
    return { content: [{ type: 'text', text: `tencent-docs-index 出错：${String(error?.message ?? error)}` }], isError: true }
  }
})

async function doSearch({ query, family, limit }) {
  const cat = await getCatalog()
  const tools = cat.tools
  const n = Math.min(Math.max(Number(limit) || 15, 1), 60)

  if (!query && !family) {
    const groups = new Map()
    for (const t of tools) {
      const f = familyOf(t.name)
      groups.set(f, (groups.get(f) ?? 0) + 1)
    }
    const lines = [...groups.entries()].sort((a, b) => b[1] - a[1])
      .map(([f, c]) => `${f}(${c})`).join('  ')
    return text(`腾讯文档远端共 ${tools.length} 个工具，按模块：\n${lines}\n\n`
      + '用 tdocs_search 带 query 或 family 缩小范围；示例：{"query":"插入表格"}、{"family":"slide"}。')
  }

  const q = String(query ?? '').toLowerCase()
  const fam = family ? String(family).toLowerCase() : ''
  let hits = tools.filter(t => {
    if (fam && familyOf(t.name).toLowerCase() !== fam) return false
    if (!q) return true
    return t.name.toLowerCase().includes(q) || (t.description ?? '').toLowerCase().includes(q)
  })
  // 命中过多时优先「名字里就有这个词」的
  if (hits.length > n) {
    hits = hits.sort((a, b) => {
      const an = a.name.toLowerCase().includes(q) ? 0 : 1
      const bn = b.name.toLowerCase().includes(q) ? 0 : 1
      return an - bn || a.name.localeCompare(b.name)
    })
  }
  if (hits.length === 0) {
    return text(`没有匹配「${query ?? ''}」的工具。试试更短的关键词，或先不带参数看模块总览。`)
  }
  const shown = hits.slice(0, n)
  const lines = shown.map(t => `- ${t.name} — ${oneLine(t.description)}`).join('\n')
  return text(`${hits.length} 个匹配，显示前 ${shown.length} 个：\n${lines}\n\n`
    + '取参数：tdocs_schema {"name":"..."}；执行：tdocs_call {"name":"...","arguments":{...}}')
}

async function doSchema({ name }) {
  if (!name) return err('需要 name')
  const cat = await getCatalog()
  const t = findTool(name)
  if (!t) {
    const want = normalize(name).toLowerCase()
    const near = cat.tools
      .map(x => [x.name, x.name.toLowerCase().includes(want.split(/[._]/)[0]) ? 0 : 1])
      .filter(([, score]) => score === 0).slice(0, 8).map(([x]) => x)
    return err(`没有工具「${name}」。${near.length ? '相近的：' + near.join(', ') : '先用 tdocs_search 查。'}`)
  }
  return text(`# ${t.name}\n${t.description ?? ''}\n\n\`\`\`json\n${JSON.stringify(t.inputSchema, null, 2)}\n\`\`\``)
}

async function doCall({ name, arguments: args }) {
  if (!name) return err('需要 name')
  const cat = await getCatalog()
  const t = findTool(name)
  const realName = t?.name ?? name
  const transport = new StreamableHTTPClientTransport(new URL(ENDPOINT), {
    requestInit: { headers: TOKEN ? { Authorization: TOKEN } : {} },
  })
  const client = new Client({ name: 'tencent-docs-index', version: '0.1.0' }, { capabilities: {} })
  await client.connect(transport)
  try {
    const res = await client.callTool({ name: realName, arguments: args ?? {} })
    const content = Array.isArray(res.content) ? res.content : []
    const out = content.map(c => (c.type === 'text' ? c.text : `[${c.type}]`)).join('\n')
    const clipped = out.length > 60000 ? out.slice(0, 60000) + '\n…（已截断，完整结果请缩小查询范围）' : out
    return { content: [{ type: 'text', text: clipped || '（远端返回空）' }], isError: res.isError === true }
  } finally {
    await client.close().catch(() => {})
  }
}

function text(s) {
  return { content: [{ type: 'text', text: s }] }
}
function err(s) {
  return { content: [{ type: 'text', text: s }], isError: true }
}

const transport = new StdioServerTransport()
await server.connect(transport)
