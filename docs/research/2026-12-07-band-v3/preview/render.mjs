// Render the mod's actual hooks against fixtures. The calibration is in ../README.md.
import { mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import * as fx from '../../2026-12-07-panel-v2/preview/fixtures.mjs'

const root = resolve(import.meta.dirname, '../../../..')
const build = join(root, 'work/band-v3/js')
const out = join(root, 'work/band-v3/html')
mkdirSync(out, { recursive: true })
writeFileSync(join(build, 'claude-code.js'), readFileSync(new URL('../../2026-12-07-panel-v2/preview/shim.mjs', import.meta.url)))
for (const name of readdirSync(build).filter(name => name.endsWith('.js') && name !== 'claude-code.js')) {
  const file = join(build, name)
  writeFileSync(file, readFileSync(file, 'utf8')
    .replace(/from 'claude-code'/g, "from './claude-code.js'")
    .replace(/from '\.\/(data|views)'/g, "from './$1.js'"))
}
const upstreamFile = join(build, 'upstream/register.js')
writeFileSync(upstreamFile, readFileSync(upstreamFile, 'utf8').replace(/from 'claude-code'/g, "from '../claude-code.js'"))

globalThis.h = (tag, props, ...children) => {
  const flat = children.flat(Infinity).filter(child => child != null && typeof child !== 'boolean')
  return typeof tag === 'function' ? tag({ ...props, children: flat }) : { type: tag, props: props ?? {}, children: flat }
}
globalThis.Fragment = ({ children }) => children
const { store } = await import(pathToFileURL(join(build, 'claude-code.js')).href)
const { register } = await import(pathToFileURL(join(build, 'register.js')).href)
const { register: registerUpstream } = await import(pathToFileURL(upstreamFile).href)

const bind = registerHooks => {
  const handlers = new Map()
  registerHooks((event, ...args) => {
    handlers.set(args[0]?.component ?? event, args.at(-1))
    return { catch() {} }
  }, { desktop_status: true })
  return (event, e) => handlers.get(event)($, { surface: 'desktop', ...e }, async () => null)
}
const call = bind(register)
const callUpstream = bind(registerUpstream)
const element = type => ({ children, ...props }) => ({ type, props, children })
const ui = Object.fromEntries(['Box', 'Text', 'Svg', 'Button'].map(type => [type, element(type)]))

const appLimits = [
  { kind: 'five_hour', percentUsed: 84, resetsAt: new Date(fx.NOW + 7_200_000).toISOString() },
  { kind: 'seven_day', percentUsed: 33, resetsAt: new Date(fx.NOW + 3 * 86_400_000).toISOString() },
]
let comparison = false
let agentsCase = false
let openPane = null
const continuedJob = {
  ...fx.jobs[0],
  job_id: '20261207-145800-continued',
  title: 'Make the csa status band use the full width, and move the cost breakdown into a side pane',
  heartbeat: 'Codex: messaging the manager',
}
const processData = argv => {
  if (argv[0] === 'git') return argv[1] === 'status' ? '# branch.head band-v3\n# branch.ab +2 -0' : '.git\n.git'
  if (argv[1] === 'jobs') return JSON.stringify({ jobs: comparison ? [] : agentsCase ? [continuedJob] : fx.jobs })
  if (argv[1] === 'peek') return JSON.stringify({
    job_id: continuedJob.job_id, model: continuedJob.model, state: continuedJob.state,
    now: continuedJob.heartbeat, tool_calls: [],
  })
  return JSON.stringify(fx.usage)
}
const $ = {
  ui: {
    resolve: () => ui,
    panes: async () => openPane ? [{ ...openPane, isShown: true }] : [],
    open: async pane => { openPane = pane; return { isPlaced: true } },
    notify: async () => ({ isSent: true }),
  },
  clock: { now: async () => fx.NOW, every() {}, after() {} },
  session: {
    id: async () => fx.SESSION_ID,
    cwd: async () => fx.CWD.replaceAll('\\', '/'),
    surfaces: async () => ['desktop'],
    turns: async () => 6,
    usage: async () => ({
      startedAt: fx.NOW - 38 * 60_000,
      context: { tokens: 284_000, window: 400_000 },
      cost: { usd: comparison ? 2.5 : 6 },
      rateLimits: appLimits,
    }),
  },
  agent: { list: async () => comparison || agentsCase ? [] : fx.native },
  process: { run: async argv => ({ exitCode: 0, stdout: processData(argv) }) },
}
const populate = async (send = call) => {
  store.clear()
  await send('session.attach', { clientId: 'preview' })
  await send('turn.complete', {
    turnId: 'preview-turn',
    durationMs: 222_000,
    usage: { model: 'claude-opus-5-5', input_tokens: 100, cache_read_input_tokens: 9900, cache_creation_input_tokens: 0 },
  })
  store.set('lastTurn', { ...store.get('lastTurn'), at: fx.NOW - 2 * 60_000 })
}

const SCALE = 1.25
const CELL = 10
const GUTTER = 3.2
const bandAt = (width, send = call) => send('AbovePrompt', {
  props: { bodyColumns: Math.floor((width / SCALE - 2 * GUTTER) / CELL), hasSurvey: false, isWorking: comparison },
})
const find = (node, key) => {
  if (!node || typeof node !== 'object') return undefined
  if (Array.isArray(node)) return node.map(child => find(child, key)).find(Boolean)
  return node.props.key === key ? node : find(node.children, key)
}

const STEP = { xs: 6, sm: 12, md: 12, lg: 20, xl: 28 }
const space = value => value == null ? undefined : typeof value === 'string' ? `${STEP[value]}px` : `${value * CELL}px`
const size = value => typeof value === 'number' ? `${value * CELL}px` : value
const escape = text => String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
const css = styles => Object.entries(styles).filter(([, value]) => value != null)
  .map(([key, value]) => `${key.replace(/[A-Z]/g, c => `-${c.toLowerCase()}`)}:${value}`).join(';')

const html = node => {
  if (node == null || typeof node === 'boolean') return ''
  if (Array.isArray(node)) return node.map(html).join('')
  if (typeof node !== 'object') return escape(node)
  const { type, props: p, children } = node
  const inner = html(children)
  const key = p.key ? ` data-key="${escape(p.key)}"` : ''
  if (type === 'Box') {
    const style = css({
      display: 'flex', flexDirection: p.flexDirection ?? 'row', flexWrap: p.flexWrap, flexShrink: p.flexShrink, flexGrow: p.flexGrow,
      alignItems: p.alignItems, justifyContent: p.justifyContent, columnGap: space(p.columnGap), rowGap: space(p.rowGap),
      width: size(p.width), paddingLeft: space(p.paddingLeft), marginLeft: space(p.marginLeft), minWidth: size(p.minWidth ?? 0),
    })
    return `<div${key} style="${style}">${inner}</div>`
  }
  if (type === 'Text') {
    const truncate = !!p.wrap && p.wrap !== 'wrap'
    const style = css({
      color: p.color ? `var(--${p.color})` : p.dimColor ? 'var(--dim)' : undefined,
      fontWeight: { semibold: 600, medium: 500 }[p.weight], fontSize: { footnote: '12px', heading: '18px' }[p.size],
      fontVariantNumeric: p.tabular ? 'tabular-nums' : undefined,
      overflow: truncate || p.maxLines ? 'hidden' : undefined, whiteSpace: truncate ? 'nowrap' : 'pre-wrap',
      textOverflow: truncate ? 'ellipsis' : undefined, display: p.maxLines ? '-webkit-box' : undefined,
      WebkitBoxOrient: p.maxLines ? 'vertical' : undefined, WebkitLineClamp: p.maxLines,
    })
    return `<span${key} style="${style}">${inner}</span>`
  }
  if (type === 'Button') {
    const classes = [p.dimColor && 'dim', p.plain && 'plain', p.variant === 'primary' && 'primary'].filter(Boolean).join(' ')
    return `<button${key} class="${classes}">${p.label ? escape(p.label) : inner}</button>`
  }
  if (type === 'Svg') return `<span class="meter" role="img" aria-label="${escape(p.alt)}">${p.source}</span>`
  return inner
}

const styles = `
:root{--surface:#252525;--text:#f2f2f2;--dim:#b3b3b3;--warning:#eca82e;--error:#f57672;--success:#7cbf7a;--subtle:#444}
*{box-sizing:border-box}body{margin:0;background:#1c1c1c;color:var(--text);font:14px/1.45 "Segoe UI",system-ui,sans-serif}
.frame{background:var(--surface)}.band{padding:6px ${GUTTER}px}.meter{display:inline-flex;flex:none}
button{font:inherit;color:inherit;white-space:nowrap;cursor:pointer;background:#454545;border:0;border-radius:8px;min-height:28px;padding:3px 10px}
button.dim{color:var(--dim)}button:hover{background:#565656;color:var(--text)}button:focus-visible{outline:2px solid #5b8fd9;outline-offset:1px}
button.primary{background:#5b5b5b}button.plain{text-align:left;white-space:normal}
.pane{padding:12px 16px 16px}.pane-header{padding:10px 16px;border-bottom:1px solid #3c3c3c;font-weight:600;background:#292929}
.prompt{margin-top:10px;padding:10px 12px;border:1px solid #454545;border-radius:10px;background:#2c2c2c;color:var(--dim)}
.comparison{display:grid;gap:12px;padding:12px}.comparison h2{color:var(--dim);font-size:12px;font-weight:600;margin:0 0 5px}
.comparison img{display:block;width:100%}
`
const page = (name, body) => writeFileSync(join(out, `${name}.html`),
  `<!doctype html><html lang="en"><meta charset="utf-8"><title>${escape(name)}</title><style>${styles}</style><body>${body}</body></html>`)
const frame = (width, tree, prompt = false) => `<div class="frame band" style="width:${width / SCALE}px">${html(tree)}${prompt ? '<div class="prompt">Reply to Claude…</div>' : ''}</div>`
const pane = width => call('Pane', {
  requestId: openPane.id, props: { bodyColumns: Math.floor(width / SCALE / CELL), placement: 'dock' },
})
const panePage = (name, width, tree) => page(name,
  `<div class="frame" style="width:${width / SCALE}px"><div class="pane-header">${escape(openPane.title)}</div><div class="pane">${html(tree)}</div></div>`)

await populate()
for (const width of [400, 435, 465, 483, 700, 1000, 1400, 2000]) {
  page(`band-${width}`, frame(width, await bandAt(width), true))
}
await find(await bandAt(1400), 'csa-cost').props.onPress()
if (openPane?.id !== 'csa-spend') throw new Error('The band did not open Spend')
panePage('spend', 480, await pane(480))

comparison = true
await populate()
const before = readFileSync(new URL('../screenshots/before-live.png', import.meta.url)).toString('base64')
page('before-after', `<div class="comparison" style="width:${691 / SCALE + 24}px">
  <div><h2>Before · Claude Desktop</h2><img alt="The live band and its expanded cost card" src="data:image/png;base64,${before}"></div>
  <div><h2>After · Same 691 px at 125%</h2>${frame(691, await bandAt(691))}</div>
</div>`)

comparison = false
await populate(callUpstream)
for (const width of [700, 1000, 1400]) {
  page(`original-${width}`, frame(width, await bandAt(width, callUpstream), true))
}

agentsCase = true
openPane = null
await populate()
await find(await bandAt(700), 'csa-agents').props.onPress()
if (openPane?.id !== 'csa-agents') throw new Error('The band did not open Agents')
const agents = await pane(582)
panePage('agents-continued', 582, agents)
await find(agents, `csa-open-job-${continuedJob.job_id}`).props.onPress()
const detail = await pane(582)
if (!find(detail, 'csa-back')) throw new Error('The job title did not open details')
panePage('agents-detail', 582, detail)
