// Renders the csa band and panes from fixture data into static HTML pages, so their look can be
// checked in a browser without the desktop app. It runs the mod's own hooks against a stand-in
// engine: the same view code the app runs, with Box, Text, Button and Svg drawn as HTML that
// approximates the desktop renderer (dark theme, system font, native-looking buttons).
//
// Usage, from the repository root:
//   node <typescript>/bin/tsc -p docs/research/2026-12-07-panel-v2/preview/tsconfig.json
//   node docs/research/2026-12-07-panel-v2/preview/render.mjs
// Output: work/preview/html/*.html
import { mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

import * as fx from './fixtures.mjs'

const root = resolve(import.meta.dirname, '../../../..')
const js = join(root, 'work/preview/js')
const out = join(root, 'work/preview/html')
mkdirSync(out, { recursive: true })

// The compiled modules import 'claude-code' and extensionless siblings: point them at the shim.
writeFileSync(join(js, 'claude-code.js'), readFileSync(join(import.meta.dirname, 'shim.mjs')))
for (const file of readdirSync(js).filter(name => name.endsWith('.js') && name !== 'claude-code.js')) {
  const source = readFileSync(join(js, file), 'utf8')
    .replace(/from 'claude-code'/g, "from './claude-code.js'")
    .replace(/from '\.\/(data|views)'/g, "from './$1.js'")
  writeFileSync(join(js, file), source)
}

// JSX compiles to bare h(...) calls.
globalThis.h = (tag, props, ...children) => {
  const flat = children.flat(Infinity).filter(child => child !== null && child !== undefined && child !== false && child !== '')
  return typeof tag === 'function' ? tag({ ...props, children: flat }) : { type: tag, props: props ?? {}, children: flat }
}
globalThis.Fragment = ({ children }) => ({ type: 'Box', props: { flexDirection: 'column' }, children })

const shim = await import(pathToFileURL(join(js, 'claude-code.js')).href)
const { register } = await import(pathToFileURL(join(js, 'register.js')).href)

const element = type => props => {
  const { children = [], ...rest } = props
  return { type, props: rest, children: [children].flat(Infinity) }
}
const ui = { Box: element('Box'), Text: element('Text'), Button: element('Button'), Svg: element('Svg') }

const handlers = {}
const on = (event, ...rest) => {
  const fn = rest.at(-1)
  ;(handlers[event] ??= []).push({ matcher: rest.length > 1 ? rest[0] : null, fn })
  return { catch: () => undefined }
}

const world = { pane: null, agents: fx.native, jobs: fx.jobs }
const argvData = argv => {
  if (argv[0] === 'git') {
    return argv[1] === 'status'
      ? '# branch.oid abc\n# branch.head panel-v2\n# branch.ab +3 -0\n1 .M N... 100644 100644 100644 a b hooks/csa-status/views.tsx\n1 .M N... 100644 100644 100644 a b hooks/csa-status/data.ts'
      : '.git/worktrees/panel-v2\nC:/src/cli-subagents/.git'
  }
  if (argv[1] === 'usage') return JSON.stringify(fx.usage)
  if (argv[1] === 'peek') return JSON.stringify(fx.peek)
  if (argv.includes('--all')) return JSON.stringify({ jobs: [...fx.otherJobs, ...world.jobs] })
  if (argv.includes('--session')) return JSON.stringify({ jobs: world.jobs })
  return JSON.stringify({ jobs: world.jobs.filter(job => ['running', 'waiting'].includes(job.state)) })
}

const $ = {
  ui: {
    resolve: () => ui,
    panes: async () => (world.pane ? [{ id: world.pane, isPlaced: true, isShown: true }] : []),
    open: async ({ id }) => { world.pane = id; return { isPlaced: true } },
    view: async () => ({}),
    notify: async () => ({ isSent: true }),
    toast: () => undefined,
  },
  clock: { now: async () => fx.NOW, every: () => undefined, after: (ms, fn) => { setTimeout(fn, 0) } },
  session: {
    surfaces: async () => ['desktop'],
    id: async () => fx.SESSION_ID,
    cwd: async () => fx.CWD.replace(/\\/g, '/'),
    turns: async () => 25,
    usage: async () => ({
      startedAt: fx.NOW - (9 * 1440 + 22 * 60) * 60_000,
      context: { tokens: 248_000, window: 400_000 },
      cost: { usd: 50 },
      rateLimits: fx.appLimits,
    }),
  },
  agent: { list: async () => world.agents },
  process: { run: async argv => ({ exitCode: 0, stdout: argvData(argv), isStdoutTruncated: false }) },
}

register(on, { desktop_status: true, cache_ttl: '1h' })
const call = async (event, e, next = async x => x) => {
  for (const { fn } of handlers[event] ?? []) await fn($, e, next)
}

await call('session.attach', { surface: 'desktop', clientId: 'preview' })
await call('agent.spawn', { prompt: `view=${fx.RELAYED_JOB}`, description: 'Sol 6.2 high · edit · csa panel data logic', subagentType: 'cli-subagents:cli-subagents-codex' },
  async () => ({ agentId: fx.RELAY_ID, model: 'claude-haiku-5-5' }))
const turn = { answer: 'ok', durationMs: 33_000, isAborted: false, turnId: 't1', reason: 'answer',
  usage: { model: 'claude-opus-5-5', input_tokens: 2_000, output_tokens: 1_000, cache_read_input_tokens: 83_000, cache_creation_input_tokens: 15_000 } }
await call('turn.complete', turn, async x => x)
// The last turn ended four minutes ago.
shim.store.set('lastTurn', { ...shim.store.get('lastTurn'), at: fx.NOW - 4 * 60_000 })

const renderBand = async (bodyColumns, isWorking = false) => {
  const [{ fn }] = handlers['ui.render'].filter(h => h.matcher?.component === 'AbovePrompt')
  return fn($, { surface: 'desktop', component: 'AbovePrompt', props: { hasSurvey: false, isWorking, bodyColumns } }, async () => null)
}
const renderPane = async requestId => {
  world.pane = requestId
  for (const { fn } of handlers['ui.render'].filter(h => h.matcher?.component === 'Pane')) {
    return fn($, { surface: 'desktop', component: 'Pane', requestId, props: { bodyColumns: 38, placement: 'dock' } }, async () => null)
  }
}

// ---- HTML ------------------------------------------------------------------------------------

const STEP = { xs: 4, sm: 8, md: 12, lg: 20, xl: 28 }
const CELL_X = 15 // a Box width cell, as measured on the desktop band
const CELL_Y = 8
const space = (value, cell) => (value === undefined ? undefined : typeof value === 'string' ? `${STEP[value]}px` : `${value * cell}px`)
const size = value => (value === undefined ? undefined : typeof value === 'string' ? value : `${value * CELL_X}px`)
const COLORS = { warning: 'var(--warning)', error: 'var(--error)', success: 'var(--success)', subtle: 'var(--subtle)' }
const color = value => COLORS[value] ?? value
const escape = text => String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
const css = styles => Object.entries(styles).filter(([, v]) => v !== undefined && v !== null && v !== '')
  .map(([k, v]) => `${k.replace(/[A-Z]/g, c => `-${c.toLowerCase()}`)}:${v}`).join(';')

const html = node => {
  if (node === null || node === undefined || node === false) return ''
  if (typeof node === 'string' || typeof node === 'number') return escape(node)
  if (Array.isArray(node)) return node.map(html).join('')
  const p = node.props ?? {}
  const inner = (node.children ?? []).map(html).join('')
  if (node.type === 'Box') {
    const style = css({
      display: p.display === 'none' ? 'none' : 'flex', flexDirection: p.flexDirection ?? 'row', flexWrap: p.flexWrap,
      flexGrow: p.flexGrow, flexShrink: p.flexShrink, alignItems: p.alignItems, alignSelf: p.alignSelf,
      justifyContent: p.justifyContent, columnGap: space(p.columnGap ?? p.gap, CELL_X), rowGap: space(p.rowGap ?? p.gap, CELL_Y),
      width: size(p.width), minWidth: size(p.minWidth), height: size(p.height),
      paddingLeft: space(p.paddingLeft ?? p.paddingX ?? p.padding, CELL_X), paddingRight: space(p.paddingRight ?? p.paddingX ?? p.padding, CELL_X),
      paddingTop: space(p.paddingTop ?? p.paddingY ?? p.padding, CELL_Y), paddingBottom: space(p.paddingBottom ?? p.paddingY ?? p.padding, CELL_Y),
      marginLeft: space(p.marginLeft ?? p.marginX ?? p.margin, CELL_X), marginTop: space(p.marginTop ?? p.marginY ?? p.margin, CELL_Y),
      border: p.borderStyle ? '1px solid var(--line)' : undefined, borderRadius: p.borderStyle === 'round' ? '10px' : undefined,
      background: p.backgroundColor ? color(p.backgroundColor) : undefined, minWidth0: undefined,
    })
    return `<div class="box${p.hover ? ' hov' : ''}" style="${style};min-width:0">${inner}</div>`
  }
  if (node.type === 'Text') {
    const truncate = p.wrap && p.wrap !== 'wrap'
    const style = css({
      color: p.color ? color(p.color) : p.dimColor ? 'var(--dim)' : undefined,
      fontWeight: { regular: 400, medium: 500, semibold: 600, bold: 700 }[p.weight ?? (p.bold ? 'semibold' : 'regular')],
      fontSize: { caption: '11px', footnote: '12px', body: '14px', heading: '18px', title: '22px' }[p.size ?? 'body'],
      fontVariantNumeric: p.tabular ? 'tabular-nums' : undefined,
      whiteSpace: truncate ? 'nowrap' : 'pre-wrap', overflow: truncate || p.maxLines ? 'hidden' : undefined,
      textOverflow: truncate ? 'ellipsis' : undefined, minWidth: truncate ? '0' : undefined,
    })
    return `<span class="text" style="${style}">${inner}</span>`
  }
  if (node.type === 'Button') {
    const label = p.label ?? inner
    if (p.role === 'dismiss') return `<button class="btn close" title="${escape(label)}">×</button>`
    const cls = ['btn', p.plain ? 'plain' : '', p.variant === 'primary' ? 'primary' : '', p.dimColor ? 'dim' : ''].join(' ')
    return `<button class="${cls}">${p.label ? escape(p.label) : inner}</button>`
  }
  if (node.type === 'Svg') return `<span class="svg" role="img" aria-label="${escape(p.alt)}">${p.source}</span>`
  return inner
}

const page = (title, sections) => `<!doctype html><html><head><meta charset="utf-8"><title>${escape(title)}</title><style>
:root{--bg:#1f1f1e;--panel:#262624;--text:#ecebe7;--dim:#9c9a94;--line:rgba(255,255,255,.12);--warning:#e0a54b;--error:#ef6b5f;--success:#7cbf7a;--subtle:rgba(255,255,255,.06)}
*{box-sizing:border-box}body{margin:0;padding:24px;background:#141413;color:var(--text);font:14px/1.45 "Segoe UI",system-ui,sans-serif;-webkit-font-smoothing:antialiased}
h2{font:600 12px/1 "Segoe UI",system-ui;color:#77756f;margin:0 0 8px;letter-spacing:.04em;text-transform:uppercase}
.frame{background:var(--bg);border:1px solid rgba(255,255,255,.07);border-radius:12px;padding:12px 14px;margin-bottom:28px}
.text{display:block}.box>.text{display:block}.svg{display:inline-flex;align-items:center}
.btn{font:inherit;font-size:13px;color:var(--text);background:rgba(255,255,255,.09);border:0;border-radius:8px;padding:3px 10px;white-space:nowrap;cursor:pointer}
.btn.dim{color:var(--dim)}.btn.primary{background:rgba(255,255,255,.2);color:#fff}
.btn.plain{background:none;padding:0}.btn.close{background:none;color:var(--dim);font-size:16px;padding:0 4px}
.hov{border-radius:6px}.hov:hover{background:var(--subtle)}
.prompt{margin-top:10px;height:44px;border:1px solid rgba(255,255,255,.1);border-radius:12px;background:#2a2a28;color:#6f6d68;padding:12px 14px;font-size:13px}
</style></head><body>${sections.map(([label, width, body, prompt]) =>
  `<h2>${escape(label)}</h2><div class="frame" style="width:${width}px">${body}${prompt ? '<div class="prompt">Reply to Claude…</div>' : ''}</div>`).join('')}</body></html>`

const write = (name, title, sections) => {
  writeFileSync(join(out, `${name}.html`), page(title, sections))
  console.log(`wrote work/preview/html/${name}.html`)
}

// Band at three widths, and with the cost breakdown open.
const bands = []
for (const [label, px] of [['wide', 1400], ['medium', 1000], ['compact', 760], ['narrow', 460]]) {
  bands.push([`Band · ${label} · ${px}px`, px, html(await renderBand(Math.floor((px - 28) / 12.5))), true])
}
write('band', 'csa band', bands)
shim.store.set('costOpen', true)
write('band-cost', 'csa band, cost open', [['Band · cost breakdown open · 1400px', 1400, html(await renderBand(110)), true]])
shim.store.set('costOpen', false)

// Usage pane.
world.pane = 'csa-quota'
await call('session.attach', { surface: 'desktop', clientId: 'preview-2' })
await new Promise(done => setTimeout(done, 50)) // let the background refresh settle
write('usage', 'csa usage pane', [['Usage pane · 480px', 480, html(await renderPane('csa-quota'))]])

// Agents pane: this session, all, and a job's details.
world.pane = 'csa-agents'
write('agents', 'csa agents pane', [['Agents pane · this session · 480px', 480, html(await renderPane('csa-agents'))]])
shim.store.set('showFinished', true)
write('agents-finished', 'csa agents pane, all finished', [['Agents pane · finished expanded · 480px', 480, html(await renderPane('csa-agents'))]])
shim.store.set('showFinished', false)
shim.store.set('allJobs', true)
shim.store.set('jobs', { at: fx.NOW, data: JSON.parse(argvData(['csa', 'jobs', '--json', '--all'])).jobs })
write('agents-all', 'csa agents pane, all', [['Agents pane · all · 480px', 480, html(await renderPane('csa-agents'))]])
shim.store.set('allJobs', false)
const find = (node, key) => {
  if (!node || typeof node !== 'object') return null
  if (Array.isArray(node)) return node.map(child => find(child, key)).find(Boolean) ?? null
  if (node.type === 'Button' && node.props?.key === key) return node
  return find(node.children, key)
}
const agentsTree = await renderPane('csa-agents')
await find(agentsTree, `csa-open-job-${fx.peek.job_id}`).props.onPress()
write('detail', 'csa job detail', [['Job detail · 480px', 480, html(await renderPane('csa-agents'))]])
