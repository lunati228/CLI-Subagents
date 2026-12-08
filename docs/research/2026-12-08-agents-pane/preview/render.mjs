// Renders the Agents pane and its job detail through the mod's registered hooks into static HTML,
// in the host calibration of the 0.2.66 screenshots: pane #191919, text #efefef, muted #9c9c9c,
// success #53c556 (all sampled from 12.png), the band-polish amber, type and spacing steps.
// What the host decides (button insets, the radius a `round` border gets, the focus ring) is
// approximated here; the README lists it under the live check.
//
// Usage, from the repository root, after compiling with this folder's tsconfig:
//   node docs/research/2026-12-08-agents-pane/preview/render.mjs
// Output: work/agents-pane/html/*.html
import { mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

import * as fx from './fixtures.mjs'

const root = resolve(import.meta.dirname, '../../../..')
const js = join(root, 'work/agents-pane/js')
const out = join(root, 'work/agents-pane/html')
mkdirSync(out, { recursive: true })
writeFileSync(join(js, 'claude-code.js'), readFileSync(join(root, 'docs/research/2026-12-07-panel-v2/preview/shim.mjs')))
for (const file of readdirSync(js).filter(name => name.endsWith('.js') && name !== 'claude-code.js')) {
  writeFileSync(join(js, file), readFileSync(join(js, file), 'utf8')
    .replace(/from 'claude-code'/g, "from './claude-code.js'")
    .replace(/from '\.\/(data|views)'/g, "from './$1.js'"))
}

globalThis.h = (tag, props, ...children) => {
  const flat = children.flat(Infinity).filter(child => child !== null && child !== undefined && child !== false && child !== '')
  return typeof tag === 'function' ? tag({ ...props, children: flat }) : { type: tag, props: props ?? {}, children: flat }
}
globalThis.Fragment = ({ children }) => ({ type: 'Box', props: { flexDirection: 'column' }, children })

const shim = await import(pathToFileURL(join(js, 'claude-code.js')).href)
const { register } = await import(pathToFileURL(join(js, 'register.js')).href)

const element = type => ({ children = [], ...props }) => ({ type, props, children: [children].flat(Infinity) })
const ui = { Box: element('Box'), Text: element('Text'), Button: element('Button'), Svg: element('Svg') }

const handlers = {}
const on = (event, ...rest) => {
  ;(handlers[event] ??= []).push({ matcher: rest.length > 1 ? rest[0] : null, fn: rest.at(-1) })
  return { catch: () => undefined }
}
const timers = []
const world = { pane: null }
const feed = argv => {
  if (argv[1] === 'peek') return fx.peek
  if (argv[1] === 'usage') return { accounts: [], spend: [] }
  return { generated_at: fx.NOW / 1000, jobs: argv.includes('--session') ? fx.jobs : [...fx.jobs, ...fx.otherJobs] }
}
const $ = {
  ui: {
    resolve: () => ui,
    panes: async () => (world.pane ? [{ id: world.pane, isPlaced: true, isShown: true }] : []),
    open: async ({ id }) => { world.pane = id; return { isPlaced: true } },
    view: async () => ({}), notify: async () => ({ isSent: true }), toast: () => undefined,
  },
  clock: { now: async () => fx.NOW, every: () => undefined, after: (_ms, fn) => { timers.push(fn) } },
  session: {
    surfaces: async () => ['desktop'], id: async () => fx.SESSION_ID, cwd: async () => fx.CWD, turns: async () => 4,
    usage: async () => ({ startedAt: fx.NOW - 3_600_000, context: { tokens: 90_000, window: 400_000 }, cost: { usd: 12 }, rateLimits: [] }),
  },
  agent: { list: async () => [] },
  process: { run: async argv => ({ exitCode: 0, stdout: JSON.stringify(feed(argv)), isStdoutTruncated: false }) },
}
register(on, { desktop_status: true, cache_ttl: '1h' })
const call = async (event, e) => { for (const { fn } of handlers[event] ?? []) await fn($, e, async x => x) }
const flush = async () => { while (timers.length) await timers.shift()() }
const renderPane = async () => {
  const [{ fn }] = handlers['ui.render'].filter(h => h.matcher?.component === 'Pane')
  return fn($, { surface: 'desktop', component: 'Pane', requestId: 'csa-agents', props: { bodyColumns: 60, placement: 'dock' } }, async () => null)
}
const band = async () => {
  const [{ fn }] = handlers['ui.render'].filter(h => h.matcher?.component === 'AbovePrompt')
  return fn($, { surface: 'desktop', component: 'AbovePrompt', props: { hasSurvey: false, isWorking: false, bodyColumns: 110 } }, async () => null)
}
const find = (node, key) => {
  if (!node || typeof node !== 'object') return null
  if (Array.isArray(node)) return node.map(child => find(child, key)).find(Boolean) ?? null
  if (node.props?.key === key && node.props.onPress) return node
  return find(node.children, key)
}

// ---- HTML ----------------------------------------------------------------------------------

const ROW = { xs: 4, sm: 8, md: 12, lg: 16, xl: 24 }
const COL = { xs: 8, sm: 12, md: 16, lg: 20, xl: 28 }
const CELL = 7.5
const COLORS = { warning: 'var(--warning)', error: 'var(--error)', success: 'var(--success)', subtle: 'var(--subtle)', suggestion: 'var(--suggestion)' }
const color = value => COLORS[value] ?? value
const space = (steps, value) => value === undefined ? undefined : typeof value === 'number' ? `${value * CELL}px` : `${steps[value]}px`
const size = value => value === undefined ? undefined : typeof value === 'number' ? `${value * CELL}px` : value
const escape = text => String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
const css = styles => Object.entries(styles).filter(([, v]) => v !== undefined && v !== null && v !== '')
  .map(([k, v]) => `${k.startsWith('--') ? k : k.replace(/[A-Z]/g, c => `-${c.toLowerCase()}`)}:${v}`).join(';')

const html = (node, inline = false) => {
  if (node === null || node === undefined || node === false) return ''
  if (typeof node === 'string' || typeof node === 'number') return escape(node)
  if (Array.isArray(node)) return node.map(child => html(child, inline)).join('')
  const p = node.props ?? {}
  const key = p.key ? ` data-key="${escape(p.key)}"` : ''
  if (node.type === 'Box') {
    const style = css({
      display: p.display === 'none' ? 'none' : 'flex', flexDirection: p.flexDirection ?? 'row', flexWrap: p.flexWrap,
      flexGrow: p.flexGrow, flexShrink: p.flexShrink, alignItems: p.alignItems, justifyContent: p.justifyContent,
      columnGap: space(COL, p.columnGap ?? p.gap), rowGap: space(ROW, p.rowGap ?? p.gap),
      width: size(p.width), minWidth: size(p.minWidth) ?? '0',
      paddingLeft: space(COL, p.paddingLeft ?? p.paddingX ?? p.padding), paddingRight: space(COL, p.paddingRight ?? p.paddingX ?? p.padding),
      paddingTop: space(ROW, p.paddingTop ?? p.paddingY ?? p.padding), paddingBottom: space(ROW, p.paddingBottom ?? p.paddingY ?? p.padding),
      border: p.borderStyle ? `1px solid ${color(p.borderColor) ?? 'var(--line)'}` : undefined,
      borderRadius: p.borderStyle === 'round' ? '8px' : undefined,
      background: p.backgroundColor ? color(p.backgroundColor) : undefined,
      '--hover-bg': p.hover?.backgroundColor ? color(p.hover.backgroundColor) : undefined,
      '--hover-line': p.hover?.borderColor ? color(p.hover.borderColor) : undefined,
    })
    return `<div class="box${p.hover ? ' hov' : ''}"${key} style="${style}">${html(node.children)}</div>`
  }
  if (node.type === 'Text') {
    const cut = p.wrap && p.wrap !== 'wrap'
    const clamp = !cut && p.maxLines
    const style = css({
      color: p.color ? color(p.color) : p.dimColor ? 'var(--dim)' : undefined,
      fontWeight: { regular: 400, medium: 500, semibold: 600, bold: 700 }[p.weight ?? (p.bold ? 'semibold' : undefined)],
      fontSize: { caption: '11px', footnote: '12px', body: '14px', heading: '18px', title: '22px' }[p.size],
      fontVariantNumeric: p.tabular ? 'tabular-nums' : undefined,
      whiteSpace: cut ? 'nowrap' : inline ? undefined : 'pre-wrap', overflow: cut || clamp ? 'hidden' : undefined,
      textOverflow: cut ? 'ellipsis' : undefined, display: clamp ? '-webkit-box' : inline ? undefined : 'block',
      WebkitLineClamp: clamp || undefined, WebkitBoxOrient: clamp ? 'vertical' : undefined,
    }).replace('webkit-line-clamp', '-webkit-line-clamp').replace('webkit-box-orient', '-webkit-box-orient')
    return `<span class="text"${key} style="${style}">${html(node.children, true)}</span>`
  }
  if (node.type === 'Button') {
    const cls = ['btn', p.plain ? 'plain' : '', p.variant === 'primary' ? 'primary' : '', p.dimColor ? 'dim' : ''].join(' ')
    return `<button class="${cls}"${key}>${p.label ? escape(p.label) : html(node.children)}</button>`
  }
  if (node.type === 'Svg') return `<span class="svg" role="img" aria-label="${escape(p.alt)}">${p.source}</span>`
  return html(node.children)
}

const styles = `
:root{--pane:#191919;--text:#efefef;--dim:#9c9c9c;--line:rgba(255,255,255,.12);--warning:#eca82e;--error:#f57672;--success:#53c556;--subtle:#9c9c9c;--suggestion:#b1b9f9}
*{box-sizing:border-box}body{margin:0;background:var(--pane);color:var(--text);font:14px/1.45 "Segoe UI",system-ui,sans-serif;-webkit-font-smoothing:antialiased}
.pane{padding:14px 14px 20px}.text{min-width:0}
.btn{font:inherit;color:inherit;background:#3b3b3b;border:0;border-radius:8px;padding:3px 10px;white-space:nowrap;cursor:pointer;min-height:28px}
.btn.primary{background:#efefef;color:#191919}.btn.dim{color:var(--dim)}.btn:hover{background:#4a4a4a}.btn.primary:hover{background:#fff}
.btn.plain{background:none;padding:1px 6px;border-radius:6px;min-height:0;text-align:left;white-space:normal;margin:0 -6px}
.btn.plain:hover{background:none}.btn:focus-visible{outline:2px solid #5b8fd9;outline-offset:1px}
.hov:hover,.hov.force{background:var(--hover-bg)!important;border-color:var(--hover-line)!important}
`
const page = (name, width, tree, script = '') => {
  writeFileSync(join(out, `${name}.html`), `<!doctype html><html lang="en"><meta charset="utf-8"><title>${escape(name)}</title><style>${styles}</style>` +
    `<body><div class="pane" data-name="${name}" style="width:${width}px">${html(tree)}</div>${script}</body></html>`)
  console.log(`wrote work/agents-pane/html/${name}.html`)
}
const pressed = key => `<script>document.querySelector('[data-key="${key}"]').classList.add('force')</script>`

await call('session.attach', { surface: 'desktop', clientId: 'preview' })
// The pane opens from the band's button, as in the app.
await find(await band(), 'csa-agents').props.onPress()
await flush()
for (const width of [540, 869]) {
  page(`agents-${width}`, width, await renderPane())
}
await find(await renderPane(), 'csa-finished').props.onPress()
for (const width of [540, 869]) {
  page(`agents-expanded-${width}`, width, await renderPane(), pressed(`csa-card-job-${fx.jobs[2].job_id}`))
}
await find(await renderPane(), 'csa-scope-all').props.onPress()
page('agents-all-540', 540, await renderPane())
await flush()
await find(await renderPane(), 'csa-scope-session').props.onPress()
await flush()
await find(await renderPane(), `csa-open-job-${fx.OPUS_JOB}`).props.onPress()
page('detail-loading-540', 540, await renderPane())
await flush()
for (const width of [540, 869]) page(`detail-${width}`, width, await renderPane())
shim.store.clear()
