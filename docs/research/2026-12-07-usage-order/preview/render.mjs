// Render the shipped Usage view with the band-v3 preview's Desktop sizing and palette.
import { readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { NOW, usage } from '../../2026-12-07-panel-v2/preview/fixtures.mjs'

const root = resolve(import.meta.dirname, '../../../..')
const build = join(root, 'work/usage-order/js')
const out = join(root, 'work/usage-order/html')
for (const name of readdirSync(build).filter(name => name.endsWith('.js'))) {
  const file = join(build, name)
  writeFileSync(file, readFileSync(file, 'utf8').replace(/from '\.\/data'/g, "from './data.js'"))
}
globalThis.h = (tag, props, ...children) => {
  const flat = children.flat(Infinity).filter(child => child != null && typeof child !== 'boolean')
  return typeof tag === 'function' ? tag({ ...props, children: flat }) : { type: tag, props: props ?? {}, children: flat }
}
globalThis.Fragment = ({ children }) => children
const element = type => ({ children, ...props }) => ({ type, props, children })
const ui = Object.fromEntries(['Box', 'Text', 'Svg', 'Button'].map(type => [type, element(type)]))

const { usageView } = await import(pathToFileURL(join(build, 'data.js')).href)
const { usagePane } = await import(pathToFileURL(join(build, 'views.js')).href)
const seconds = NOW / 1000
const cliSeat = usage.accounts[0]
const reset = Date.parse('2026-12-10T12:59:00Z') / 1000
const fixture = {
  accounts: [
    { ...cliSeat, source: 'claude /usage', checked_at: seconds - 62, updated_at: seconds - 62, windows: [
      { name: '5h', group: null, left_percent: 100, resets_at: null },
      { name: 'week', group: null, left_percent: 0, resets_at: reset },
      { name: 'week', group: 'Fable', left_percent: 66, resets_at: reset },
    ] },
    ...usage.accounts.slice(1),
  ],
  spend: [
    { account: 'deepseek', source: 'openrouter', period: 'month', used_usd: 40, cap_usd: 50 },
    ...usage.spend,
  ],
}
const view = usageView(fixture, [
  { kind: 'five_hour', percent: 26, resetsAt: new Date(NOW + 7_200_000).toISOString() },
  { kind: 'seven_day', percent: 47, resetsAt: new Date(NOW + 62_400_000).toISOString() },
], NOW)

const CELL = 10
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
.frame{background:var(--surface)}.meter{display:inline-flex;flex:none}
button{font:inherit;color:inherit;white-space:nowrap;cursor:pointer;background:#454545;border:0;border-radius:8px;min-height:28px;padding:3px 10px}
button.dim{color:var(--dim)}button:hover{background:#565656;color:var(--text)}button:focus-visible{outline:2px solid #5b8fd9;outline-offset:1px}
button.primary{background:#5b5b5b}button.plain{text-align:left;white-space:normal}
.pane{padding:12px 16px 16px}.pane-header{padding:10px 16px;border-bottom:1px solid #3c3c3c;font-weight:600;background:#292929}
`

for (const isRefreshing of [false, true]) {
  const name = isRefreshing ? 'usage-refreshing-480' : 'usage-480'
  const tree = usagePane(ui, {
    ...view, csaState: 'ready', updated: 'updated 1m ago', isRefreshing, refreshFailed: false,
    session: { git: 'Branch usage-order \u00b7 worktree', lines: ['Context 162k / 400k tokens'] },
  }, () => {})
  const body = '<div class="frame" style="width:384px"><div class="pane-header">Usage</div>' +
    '<div class="pane">' + html(tree) + '</div></div>'
  writeFileSync(join(out, name + '.html'),
    '<!doctype html><html lang="en"><meta charset="utf-8"><title>' + name + '</title><style>' + styles +
    '</style><body>' + body + '</body></html>')
}
