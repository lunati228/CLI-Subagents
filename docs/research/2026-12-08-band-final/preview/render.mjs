// Render the registered Desktop hook in the band-polish host calibration.
// Usage: node render.mjs <js dir> <html dir>
import { mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

const [build, out] = process.argv.slice(2).map(p => resolve(p))
mkdirSync(out, { recursive: true })
writeFileSync(join(build, 'claude-code.js'), readFileSync(new URL('../../2026-12-07-panel-v2/preview/shim.mjs', import.meta.url)))
for (const name of readdirSync(build).filter(name => name.endsWith('.js') && name !== 'claude-code.js')) {
  const file = join(build, name)
  writeFileSync(file, readFileSync(file, 'utf8')
    .replace(/from 'claude-code'/g, "from './claude-code.js'")
    .replace(/from '\.\/(data|views)'/g, "from './$1.js'"))
}

globalThis.h = (tag, props, ...children) => {
  const flat = children.flat(Infinity).filter(child => child != null && typeof child !== 'boolean')
  return typeof tag === 'function' ? tag({ ...props, children: flat }) : { type: tag, props: props ?? {}, children: flat }
}
globalThis.Fragment = ({ children }) => children
const { store } = await import(pathToFileURL(join(build, 'claude-code.js')).href)
const { register } = await import(pathToFileURL(join(build, 'register.js')).href)

const hooks = new Map()
register((event, ...args) => {
  hooks.set(args[0]?.component ?? event, args.at(-1))
  return { catch() {} }
}, { desktop_status: true })
const ui = Object.fromEntries(['Box', 'Button', 'Svg', 'Text']
  .map(type => [type, ({ children, ...props }) => ({ type, props, children })]))
const now = Date.parse('2026-12-08T14:00:00Z')
const filled = { context: { tokens: 313_000, window: 400_000 }, ageHours: 21 * 24 + 3, prompts: 17, usd: 42.00, agents: 3,
  limits: { five: [1, 296], week: [0, 166 * 60] }, turn: { durationMs: 19_000, input: 17, read: 83 } }
// The values on screen in live-0.2.66.png.
const live = { context: { tokens: 306_000, window: 400_000 }, ageHours: 2.1, prompts: 10, usd: 8.00, agents: 0,
  limits: { five: [8, 271], week: [1, (6 * 24 + 21) * 60 + 30] }, turn: { durationMs: 44_000, input: 0, read: 100 } }
let fixture = filled
const $ = {
  ui: { resolve: () => ui, panes: async () => [], notify: async () => ({ isSent: true }) },
  clock: { now: async () => now, every() {}, after() {} },
  session: {
    id: async () => 'band-fixture',
    cwd: async () => 'C:/fixture',
    surfaces: async () => ['desktop'],
    turns: async () => fixture.prompts,
    usage: async () => ({
      startedAt: now - fixture.ageHours * 3_600_000,
      context: fixture.context,
      cost: { usd: fixture.usd },
      rateLimits: fixture.limits ? [
        { kind: 'five_hour', percentUsed: fixture.full ? 100 : fixture.limits.five[0], resetsAt: new Date(now + fixture.limits.five[1] * 60_000).toISOString() },
        { kind: 'seven_day', percentUsed: fixture.full ? 100 : fixture.limits.week[0], resetsAt: new Date(now + fixture.limits.week[1] * 60_000).toISOString() },
      ] : [],
    }),
  },
  agent: { list: async () => Array.from({ length: fixture.agents }, () => ({ type: 'general-purpose', status: 'running' })) },
  process: { run: async argv => ({ exitCode: 0, stdout: argv[1] === 'jobs' ? '{"jobs":[]}' : '{"accounts":[],"spend":[]}' }) },
}
const call = (event, props = {}) => hooks.get(event)($, { surface: 'desktop', ...props }, async () => null)
const populate = async state => {
  store.clear()
  if (!state) return
  fixture = state
  await call('session.attach')
  if (state.turn) await call('turn.complete', {
    turnId: 'fixture-turn', durationMs: state.turn.durationMs,
    usage: { model: 'claude-opus-5-5', input_tokens: state.turn.input, output_tokens: 0, cache_creation_input_tokens: 0, cache_read_input_tokens: state.turn.read },
  })
}

// Host calibration from docs/research/2026-12-08-band-polish: 1.25 scale, 7.5 px cells, 8 px card
// insets, the mod API's spacing steps and type sizes.
const SCALE = 1.25
const CELL = 7.5
const PAD = 8
// Card padding above and below the band, measured on live-0.2.66.png: the buttons sit 20 device px
// below the card's top edge and 30 px above its bottom with the 0.2.66 band's `xs` padding.
const PAD_TOP = 9
const PAD_BOTTOM = 19
const rowSteps = { xs: 4, sm: 8, md: 12, lg: 16, xl: 24 }
const columnSteps = { xs: 8, sm: 12, md: 16, lg: 20, xl: 24 }
const sizes = { caption: '11px', footnote: '12px', body: '14px', heading: '18px', title: '22px' }
const weights = { regular: 400, medium: 500, semibold: 600, bold: 700 }
const size = value => typeof value === 'number' ? `${value * CELL}px` : value
const space = (steps, value) => value === undefined ? undefined : typeof value === 'number' ? `${value * CELL}px` : `${steps[value]}px`
const escape = value => String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
const css = styles => Object.entries(styles).filter(([, value]) => value != null)
  .map(([key, value]) => `${key.replace(/[A-Z]/g, c => `-${c.toLowerCase()}`)}:${value}`).join(';')
const html = node => {
  if (node == null || typeof node === 'boolean') return ''
  if (Array.isArray(node)) return node.map(html).join('')
  if (typeof node !== 'object') return escape(node)
  const { type, props: p, children } = node
  const key = p.key ? ` data-key="${escape(p.key)}"` : ''
  const inner = html(children)
  if (type === 'Box') {
    const style = css({
      display: 'flex', flexDirection: p.flexDirection ?? 'row', flexGrow: p.flexGrow, flexShrink: p.flexShrink,
      alignItems: p.alignItems, justifyContent: p.justifyContent, width: size(p.width), minWidth: size(p.minWidth),
      columnGap: space(columnSteps, p.columnGap), rowGap: space(rowSteps, p.rowGap),
      paddingTop: space(rowSteps, p.paddingTop ?? p.paddingY), paddingBottom: space(rowSteps, p.paddingBottom ?? p.paddingY),
      paddingLeft: space(columnSteps, p.paddingLeft ?? p.paddingX), paddingRight: space(columnSteps, p.paddingRight ?? p.paddingX),
    })
    return `<div${key} style="${style}">${inner}</div>`
  }
  if (type === 'Text') {
    const truncate = p.wrap === 'truncate-end'
    const style = css({
      color: p.color ? `var(--${p.color})` : p.dimColor ? 'var(--muted)' : undefined,
      fontWeight: weights[p.weight], fontSize: sizes[p.size], fontVariantNumeric: p.tabular ? 'tabular-nums' : undefined,
      whiteSpace: truncate ? 'nowrap' : undefined, overflow: truncate ? 'hidden' : undefined,
      textOverflow: truncate ? 'ellipsis' : undefined, minWidth: truncate ? '0' : undefined,
    })
    return `<span${key} style="${style}">${inner}</span>`
  }
  if (type === 'Button') return `<button${key} class="${p.dimColor ? 'dim' : ''}">${p.label ? escape(p.label) : inner}</button>`
  if (type === 'Svg') return `<span class="meter" role="img" aria-label="${escape(p.alt)}">${p.source}</span>`
  return inner
}
const styles = `
:root{--surface:#252525;--canvas:#191919;--text:#f2f2f2;--muted:#b3b3b3;--warning:#eca82e;--error:#f57672}
*{box-sizing:border-box}body{margin:0;background:var(--canvas);color:var(--text);font:14px/1.45 "Segoe UI",system-ui,sans-serif}
.frame{background:var(--surface);border-radius:11px;padding:${PAD_TOP}px ${PAD}px ${PAD_BOTTOM}px}.meter{display:inline-flex;flex:none}
button{font:inherit;color:inherit;white-space:nowrap;cursor:pointer;background:#454545;border:0;border-radius:8px;min-height:28px;padding:3px 10px}
button.dim{color:var(--muted)}button:hover{background:#565656;color:var(--text)}
button:focus-visible{outline:2px solid #5b8fd9;outline-offset:1px}
`
const page = (name, body) => writeFileSync(join(out, `${name}.html`),
  `<!doctype html><html lang="en"><meta charset="utf-8"><title>${escape(name)}</title><style>${styles}</style><body>${body}</body></html>`)
const frame = async (width, styles = '') => {
  const bodyColumns = Math.floor((width / SCALE - PAD * 2) / CELL)
  const tree = await call('AbovePrompt', { props: { bodyColumns, hasSurvey: false, isWorking: false } })
  return `<div class="frame" style="width:${width / SCALE}px;${styles}">${html(tree)}</div>`
}

for (const [mode, state] of [['loaded', filled], ['loading', { ...filled, limits: null, turn: null }]]) {
  await populate(state)
  for (const width of [320, 400, 700, 1000, 1400]) page(`${mode}-${width}`, await frame(width))
}
await populate({ ...filled, context: { tokens: 1_000_000, window: 1_000_000 }, full: true })
page('full-meters', await frame(1000))
await populate(null)
page('first-render', await frame(1000))
// live-0.2.66.png: a 975 x 195 crop with the 960 px card at (13, 6).
for (const [mode, state] of [['loaded', live], ['loading', { ...live, limits: null, turn: null }]]) {
  await populate(state)
  page(`live-${mode}`, `<div class="matched" style="width:${975 / SCALE}px;height:${195 / SCALE}px;padding:${6 / SCALE}px 0 0 ${13 / SCALE}px">${await frame(960)}</div>`)
}
