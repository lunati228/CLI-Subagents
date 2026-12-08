// Times the This session / All switch and a row press through the mod's own hooks, with every
// csa call answered after a fixed delay (a measured `csa jobs --json` latency), on a real clock.
//
//   node measure-switch.mjs <compiled js folder> <csa delay ms> <all-first | all-during-session-poll | row-press>
//
// It prints one JSON line per scenario: how long the press itself took to return, and when a
// render first showed the result (All's rows, or the job's detail).
import { readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

import * as fx from './fixtures.mjs'

const [js, delayArg] = process.argv.slice(2)
const DELAY = Number(delayArg)
const root = resolve(import.meta.dirname, '../../../..')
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
globalThis.Fragment = ({ children }) => ({ type: 'Box', props: {}, children })

const run = async scenario => {
  const shim = await import(pathToFileURL(join(js, 'claude-code.js')).href)
  const { register } = await import(pathToFileURL(join(js, 'register.js')).href)
  const element = type => ({ children = [], ...props }) => ({ type, props, children: [children].flat(Infinity) })
  const ui = { Box: element('Box'), Text: element('Text'), Button: element('Button'), Svg: element('Svg') }
  const handlers = {}
  const on = (event, ...rest) => {
    ;(handlers[event] ??= []).push({ matcher: rest.length > 1 ? rest[0] : null, fn: rest.at(-1) })
    return { catch: () => undefined }
  }
  let pane = null
  const reads = []
  const feed = argv => argv[1] === 'peek' ? fx.peek : argv[1] === 'usage' ? { accounts: [], spend: [] }
    : { jobs: argv.includes('--session') ? fx.jobs : [...fx.jobs, ...fx.otherJobs] }
  const $ = {
    ui: {
      resolve: () => ui,
      panes: async () => (pane ? [{ id: pane, isPlaced: true, isShown: true }] : []),
      open: async ({ id }) => { pane = id; return { isPlaced: true } },
      view: async () => ({}), notify: async () => ({ isSent: true }), toast: () => undefined,
    },
    clock: { now: async () => fx.NOW + performance.now(), every: () => undefined, after: (ms, fn) => { setTimeout(fn, ms) } },
    session: {
      surfaces: async () => ['desktop'], id: async () => fx.SESSION_ID, cwd: async () => fx.CWD, turns: async () => 4,
      usage: async () => ({ startedAt: fx.NOW - 3_600_000, context: { tokens: 1, window: 2 }, cost: { usd: 1 }, rateLimits: [] }),
    },
    agent: { list: async () => [] },
    process: {
      run: argv => new Promise(done => {
        reads.push(argv.slice(1).join(' '))
        setTimeout(() => done({ exitCode: 0, stdout: JSON.stringify(feed(argv)), isStdoutTruncated: false }), DELAY)
      }),
    },
  }
  register(on, { desktop_status: true })
  const call = async (event, e) => { for (const { fn } of handlers[event] ?? []) await fn($, e, async x => x) }
  const render = async component => {
    const [{ fn }] = handlers['ui.render'].filter(h => h.matcher?.component === component)
    return fn($, { surface: 'desktop', component, requestId: 'csa-agents', props: { bodyColumns: 110, hasSurvey: false, isWorking: false } }, async () => null)
  }
  const text = node => !node || typeof node !== 'object' ? String(node ?? '') : Array.isArray(node) ? node.map(text).join('')
    : (node.props?.label ?? '') + text(node.children)
  const find = (node, key) => {
    if (!node || typeof node !== 'object') return null
    if (Array.isArray(node)) return node.map(child => find(child, key)).find(Boolean) ?? null
    return node.props?.key === key && node.props.onPress ? node : find(node.children, key)
  }
  const settle = () => new Promise(done => setTimeout(done, DELAY * 3 + 50))
  // When a render first shows `done`: polled every 5 ms, as a redraw would pick the state up.
  const timed = async (start, press, done) => {
    const t0 = performance.now()
    let pressed = null
    const pressing = press().then(() => { pressed = performance.now() - t0 })
    let shown = null
    // The harness runs no 10 s poll: a result still missing after 15 s is reported as null.
    while (shown === null && performance.now() - t0 < 15_000) {
      if (done(text(await render('Pane')))) shown = performance.now() - t0
      else await new Promise(next => setTimeout(next, 5))
    }
    await pressing
    return { scenario, delayMs: DELAY, pressReturnsMs: Math.round(pressed), resultShownMs: shown === null ? null : Math.round(shown), csaCalls: reads.length - start }
  }

  await call('session.attach', { surface: 'desktop', clientId: 'measure' })
  await find(await render('AbovePrompt'), 'csa-agents').props.onPress()
  await settle()
  const all = body => /Finished( ·)? 6/.test(body)
  if (scenario === 'all-first') {
    const tree = await render('Pane')
    return timed(reads.length, () => find(tree, 'csa-scope-all').props.onPress(), all)
  }
  if (scenario === 'all-during-session-poll') {
    // A session read is in flight (the 10 s poll) when the person presses All.
    const tree = await render('Pane')
    pane = 'csa-agents'
    shim.store.set('sessionJobs', { at: 0, data: fx.jobs })
    const poll = handlers['session.attach'][0].fn($, { surface: 'desktop', clientId: 'poll' }, async x => x)
    await new Promise(next => setTimeout(next, 10))
    const result = await timed(reads.length, () => find(tree, 'csa-scope-all').props.onPress(), all)
    await poll
    return result
  }
  if (scenario === 'row-press') {
    return timed(reads.length, async () => find(await render('Pane'), `csa-open-job-${fx.OPUS_JOB}`).props.onPress(),
      body => body.includes('Final visual pass') && body.includes('‹ Agents'))
  }
  throw new Error(scenario)
}
// One scenario per process: the mod keeps its polling flags at module level.
console.log(JSON.stringify(await run(process.argv[4])))
