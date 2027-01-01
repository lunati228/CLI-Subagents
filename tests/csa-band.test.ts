import { test, expect, mock } from 'claude-code/testing'
import type { Engine } from 'claude-code/testing'
import type { AgentInfo, On, SessionRateLimit } from 'claude-code'
import type { Job } from '../types'
import { fullUsage, job, now, peek, remoteJob } from './csa-panel-fixtures'

type World = {
  beneath?: string; agents: AgentInfo[]; weekly: number; appLimits?: SessionRateLimit[]; cwd?: string
  surfaces?: string[]
  isNotifySent: boolean; toasts: string[]; notes: string[]
  // How often the snapshot refresh read the agent list (once per refresh run).
  agentLists?: number
  helpers?: Job[]
  external?: Job[]
  legacyJobs?: boolean
  activeJob?: Job
  // How the next `csa jobs --session` read ends: past its timeout, or refused by a csa without the flag.
  sessionRead?: 'timeout' | 'unrecognized'
  // csa never answers: every read runs past its timeout.
  csaHangs?: boolean
  // `csa peek` fails from now on.
  peekFails?: boolean
  // The live feed's answer to `csa peek <job> --json --since <cursor>`; by default nothing new.
  feed?: (cursor: string, id: string) => object | 'unrecognized'
  // How the next control command (`csa pause|resume|cancel <id>`) ends; without it, it succeeds
  // and moves this session's job the way the real csa half will.
  control?: (verb: string, id: string) => { exitCode: number; stdout?: string; stderr?: string }
}

// The engine beneath the plugin: a desktop session in a clean repo, its agents and limits from `w`.
const world = (on: On, w: World, time = 1_000_000) => {
  const clock = mock.clock(on, { now: time })
  on('session.surfaces', () => ({ value: w.surfaces ?? ['desktop'] }) as never)
  on('session.cwd', () => ({ value: w.cwd ?? '/p/repo' }) as never)
  on('session.turns', () => ({ value: 3 }) as never)
  on('session.usage', () =>
    ({
      value: {
        startedAt: 0,
        context: { tokens: 50_000, window: 1_000_000 },
        cost: { usd: 1.5 },
        rateLimits: w.appLimits ?? [{ kind: 'seven_day', percentUsed: w.weekly, resetsAt: null }],
      },
    }) as never,
  )
  on('agent.list', () => { w.agentLists = (w.agentLists ?? 0) + 1; return { value: w.agents } as never })
  on('session.measure', (_$, e) => ({ changed: e.changed }))
  on('ui.notify', (_$, e) => {
    w.notes.push(e.text)
    return { value: w.isNotifySent ? { isSent: true, channel: 'terminal_bell' } : { isSent: false, reason: 'no-surface' } } as never
  })
  on('ui.toast', (_$, e) => {
    w.toasts.push(e.text)
    return { value: undefined } as never
  })
  let n = 0
  // A remote workflow agent has no local loop, so no agentId: spelled here by description 'remote'.
  on('agent.spawn', (_$, e) =>
    (e.description === 'remote' ? { model: 'claude-sonnet-5-5' } : { model: 'claude-sonnet-5-5', agentId: `w${++n}` }) as never,
  )
  on('turn.complete', (_$, e) => ({ text: e.answer }) as never)
  // Stand-in for the engine's drawing beneath the plugins (nothing, unless a test hooks above it).
  on('ui.render', { component: 'AbovePrompt' }, ($, e) => {
    const { Box, Text } = $.ui.resolve(e)
    return (w.beneath ? h(Box, { key: 'beneath' }, h(Text, {}, w.beneath)) : h(Box, { key: 'engine' })) as never
  })
  // Beneath the plugin, a model request that ran two web searches and the advisor.
  on('turn.step', async function* (_$, e) {
    const use = (name: string) => ({ id: name, name, input: {}, startedAt: 0, endedAt: 1 })
    return {
      turnId: e.turnId,
      index: e.index,
      answer: '',
      toolUses: [],
      serverToolUses: e.agentId ? [use('web_search')] : [use('web_search'), use('web_search'), use('advisor')],
      stopReason: 'end_turn',
      usage: null,
    } as never
  })
  return clock
}

const agent = (id: string, status: AgentInfo['status'], extra: Partial<AgentInfo> = {}): AgentInfo => ({
  id,
  description: `task ${id}`,
  type: 'general-purpose',
  status,
  kind: 'local_agent',
  taskStatus: status === 'idle' || status === 'waiting' ? 'running' : status,
  label: `task ${id}`,
  startTime: 0,
  cwd: '/p/repo',
  tokenCount: 0,
  tokenSamples: [],
  hasRow: true,
  ...extra,
})

const mountBand = ($: Engine, bodyColumns = 140) =>
  $.ui.mount({
    plugin: 'cli-subagents',
    surface: 'desktop',
    component: 'AbovePrompt',
    props: { hasSurvey: false, isWorking: false, bodyColumns } as never,
  })

const bandText = async ($: Engine) => {
  const band = await mountBand($)
  const items = [...await band.findAll({ type: 'Text' }), ...await band.findAll({ type: 'Button' })]
  const text = items.map(t => t.text ?? '').join('\n')
  await band.unmount()
  return text
}

const drainStep = async ($: Engine, turnId: string, agentId?: string) => {
  for await (const _ of $.turn.step({ turnId, index: 0, model: 'm', messageCount: 1, agentId } as never)) {
    // forwarded chunks; the result is what the plugin reads
  }
}

const completeTurn = ($: Engine, turnId: string, model?: string) =>
  $.turn.complete({
    answer: 'ok', durationMs: 4000, isAborted: false, turnId, reason: 'answer',
    usage: model && { model, input_tokens: 100, output_tokens: 30, cache_read_input_tokens: 9900, cache_creation_input_tokens: 0 },
  } as never)

const wf = (runId: string, agentIndex: number, description = 'd') =>
  ({ prompt: 'p', description, subagentType: 'general-purpose', workflow: { runId, agentIndex } }) as never

const agentAnswer = ($: Engine, agentId: string, extra: object = {}) =>
  $.turn.complete({ answer: 'ok', durationMs: 1, isAborted: false, turnId: `t-${agentId}`, agentId, reason: 'answer', ...extra } as never)

// As the engine does, `agent.list` here never names a workflow's agents: the run row is built
// from the spawns and the agents' own answers.
test('a workflow run shows each active agent in the pane and counts spawns and answers', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] }
  world(on, w)

  await $.agent.spawn(wf('wf_abc123', 1)) // w1
  await $.agent.spawn(wf('wf_abc123', 2)) // w2
  await $.agent.spawn(wf('wf_abc123', 3)) // w3
  await completeTurn($, 't0')
  expect(await bandText($)).toContain('3 subagents running')
  const rows = await viewText($, 'csa-agents')
  expect(rows).toContain('Workflow · 3 active')
  expect(rows).not.toContain('wf_abc123')
  // Each agent leads with its model in the accent, then its task.
  expect(rows.match(/Sonnet 5\.5  d/g)).toHaveLength(3)

  await agentAnswer($, 'w2')
  await agentAnswer($, 'w3', { isAborted: true, reason: 'aborted' })
  expect(await bandText($)).toContain('1 subagent running')
  const text = await viewText($, 'csa-agents')
  expect(text).toContain('Workflow · 1 active')
  expect(text).toContain('1/3 done · 1 failed')

  await agentAnswer($, 'w1')
  expect(await viewText($, 'csa-agents')).not.toContain('Workflow ·')

  // A later phase of the same run brings it back with the earlier counts kept.
  await $.agent.spawn(wf('wf_abc123', 4)) // w4
  await completeTurn($, 't1')
  expect(await viewText($, 'csa-agents')).toContain('2/4 done · 1 failed')
})

test('an ordinary subagent is never folded into a run, and its answer touches no run', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] }
  world(on, w)
  await $.agent.spawn(wf('wf_one', 1)) // w1
  await $.agent.spawn({ prompt: 'p', description: 'plain', subagentType: 'general-purpose' } as never) // w2
  w.agents = [agent('w2', 'running')]
  await agentAnswer($, 'w2')
  const text = await viewText($, 'csa-agents')
  expect(text).toContain('Task w2')
  expect(text).toContain('Workflow · 1 active')
  expect(text).toContain('0/1 done')
})

test('a refused or errored answer counts as failed', async ($, on) => {
  world(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  for (let i = 1; i <= 3; i++) await $.agent.spawn(wf('wf_bad', i)) // w1..w3
  await agentAnswer($, 'w1', { reason: 'refusal' })
  await agentAnswer($, 'w2', { reason: 'error' })
  expect(await viewText($, 'csa-agents')).toContain('0/3 done · 2 failed')
})

test('an answer that lands before its spawn is recorded still counts', async ($, on) => {
  world(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  // w1 answers first, then the spawn hook records it: the run never shows w1 as active.
  await agentAnswer($, 'w1')
  await $.agent.spawn(wf('wf_fast', 1)) // w1
  await $.agent.spawn(wf('wf_fast', 2)) // w2
  await completeTurn($, 't0')
  const text = await viewText($, 'csa-agents')
  expect(text).toContain('Workflow · 1 active')
  expect(text).toContain('1/2 done')
})

test('an agent out an hour with no answer stops counting, and a later spawn does not revive it', async ($, on) => {
  const clock = world(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await $.agent.spawn(wf('wf_stuck', 1)) // w1, never answers
  await completeTurn($, 't0')
  expect(await viewText($, 'csa-agents')).toContain('Workflow · 1 active')
  await clock.advance(61 * 60_000)
  await completeTurn($, 't1')
  expect(await viewText($, 'csa-agents')).not.toContain('Workflow ·')
  // A later phase of the same run: only the new agent is active.
  await $.agent.spawn(wf('wf_stuck', 2)) // w2
  await completeTurn($, 't2')
  expect(await viewText($, 'csa-agents')).toContain('Workflow · 1 active')
})

test('a workflow spawn with no local agentId (remote) adds no run', async ($, on) => {
  world(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await $.agent.spawn(wf('wf_remote', 1, 'remote'))
  await completeTurn($, 't0')
  expect(await viewText($, 'csa-agents')).not.toContain('Workflow ·')
})

test('only the newest 20 runs are kept', async ($, on) => {
  world(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  for (let i = 1; i <= 21; i++) await $.agent.spawn(wf(`wf_${i}`, 1, `Job ${i} in a workflow`))
  await completeTurn($, 't0')
  const text = await viewText($, 'csa-agents')
  expect(text).not.toContain('Job 1 in a workflow')
  expect(text).toContain('Job 2 in a workflow')
  expect(text).toContain('Job 21 in a workflow')
})

test('the band summarizes active agents and the pane shows every agent and state', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] }
  world(on, w)
  w.agents = [
    agent('a1', 'running'),
    agent('a2', 'waiting'),
    agent('a3', 'pending'),
    agent('t1', 'idle', { teammateId: 'rev@team' }),
    agent('a4', 'idle'),
    agent('a5', 'completed'),
  ]
  await completeTurn($, 't0')

  // An idle subagent waits on its own command or timer and counts; the idle teammate does not.
  const text = await bandText($)
  expect(text).toContain('4 subagents running')
  expect(text).not.toContain('Task a1')
  const mounted = await mountPane($, 'csa-agents')
  // Finished folds into one line until it is pressed, as the app's own task list does.
  expect(await paneText(mounted)).not.toContain('Task a5')
  await mounted.press({ key: 'csa-finished' })
  const pane = await paneText(mounted)
  for (const id of ['a1', 'a2', 'a3', 't1', 'a4', 'a5']) expect(pane).toContain(`Task ${id}`)
  for (const state of ['waiting', 'pending', 'idle', 'done']) expect(pane).toContain(state)
  expect(pane).toContain('Running 5')
  expect(pane).toContain('Finished 1')
})

test('the idle teammate remains listed when there are no active agents', async ($, on) => {
  const w: World = { agents: [agent('t1', 'idle', { teammateId: 'rev@team' })], weekly: 10, isNotifySent: false, toasts: [], notes: [] }
  world(on, w)
  await completeTurn($, 't0')
  expect(await bandText($)).toContain('No subagents running')
  expect(await viewText($, 'csa-agents')).toContain('Task t1')
})

test('server tools of the main loop are counted per turn', async ($, on) => {
  world(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })

  await drainStep($, 't1')
  await drainStep($, 't1')
  // A subagent's step does not count toward the main turn.
  await drainStep($, 't1', 'sub-1')
  await completeTurn($, 't1')
  const first = await viewText($, 'csa-quota')
  expect(first).toContain('web search ×4')
  expect(first).toContain('advisor ×2')
  expect(await bandText($)).not.toContain('web search')

  await drainStep($, 't2')
  await completeTurn($, 't2')
  const second = await viewText($, 'csa-quota')
  expect(second).toContain('web search ×2')
  expect(second).toContain('advisor ×1')

  // A turn with no server tools clears the item.
  await completeTurn($, 't3')
  expect(await viewText($, 'csa-quota')).not.toContain('web search')
})

test('a usage-limit warning goes out as a notification, the toast only when none was sent', async ($, on) => {
  const w: World = { agents: [], weekly: 96, isNotifySent: true, toasts: [], notes: [] }
  world(on, w)
  await completeTurn($, 't1')
  expect(w.notes).toEqual(['Weekly usage limit at 96%'])
  expect(w.toasts).toEqual([])
})

test('the toast stands in when no notification channel sent it', async ($, on) => {
  const w: World = { agents: [], weekly: 85, isNotifySent: false, toasts: [], notes: [] }
  world(on, w)
  await completeTurn($, 't1')
  expect(w.notes).toEqual(['Weekly usage limit at 85%'])
  expect(w.toasts).toEqual(['Weekly usage limit at 85%'])
  // Warned once per threshold: a later refresh at the same level stays quiet.
  await completeTurn($, 't2')
  expect(w.notes).toHaveLength(1)
})

test('the band keeps what the plugins beneath draw', async ($, on) => {
  const w: World = { beneath: 'BENEATH-MARKER', agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] }
  world(on, w)
  await completeTurn($, 't0')
  const text = await bandText($)
  expect(text).toContain('Context')
  expect(text).toContain('BENEATH-MARKER')
})

test('the combined band hides a duplicate upstream row when its own row is present', async ($, on) => {
  let visible: string[] = []
  on('ui.render', { component: 'AbovePromptList' }, (_$, e, next) => {
    visible = e.props.rows.map(row => row.plugin)
    return next(e)
  })
  const tree = { type: 'Text', props: {}, children: ['placeholder'] }
  const rows = ['desktop-statusline', 'notes', 'cli-subagents'].map(plugin => ({ plugin, tree }))
  const band = await $.ui.mount({
    surface: 'desktop', component: 'AbovePromptList', plugin: 'cli-subagents',
    props: { rows } as never,
  })
  expect(visible).toEqual(['notes', 'cli-subagents'])
  await band.redraw({ rows: rows.slice(0, 2) } as never)
  expect(visible).toEqual(['desktop-statusline', 'notes'])
  await band.unmount()
})

test('a narrow band keeps the context and 5-hour meters and cache status while secondary figures stay in Usage', async ($, on) => {
  const reset = new Date(7 * 86400_000).toISOString()
  const w: World = {
    agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [],
    appLimits: [{ kind: 'five_hour', percentUsed: 20, resetsAt: reset }, { kind: 'seven_day', percentUsed: 10, resetsAt: reset }],
  }
  const clock = world(on, w)
  await completeTurn($, 't0')
  await clock.advance(61 * 60_000)
  await $.session.measure({ context: { window: 1_000_000 }, rateLimits: [], changed: ['context'] })
  const band = await mountBand($, 55)
  const found = [...await band.findAll({ type: 'Text' }), ...await band.findAll({ type: 'Button' })].map(item => item.text ?? '')
  expect(found).toEqual(expect.arrayContaining(['Context', 'Cache', '5h', '20% used', 'Week', '10% used', 'Usage', 'cold', '· idle 1h 1m']))
  expect(await band.findAll({ type: 'Svg' })).toHaveLength(3)
  expect(await band.find({ text: '50k / 1M' })).toBeDefined()
  expect(found.join(' ')).not.toContain('3 prompts')
  const usage = await viewText($, 'csa-quota')
  expect(usage).toContain('Context 50k / 1M tokens')
  expect(usage).toContain('Last turn 4s')
})

test('a wide band groups context and session, quota windows, and cache and actions on three rows', async ($, on) => {
  const reset = new Date(2 * 3600_000).toISOString()
  const w: World = {
    agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [],
    appLimits: [{ kind: 'five_hour', percentUsed: 20, resetsAt: reset },
      { kind: 'seven_day', percentUsed: 10, resetsAt: new Date(7 * 86400_000).toISOString() }],
  }
  const clock = world(on, w)
  await completeTurn($, 't0', 'claude-opus-5-5')
  await clock.advance(4 * 60_000)
  await $.session.measure({ context: { window: 1_000_000 }, rateLimits: [], changed: ['context'] })
  const band = await mountBand($, 130)
  const found = [...await band.findAll({ type: 'Text' }), ...await band.findAll({ type: 'Button' })].map(item => item.text ?? '')
  expect(found).toEqual(expect.arrayContaining([
    'Context', '5%', '50k / 1M', 'Cache', '99% hit', '· turn 4s · idle 4m', '5h', '20% used', 'Week', '10% used',
    'No subagents running', 'Usage', '20m · 3 prompts', '$1.50',
  ]))
  expect((await band.find({ key: 'csa-band-context-row' }))?.text).toContain('20m · 3 prompts')
  expect((await band.find({ key: 'csa-band-quota-row' }))?.text).toContain('Week')
  expect((await band.find({ key: 'csa-band-activity-row' }))?.text).toContain('No subagents running')
  expect(await band.findAll({ type: 'Svg' })).toHaveLength(3)
  // The repeated unit is intentional. The meter and control labels are unique.
  for (const label of ['Context', '5h', 'Week', 'Cache', 'No subagents running', 'Usage']) {
    expect(found.filter(item => item === label)).toHaveLength(1)
  }
})

test('the band fits wider tracks and keeps full labels at every width', async ($, on) => {
  const clock = world(on, {
    agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [],
    appLimits: [{ kind: 'five_hour', percentUsed: 84, resetsAt: new Date(4 * 3_600_000).toISOString() },
      { kind: 'seven_day', percentUsed: 33 }],
  })
  await completeTurn($, 't0', 'claude-opus-5-5')
  await clock.advance(2 * 60_000)
  await $.session.measure({ context: { window: 1_000_000 }, rateLimits: [], changed: ['context'] })
  const optional = ['in 3h 41m', '3 prompts', 'turn 4s', 'idle 2m', '99% hit']
  for (const [columns, details] of [
    [148, optional], [104, optional], [72, optional.slice(1)], [61, optional.slice(2)],
    [55, optional.slice(3)], [42, ['99% hit']], [32, ['99% hit']],
  ] as const) {
    const band = await mountBand($, columns)
    const text = await paneText(band)
    expect(optional.filter(item => text.includes(item))).toEqual(details)
    for (const key of ['csa-band-context-row', 'csa-band-quota-row', 'csa-band-activity-row']) {
      expect(await band.find({ key })).toBeDefined()
    }
    const tracks = await band.findAll({ type: 'Svg' })
    expect(tracks).toHaveLength(3)
    expect(new Set(tracks.map(track => track.props.width)).size).toBe(1)
    if (columns >= 104) expect(Number(tracks[0]?.props.width)).toBeGreaterThan(96)
    for (const label of ['Context', '5h', 'Week']) {
      const item = await band.find({ type: 'Text', text: label })
      expect(item).toBeDefined()
      expect(item?.props.wrap).toBeUndefined()
    }
    expect(text).toContain(columns < 54 ? '50k/1M' : '50k / 1M')
    expect(text).toContain(columns >= 54 ? '84% used' : '84%')
    expect(text).toContain(columns >= 54 ? '33% used' : '33%')
    expect(await band.find({ key: 'csa-agents' })).toBeDefined()
    expect(await band.find({ key: 'csa-quota' })).toBeDefined()
    expect(await band.find({ key: 'csa-cost', text: '$1.50' })).toBeDefined()
    await band.unmount()
  }
})

test('the first render and a snapshot without limits keep all three rows and reserve cache space', async ($, on) => {
  const w: World = { agents: [], weekly: 0, appLimits: [], isNotifySent: false, toasts: [], notes: [] }
  world(on, w)
  const expectPlaceholders = async (count: number) => {
    const band = await mountBand($, 100)
    expect(await band.find({ key: 'csa-band-context-row' })).toBeDefined()
    expect(await band.find({ key: 'csa-band-quota-row' })).toBeDefined()
    expect(await band.find({ key: 'csa-band-activity-row' })).toBeDefined()
    expect(await band.findAll({ type: 'Svg' })).toHaveLength(3)
    expect((await band.findAll({ type: 'Text', text: '…' })).length).toBe(count)
    expect((await band.find({ key: 'csa-band-cache' }))?.text).toMatch(/Cache.*—/)
    for (const key of ['csa-cost', 'csa-agents', 'csa-quota']) expect(await band.find({ key })).toBeDefined()
    await band.unmount()
  }
  await expectPlaceholders(3)
  await $.session.measure({ context: { window: 1_000_000 }, rateLimits: [], changed: ['context'] })
  await expectPlaceholders(2)
})

test('the Agents button highlights only the running count and mutes the zero state', async ($, on) => {
  const w: World = {
    agents: [agent('first', 'running'), agent('second', 'running')],
    weekly: 0, isNotifySent: false, toasts: [], notes: [],
  }
  world(on, w)
  await completeTurn($, 't0')
  const active = await mountBand($, 100)
  expect(await active.find({ key: 'csa-agents', text: '2 subagents running' })).toBeDefined()
  expect((await active.find({ type: 'Text', text: '2' }))?.props).toMatchObject({
    color: 'warning', weight: 'bold', tabular: true,
  })
  await active.unmount()
  w.agents = []
  await completeTurn($, 't1')
  const idle = await mountBand($, 100)
  expect((await idle.find({ key: 'csa-agents', text: 'No subagents running' }))?.props.dimColor).toBe(true)
  expect(await idle.find({ type: 'Text', text: '2' })).toBeUndefined()
  await idle.unmount()
})

const panelWorld = (on: On, w: World, failure?: 'all' | 'peek', usageAt = now,
  manualUsage?: () => Promise<{ exitCode: number; stdout: string }>, mainViewFailure?: 'deny' | 'throw') => {
  const clock = world(on, w, now * 1000)
  const calls: string[] = []
  const viewed: string[] = []
  const focused: string[] = []
  const mainViews: Record<string, unknown>[] = []
  const sequence: string[] = []
  let pane: string | null = null
  on('session.id', () => ({ value: 'desktop-session' }) as never)
  on('session.attach', (_$, e) => ({ clientId: e.clientId }) as never)
  on('ui.open', (_$, e) => {
    if (e.focus) focused.push(e.id)
    sequence.push(`open:${e.id}`)
    pane = e.id
    return { value: { isPlaced: true } } as never
  })
  on('ui.panes', () => ({ value: pane ? [{ id: pane, isPlaced: true, isShown: true }] : [] }) as never)
  on('ui.view', (_$, e) => {
    if (e.agentId) viewed.push(e.agentId)
    else {
      mainViews.push({ ...e })
      sequence.push('view:{}')
      if (mainViewFailure === 'throw') throw new Error('main view unavailable')
      if (mainViewFailure === 'deny') return { value: { deny: 'main view unavailable' } } as never
    }
    return { value: e.agentId === 'gone' ? { deny: 'no agent holds the id' } : {} } as never
  })
  const markers: string[] = []
  on('process.run', async (_$, { argv, init }) => {
    if (init?.env?.CLI_SUBAGENTS_DESKTOP_POLL === '1') markers.push(argv.join(' '))
    calls.push(argv.join(' '))
    if (w.csaHangs && argv[0] === 'csa') return new Promise(() => undefined) as never
    if (argv.includes('--include-remote') && w.legacyJobs) {
      return { value: { exitCode: 2, stdout: '', stderr: 'csa: error: unrecognized arguments: --include-remote' } } as never
    }
    if (argv.includes('--session') && w.sessionRead === 'timeout') throw new Error('csa jobs ran past its timeout')
    if (argv.includes('--session') && w.sessionRead === 'unrecognized') {
      return { value: { exitCode: 2, stdout: '', stderr: 'csa: error: unrecognized arguments: --session desktop-session\n' } } as never
    }
    if (argv[1] === 'usage' && argv.includes('--refresh') && manualUsage) return { value: await manualUsage() } as never
    let jobs: Job[] = [
      { ...(w.activeJob ?? job), session_id: 'desktop-session' },
      { ...job, job_id: 'other', title: 'Other session job', session_id: 'other-session' },
    ]
    if (argv.includes('--include-remote') || argv[1] === 'peek') jobs.push(...(w.external ?? []))
    const session = argv.indexOf('--session')
    if (argv.includes('--all')) {
      jobs.push({ ...job, job_id: 'done', title: 'Finished job', state: 'done', session_id: 'other-session' })
      if (session !== -1) jobs.push({ ...job, job_id: 'mine-done', title: 'My finished job', state: 'done', outcome: 'success', duration_seconds: 600,
        session_id: 'desktop-session', cost: { usd: 2.25, kind: 'api_estimate' } }, ...(w.helpers ?? []))
    }
    if (session !== -1) jobs = jobs.filter(row => row.chain_context || row.session_id === argv[session + 1] ||
      row.parent_job && jobs.some(parent => parent.job_id === row.parent_job && parent.session_id === argv[session + 1]))
    const since = argv.indexOf('--since')
    if (argv[1] === 'peek' && since !== -1) {
      const state = [...jobs, ...(w.helpers ?? [])].find(row => row.job_id === argv[2])?.state ?? 'done'
      const answer = w.feed?.(argv[since + 1]!, argv[2]!) ?? { job_id: argv[2], cursor: `${argv[since + 1]}+`, reset: false,
        running: ['queued', 'running', 'waiting'].includes(state), state, heartbeat: null, items: [], skipped: 0, open_questions: [] }
      if (answer === 'unrecognized') return { value: { exitCode: 2, stdout: '', stderr: 'csa: error: unrecognized arguments: --since 0\n' } } as never
      return { value: { exitCode: 0, stdout: JSON.stringify(answer) } } as never
    }
    if (argv[1] === 'pause' || argv[1] === 'resume' || argv[1] === 'cancel') {
      const answer = w.control?.(argv[1], argv[2]!)
      if (answer) return { value: { exitCode: answer.exitCode, stdout: answer.stdout ?? '', stderr: answer.stderr ?? '' } } as never
      const current = w.activeJob ?? job
      w.activeJob = argv[1] === 'pause' ? { ...current, state: 'paused', outcome: 'paused' }
        : argv[1] === 'cancel' ? { ...current, state: 'cancelled', outcome: 'cancelled' }
        : { ...current, state: 'running', outcome: null }
      return { value: { exitCode: 0, stdout: '', stderr: '' } } as never
    }
    // A peek answers for the job it names, in that job's state and outcome.
    const peekRow = [...jobs, ...(w.helpers ?? [])].find(row => row.job_id === argv[2])
    const peeked = peekRow?.read_only
      ? { ...peekRow, thread_id: '123456789abc', tool_calls: [], now: peekRow.heartbeat }
      : argv[1] === 'peek'
      ? { ...peek, job_id: argv[2], state: peekRow?.state ?? 'done', outcome: peekRow?.outcome ?? null }
      : peek
    const data = argv[1] === 'jobs' ? { generated_at: now, jobs } : argv[1] === 'peek' ? peeked : { ...fullUsage, generated_at: usageAt }
    const failed = failure === 'all' || ((failure === 'peek' || w.peekFails) && argv[1] === 'peek')
    return { value: { exitCode: failed ? 1 : 0, stdout: JSON.stringify(data) } } as never
  })
  return { calls, markers, clock, viewed, focused, mainViews, sequence, opened: () => pane, hidePane: () => { pane = null } }
}

// The attach starts the csa reads on the clock's next tick: given the clock, they have run.
const attachDesktop = async ($: Engine, clock?: { advance: (ms: number) => Promise<unknown> }) => {
  await $.session.attach({ surface: 'desktop', clientId: 'desktop-test' } as never)
  await clock?.advance(1)
}

const mountPane = ($: Engine, requestId: string) => $.ui.mount({
  plugin: 'cli-subagents', surface: 'desktop', component: 'Pane', requestId,
  props: { bodyColumns: 44, title: requestId, isFocused: true, placement: 'dock' } as never,
})

const paneText = async (pane: Pick<Awaited<ReturnType<typeof mountPane>>, 'findAll'>) =>
  [...await pane.findAll({ type: 'Text' }), ...await pane.findAll({ type: 'Button' })].map(t => t.text ?? '').join('\n')

const viewText = async ($: Engine, id: string) => {
  const pane = await mountPane($, id)
  const text = await paneText(pane)
  await pane.unmount()
  return text
}

const jobCalls = (calls: string[]) => calls.filter(call => call.startsWith('csa jobs') || call.startsWith('csa peek'))

test('only a scoped desktop jobs poll reports the current seat', async ($, on) => {
  const { markers, clock } = panelWorld(on, {
    agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [],
  })
  await attachDesktop($, clock)
  expect(markers).toEqual(['csa jobs --json --all --include-remote --session desktop-session'])
})

test('pressing the total opens Spend with this session’s jobs and helper costs', async ($, on) => {
  const { opened, clock } = panelWorld(on, {
    agents: [agent('native', 'completed', { model: 'claude-haiku-5-5', cost: { usd: 0.25 } })],
    weekly: 10, isNotifySent: false, toasts: [], notes: [],
    helpers: [
      { ...job, job_id: 'prior-run', chain_context: true, model: 'gpt-6.2-sol', state: 'done',
        session_id: 'other-session', cost: { usd: 1.0, kind: 'billed' } },
      { ...job, job_id: 'helper', parent_job: 'mine-done', model: 'gpt-6.2-sol', state: 'done',
        session_id: null, cost: { usd: 0.75, kind: 'billed' } },
      { ...job, job_id: 'paid-helper', parent_job: 'mine-done', model: 'claude-haiku-5-5', state: 'done',
        session_id: null, cost: { usd: 0.41, kind: 'billed' } },
      ...['missing-a', 'missing-b'].map(id => ({
        ...job, job_id: id, parent_job: 'mine-done', model: 'gpt-6.2-sol', state: 'done', session_id: null, cost: null,
      })),
    ],
  })
  await attachDesktop($, clock)
  await completeTurn($, 't0', 'claude-opus-5-5')
  const band = await mountBand($)
  expect(await band.find({ key: 'csa-cost', text: '$4.91' })).toBeDefined()
  await band.press({ key: 'csa-cost' })
  expect(opened()).toBe('csa-spend')
  expect(await band.find({ text: 'This chat, all models' })).toBeUndefined()
  const pane = await mountPane($, 'csa-spend')
  const text = await paneText(pane)
  expect(text).toContain('$4.91')
  expect(text).toContain('Opus 5.5\n$1.25 API estimate')
  expect(text).toContain('Haiku 5.5\n$0.41 billed + $0.25 API estimate')
  expect((await pane.find({ key: 'cost-Sol 6.2' }))?.text).toContain('2 csa jobs without cost data')
  expect(text).toContain('Sol 6.2\n$0.75 billed\n2 csa jobs without cost data')
  expect(text).not.toContain('—')
  expect(text).toContain('Subscription use is included.')
  await pane.unmount()
  await completeTurn($, 't1', 'claude-sonnet-5-5')
  await completeTurn($, 't2')
  expect(await viewText($, 'csa-spend')).toContain('Main conversation\n$1.25 API estimate')
})

test('the band counts csa jobs of this session and opens the agents pane with running and finished sections', async ($, on) => {
  const agents = [agent('live', 'running', { model: 'native-model', startTime: now * 1000 - 1_000_000 }), agent('finished', 'completed')]
  const { calls, clock } = panelWorld(on, { agents, weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await attachDesktop($, clock)
  const band = await mountBand($)
  expect(await band.find({ key: 'csa-agents', text: '2 subagents running' })).toBeDefined()
  // The session's cost plus its jobs' figures.
  expect(await band.find({ key: 'csa-cost', text: '$3.75' })).toBeDefined()
  expect(await band.find({ text: job.heartbeat })).toBeUndefined()
  const allReads = () => calls.filter(call => call === 'csa jobs --json --all --include-remote').length
  const sessionReads = () => calls.filter(call => call === 'csa jobs --json --all --include-remote --session desktop-session').length
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await pane.press({ key: 'csa-finished' })
  const text = await paneText(pane)
  expect(text).toContain('Running 2')
  expect(text).toContain('native-model  Task live')
  expect(text).toContain('subagent')
  expect(text).toContain('16m')
  expect(text).toContain('Task finished')
  expect(text).toContain('Finished 2')
  expect(text).toContain('My finished job')
  expect(text).toContain('DeepSeek V4.1 Flash (free) max  Fix the date parser')
  expect(text).toContain('OpenCode (free)')
  expect(text).toContain(job.heartbeat)
  expect(text).not.toContain('Other session job')
  // Opening the pane reads every session's jobs once, in the background, so All is ready.
  expect(allReads()).toBe(0)
  expect(sessionReads()).toBeGreaterThan(0)
  await clock.advance(1)
  expect(allReads()).toBe(1)
  // The switch draws the kept list at once and reads nothing while the press runs.
  await pane.press({ key: 'csa-scope-all' })
  expect(allReads()).toBe(1)
  expect(await paneText(pane)).toContain('Other session job')
  expect(await paneText(pane)).toContain('Finished job')
  await clock.advance(10_000)
  expect(allReads()).toBe(2)
  await pane.press({ key: 'csa-scope-session' })
  expect(await paneText(pane)).not.toContain('Other session job')
  expect(await paneText(pane)).not.toContain('Finished job\n')
  const sessionBefore = sessionReads()
  await clock.advance(10_000)
  expect(allReads()).toBe(2)
  expect(sessionReads()).toBeGreaterThan(sessionBefore)
})

test('session scope counts active remote workers, keeps stale jobs separate and opens view-only details', async ($, on) => {
  const local = { ...job, backend: 'local' as const }
  const cloud = { ...remoteJob, job_id: `cloud-${job.job_id}`, backend: 'cloud' as const, state: 'stale', title: 'Cloud review' }
  const away = { ...remoteJob, job_id: `ssh-${job.job_id}`, backend: 'ssh' as const, title: 'Other review', session_id: 'other' }
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], activeJob: local, external: [remoteJob, cloud, away] }
  const { calls, clock } = panelWorld(on, w)
  await attachDesktop($, clock)
  const band = await mountBand($)
  expect((await band.find({ key: 'csa-agents' }))?.text).toBe('2 subagents running · 1 unknown')
  await clock.advance(10_000)
  expect(calls.filter(call => call.includes('--include-remote --session'))).toHaveLength(2)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await clock.advance(1)
  const text = await paneText(pane)
  expect(text).toContain('Running 2')
  expect(text).toContain('Local · OpenCode')
  expect(text).toContain('PC bridge · Codex (primary)')
  expect(text).toContain('Status unknown 1')
  expect(text).toContain('Codex Cloud')
  expect(text).not.toContain('Other review')
  await pane.press({ key: 'csa-scope-all' })
  expect(await paneText(pane)).toContain('Running 4')
  expect(await paneText(pane)).toContain('SSH')
  await pane.press({ key: 'csa-scope-session' })
  for (const [row, location] of [[remoteJob, 'PC bridge'], [cloud, 'Codex Cloud']] as const) {
    await pane.press({ key: `csa-open-job-${row.job_id}` })
    await clock.advance(2)
    const detail = await paneText(pane)
    expect(detail).toContain(`${location} · View only`)
    expect(detail).toContain(row.job_id)
    expect(detail.includes('Thread 123456789abc')).toBe(row.backend === 'bridge')
    expect(calls).toContain(`csa peek ${row.job_id} --json`)
    for (const label of ['Pause', 'Resume', 'Cancel', 'Recent tool calls']) expect(detail).not.toContain(label)
    await pane.press({ key: 'csa-back' })
  }
  w.external = [{ ...remoteJob, state: 'stale' }, cloud, away]
  await clock.advance(10_000)
  expect(w.toasts).toEqual([])
  expect(await paneText(pane)).toContain('Status unknown 2')
  w.external = [{ ...remoteJob, state: 'failed' }, cloud, away]
  await clock.advance(10_000)
  expect(w.toasts).toEqual(['Review the parser: failed'])
  await pane.press({ key: 'csa-finished' })
  await pane.press({ key: `csa-open-job-${remoteJob.job_id}` })
  await clock.advance(2)
  expect(await paneText(pane)).not.toContain('Resume')
  expect(await paneText(pane)).toContain('failed')
  await pane.unmount()
  await band.unmount()
})

test('an open remote detail follows pending, stale and recovered status until completion', async ($, on) => {
  const cloud = { ...remoteJob, job_id: `cloud-${job.job_id}`, backend: 'cloud' as const, state: 'waiting', heartbeat: 'Reservation pending' }
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], external: [cloud] }
  const { calls, clock } = panelWorld(on, w)
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await clock.advance(1)
  await pane.press({ key: `csa-open-job-${cloud.job_id}` })
  await clock.advance(1)
  expect(await paneText(pane)).not.toContain('waiting')
  expect(await pane.find({ type: 'Text', text: 'pending' })).toBeDefined()
  w.external = [{ ...cloud, state: 'stale', heartbeat: 'Check the original job' }]
  await clock.advance(10_000)
  expect(await paneText(pane)).toContain('Status unknown')
  const reads = () => calls.filter(call => call.startsWith(`csa peek ${cloud.job_id} `)).length
  const staleReads = reads()
  await clock.advance(9_999)
  expect(reads()).toBe(staleReads)
  w.external = [{ ...cloud, state: 'done', heartbeat: 'Ready for local review' }]
  await clock.advance(1)
  expect(reads()).toBe(staleReads + 1)
  const detail = await paneText(pane)
  expect(detail).toContain('Ready for local review')
  expect(detail).toContain('Codex Cloud · View only')
  for (const label of ['Status unknown', 'Reservation pending', 'Pause', 'Resume', 'Cancel']) expect(detail).not.toContain(label)
  await clock.advance(20_000)
  expect(reads()).toBe(staleReads + 1)
})

test('a remote detail opened stale retries failed reads, follows recovery and stops on back', async ($, on) => {
  const stale = { ...remoteJob, state: 'stale', heartbeat: 'Check the original job' }
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], external: [stale], peekFails: true }
  const { calls, clock } = panelWorld(on, w)
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await clock.advance(1)
  await pane.press({ key: `csa-open-job-${stale.job_id}` })
  await clock.advance(1)
  expect(await paneText(pane)).toContain('Job details unavailable')
  w.peekFails = false
  await clock.advance(10_000)
  expect(await paneText(pane)).toContain('Status unknown')
  w.peekFails = true
  await clock.advance(10_000)
  expect(await paneText(pane)).toContain("Couldn't refresh")
  w.peekFails = false
  w.external = [remoteJob]
  await clock.advance(10_000)
  const detail = await paneText(pane)
  expect(detail).toContain('Worker running')
  expect(detail).toContain('PC bridge · View only')
  expect(detail).not.toContain('Status unknown')
  expect(detail).not.toContain('Pause')
  await pane.press({ key: 'csa-back' })
  const peeks = () => calls.filter(call => call.startsWith(`csa peek ${stale.job_id} `)).length
  const before = peeks()
  await clock.advance(20_000)
  expect(peeks()).toBe(before)
})

test('an older CLI drops only --include-remote once and still scopes jobs by session', async ($, on) => {
  const { calls, clock } = panelWorld(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], legacyJobs: true })
  await attachDesktop($, clock)
  await clock.advance(60_000)
  const jobs = calls.filter(call => call.startsWith('csa jobs'))
  expect(jobs.filter(call => call.includes('--include-remote'))).toHaveLength(1)
  expect(jobs.filter(call => call === 'csa jobs --json --all --session desktop-session')).toHaveLength(2)
  expect(await viewText($, 'csa-agents')).not.toContain('Other session job')
})

// The live feed (`csa peek <job> --json --since <cursor>`): a running job's thinking, steps and messages.
const feedOf = (items: { kind: string; text: string }[], extra: object = {}) => (cursor: string, id: string) => ({
  job_id: id, cursor: `${cursor}+`, reset: false, running: true, state: 'running', heartbeat: 'DeepSeek: thinking',
  items: cursor === '0' ? items : [], skipped: 0, open_questions: [], ...extra,
})
const liveCalls = (calls: string[]) => calls.filter(call => call.includes('--since'))

// Opens the Agents pane and the running job's details; the peek and the first live read have run.
const openLiveJob = async ($: Engine, clock: { advance: (ms: number) => Promise<unknown> }) => {
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await clock.advance(1)
  await pane.press({ key: `csa-open-job-${job.job_id}` })
  await clock.advance(1)
  await clock.advance(1)
  return { band, pane }
}

test('an open running job reads its live feed every 2.5 seconds and shows the newest first, thinking apart from steps', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], feed: feedOf([
    { kind: 'thinking', text: 'The parser drops the timezone.' },
    { kind: 'step', text: '$ pytest -q\n  exit 1' },
    { kind: 'message', text: 'Two tests fail; fixing the parser next.' },
  ]) }
  const { calls, clock } = panelWorld(on, w)
  await attachDesktop($, clock)
  const { pane } = await openLiveJob($, clock)
  expect(liveCalls(calls)).toEqual([`csa peek ${job.job_id} --json --since 0`])
  const text = await paneText(pane)
  expect(text).toContain('DeepSeek: thinking')
  expect(text).toContain('Activity · newest first')
  // Newest first: the message, the step (its exit on the same line), then the thinking.
  const order = ['Two tests fail', '$ pytest -q · exit 1', 'The parser drops the timezone.'].map(part => text.indexOf(part))
  expect(order.every(at => at !== -1)).toBe(true)
  expect([...order].sort((a, b) => a - b)).toEqual(order)
  expect(text).not.toContain('Recent tool calls')
  // Thinking is italic and muted; a message is neither.
  const thought = await pane.find({ type: 'Text', text: 'The parser drops the timezone.' })
  expect(thought?.props).toMatchObject({ italic: true, dimColor: true })
  const said = await pane.find({ type: 'Text', text: 'Two tests fail; fixing the parser next.' })
  expect(said?.props.italic).toBe(undefined)
  // Each read passes the last cursor back.
  await clock.advance(2500)
  await clock.advance(2500)
  expect(liveCalls(calls)).toEqual([
    `csa peek ${job.job_id} --json --since 0`, `csa peek ${job.job_id} --json --since 0+`, `csa peek ${job.job_id} --json --since 0++`,
  ])
  // The job stops: that read is the last, and the details are read once more.
  w.feed = (cursor, id) => ({ ...feedOf([])(cursor, id), running: false, state: 'done', heartbeat: null,
    items: [{ kind: 'message', text: 'All fixed.' }] })
  const peeks = () => calls.filter(call => call === `csa peek ${job.job_id} --json`).length
  const peeksBefore = peeks()
  await clock.advance(2500)
  await clock.advance(1)
  await clock.advance(10_000)
  expect(liveCalls(calls)).toHaveLength(4)
  expect(peeks()).toBe(peeksBefore + 1)
  expect(await paneText(pane)).toContain('All fixed.')
})

test('live reads stop when the view goes back or the pane closes, and a csa without the feed is asked once', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], feed: feedOf([{ kind: 'step', text: '$ ls' }]) }
  const { calls, clock, hidePane } = panelWorld(on, w)
  await attachDesktop($, clock)
  const { band, pane } = await openLiveJob($, clock)
  await clock.advance(2500)
  expect(liveCalls(calls)).toHaveLength(2)
  await pane.press({ key: 'csa-back' })
  await clock.advance(10_000)
  expect(liveCalls(calls)).toHaveLength(2)
  await pane.press({ key: `csa-open-job-${job.job_id}` })
  await clock.advance(1)
  await clock.advance(1)
  expect(liveCalls(calls)).toHaveLength(3)
  // The person closes the pane (the test engine has no close of its own: the pane leaves the list).
  hidePane()
  await clock.advance(10_000)
  expect(liveCalls(calls)).toHaveLength(3)
  await pane.unmount()
  // A csa older than the live feed refuses `--since`: the details stay, and no read repeats.
  w.feed = () => 'unrecognized'
  await band.press({ key: 'csa-agents' })
  const again = await mountPane($, 'csa-agents')
  await clock.advance(1)
  await again.press({ key: `csa-open-job-${job.job_id}` })
  await clock.advance(1)
  await clock.advance(1)
  await clock.advance(10_000)
  expect(liveCalls(calls)).toHaveLength(4)
  expect(await paneText(again)).toContain(peek.now)
})

test('a job this session started that ends raises one notification naming it and how it ended', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: true, toasts: [], notes: [] }
  const { clock } = panelWorld(on, w)
  await attachDesktop($, clock)
  await clock.advance(60_000)
  expect(w.notes).toEqual([])
  w.activeJob = { ...job, state: 'done', outcome: 'success', duration_seconds: 300 }
  await clock.advance(60_000)
  expect(w.notes).toEqual(['Done · DeepSeek V4.1 Flash (free) max · OpenCode (free) · 5m'])
  await clock.advance(120_000)
  expect(w.notes).toHaveLength(1)
})

test('a press on an agent the app cannot show leaves a short note in the pane', async ($, on) => {
  const { clock } = panelWorld(on, { agents: [agent('gone', 'running')], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await pane.press({ key: 'csa-open-native-gone' })
  expect(await paneText(pane)).toContain("Couldn't show that agent: no agent holds the id")
})

test('clicking a csa job reads one peek and allows refresh and return', async ($, on) => {
  const { calls, clock } = panelWorld(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  const command = `csa peek ${job.job_id} --json`
  // The pane's background read of every session's jobs, out of the way.
  await clock.advance(1)
  const before = jobCalls(calls).length
  await pane.press({ key: `csa-open-job-${job.job_id}` })
  // One press shows the job at once, before its peek has run.
  const opening = await paneText(pane)
  expect(jobCalls(calls).slice(before)).toEqual([])
  expect(opening).toContain('Reading job details…')
  expect(opening).toContain('Fix the date parser')
  expect(opening).toContain('DeepSeek V4.1 Flash (free) max')
  await clock.advance(1)
  const detail = await paneText(pane)
  const details = () => jobCalls(calls).slice(before).filter(call => !call.includes('--since'))
  expect(details()).toEqual([command])
  expect(detail).toContain('DeepSeek V4.1 Flash (free) max · running')
  expect(detail).not.toContain('Reading job details…')
  expect(detail).toContain(peek.now)
  expect(detail).toContain('4 tests passed')
  expect(detail).toContain(peek.last_note)
  expect(detail).toContain('No further edits needed.')
  await clock.advance(10_000)
  expect(details()).toEqual([command])
  await pane.press({ key: 'csa-refresh-job' })
  await clock.advance(1)
  expect(details()).toEqual([command, command])
  await pane.press({ key: 'csa-back' })
  expect(await paneText(pane)).toContain('Fix the date parser')
  expect(await paneText(pane)).not.toContain('4 tests passed')
})

test('pausing a running job of this session shows Pausing…, runs csa pause once after the draw and then offers Resume', async ($, on) => {
  const { calls, clock } = panelWorld(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await attachDesktop($, clock)
  const { pane } = await openLiveJob($, clock)
  expect(await pane.find({ key: 'csa-pause-job' })).toBeDefined()
  expect(await pane.find({ key: 'csa-cancel-job' })).toBeDefined()
  expect(await pane.find({ key: 'csa-resume-job' })).toBeUndefined()
  expect(await paneText(pane)).toContain("Pause keeps the agent's conversation so you can resume it. Cancel ends it.")
  await pane.press({ key: 'csa-pause-job' })
  // The pending word replaces the buttons at once; the command runs after that draw. A second
  // press has no button to land on while it runs.
  expect(await paneText(pane)).toContain('Pausing…')
  expect(await pane.find({ key: 'csa-pause-job' })).toBeUndefined()
  expect(await pane.find({ key: 'csa-resume-job' })).toBeUndefined()
  expect(await pane.find({ key: 'csa-cancel-job' })).toBeUndefined()
  expect(calls.filter(call => call === `csa pause ${job.job_id}`)).toEqual([])
  await clock.advance(50)
  await clock.advance(1)
  expect(calls.filter(call => call === `csa pause ${job.job_id}`)).toEqual([`csa pause ${job.job_id}`])
  expect(await paneText(pane)).toContain('paused')
  expect(await pane.find({ key: 'csa-resume-job' })).toBeDefined()
  expect(await pane.find({ key: 'csa-cancel-job' })).toBeDefined()
  expect(await pane.find({ key: 'csa-pause-job' })).toBeUndefined()
})

test('resuming a paused job runs csa resume and follows its continuation as the same agent', async ($, on) => {
  const w: World = {
    agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [],
    activeJob: { ...job, state: 'paused', outcome: 'paused' },
  }
  w.control = (verb, id) => {
    if (verb !== 'resume') return { exitCode: 1, stderr: `unexpected ${verb}\n` }
    w.helpers = [{ ...job, job_id: 'resumed-1', title: 'fix the date parser continued', state: 'running',
      session_id: 'desktop-session', continues: id, started_at: now + 10 }]
    return { exitCode: 0, stdout: 'resumed resumed-1\n' }
  }
  const { calls, clock } = panelWorld(on, w)
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await clock.advance(1)
  // A paused job is not running, so it sits in Finished until resumed.
  await pane.press({ key: 'csa-finished' })
  await clock.advance(50)
  await pane.press({ key: `csa-open-job-${job.job_id}` })
  expect(await paneText(pane)).toContain('paused')
  expect(await pane.find({ key: 'csa-resume-job' })).toBeDefined()
  expect(await pane.find({ key: 'csa-cancel-job' })).toBeDefined()
  expect(await pane.find({ key: 'csa-pause-job' })).toBeUndefined()
  await pane.press({ key: 'csa-resume-job' })
  expect(await paneText(pane)).toContain('Resuming…')
  expect(calls.filter(call => call.startsWith('csa resume'))).toEqual([])
  await clock.advance(50)
  await clock.advance(1)
  expect(calls.filter(call => call === `csa resume ${job.job_id}`)).toEqual([`csa resume ${job.job_id}`])
  expect(calls.filter(call => call === 'csa peek resumed-1 --json')).toEqual(['csa peek resumed-1 --json'])
  expect(await paneText(pane)).toContain('Fix the date parser continued')
  expect(await pane.find({ key: 'csa-pause-job' })).toBeDefined()
  expect(await pane.find({ key: 'csa-resume-job' })).toBeUndefined()
})

test('cancelling asks first: No runs nothing, Yes runs csa cancel once and the job offers no controls', async ($, on) => {
  const { calls, clock } = panelWorld(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await attachDesktop($, clock)
  const { pane } = await openLiveJob($, clock)
  const cancels = () => calls.filter(call => call === `csa cancel ${job.job_id}`)
  await pane.press({ key: 'csa-cancel-job' })
  expect(await paneText(pane)).toContain('Cancel job?')
  expect(cancels()).toEqual([])
  await pane.press({ key: 'csa-cancel-dismiss' })
  expect(await paneText(pane)).not.toContain('Cancel job?')
  expect(cancels()).toEqual([])
  expect(await pane.find({ key: 'csa-cancel-job' })).toBeDefined()
  await pane.press({ key: 'csa-cancel-job' })
  await pane.press({ key: 'csa-cancel-confirm' })
  expect(await paneText(pane)).toContain('Cancelling…')
  expect(cancels()).toEqual([])
  await clock.advance(50)
  await clock.advance(1)
  expect(cancels()).toEqual([`csa cancel ${job.job_id}`])
  expect(await paneText(pane)).toContain('cancelled')
  for (const key of ['csa-pause-job', 'csa-resume-job', 'csa-cancel-job']) {
    expect(await pane.find({ key })).toBeUndefined()
  }
})

test('a control that fails shows its reason in the detail and leaves the job as it was', async ($, on) => {
  const w: World = {
    agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [],
    control: () => ({ exitCode: 1, stderr: 'csa: error: job is not running\n' }),
  }
  const { calls, clock } = panelWorld(on, w)
  await attachDesktop($, clock)
  const { pane } = await openLiveJob($, clock)
  const peeks = () => calls.filter(call => call === `csa peek ${job.job_id} --json`).length
  const before = peeks()
  await pane.press({ key: 'csa-pause-job' })
  await clock.advance(50)
  await clock.advance(1)
  expect(calls.filter(call => call === `csa pause ${job.job_id}`)).toEqual([`csa pause ${job.job_id}`])
  const text = await paneText(pane)
  expect(text).toContain("Couldn't pause the job: csa: error: job is not running")
  expect(text).toContain('running')
  expect(peeks()).toBe(before)
  expect(await pane.find({ key: 'csa-pause-job' })).toBeDefined()
})

test("another session's job and a finished job of this session offer no controls", async ($, on) => {
  const { clock } = panelWorld(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await clock.advance(1)
  await pane.press({ key: 'csa-scope-all' })
  await pane.press({ key: 'csa-open-job-other' })
  await clock.advance(1)
  expect(await paneText(pane)).toContain('Other session job')
  for (const key of ['csa-pause-job', 'csa-resume-job', 'csa-cancel-job']) {
    expect(await pane.find({ key })).toBeUndefined()
  }
  expect(await paneText(pane)).not.toContain('Pause keeps')
  await pane.press({ key: 'csa-back' })
  await pane.press({ key: 'csa-scope-session' })
  await pane.press({ key: 'csa-finished' })
  await clock.advance(50)
  await pane.press({ key: 'csa-open-job-mine-done' })
  await clock.advance(1)
  expect(await paneText(pane)).toContain('done')
  for (const key of ['csa-pause-job', 'csa-resume-job', 'csa-cancel-job']) {
    expect(await pane.find({ key })).toBeUndefined()
  }
})

test('a paused job sits in Finished with its status word in the warning amber', async ($, on) => {
  const paused: Job = { ...job, job_id: 'paused-1', title: 'Paused job', state: 'paused', outcome: 'paused',
    session_id: 'desktop-session', started_at: job.started_at! - 100, duration_seconds: 60 }
  const { clock } = panelWorld(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], helpers: [paused] })
  await attachDesktop($, clock)
  await clock.advance(1)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await pane.press({ key: 'csa-finished' })
  const word = (await pane.findAll({ type: 'Text' })).find(item => item.text === 'paused')
  expect(word?.props.color).toBe('warning')
})

test('a failed peek stays in the pane with a route back to the jobs', async ($, on) => {
  const { clock } = panelWorld(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] }, 'peek')
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await pane.press({ key: `csa-open-job-${job.job_id}` })
  await clock.advance(1)
  expect(await paneText(pane)).toContain('Job details unavailable')
  await pane.press({ key: 'csa-back' })
  expect(await paneText(pane)).toContain(job.heartbeat)
})

test('a continued job uses its wrapping title as the action that opens details', async ($, on) => {
  const title = 'Make the csa status band use the full width, and move the cost breakdown into a side pane'
  const heartbeat = 'Codex: messaging the manager'
  const { calls, clock } = panelWorld(on, {
    agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [],
    activeJob: { ...job, title, heartbeat, continues: 'origin', runtime: 'antigravity',
      model: 'claude-opus-5-5-medium', effort: 'medium', duration_seconds: 120 },
    helpers: [{ ...job, job_id: 'origin', title, state: 'done', outcome: 'success',
      session_id: 'other-session', chain_context: true, duration_seconds: 180, cost: { usd: 1.5, kind: 'billed' } }],
  })
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  const key = `csa-open-job-${job.job_id}`
  expect(await pane.find({ type: 'Button', key, text: title })).toBeDefined()
  expect((await pane.find({ type: 'Text', text: title }))?.props.maxLines).toBe(2)
  expect((await pane.find({ type: 'Text', text: heartbeat }))?.props.maxLines).toBe(2)
  expect(await pane.find({ type: 'Text', text: 'Opus 5.5 medium' })).toBeDefined()
  const note = (await pane.findAll({ type: 'Text' })).find(line => line.text?.includes('continued ×1'))
  expect(note?.props.dimColor).toBe(true)
  expect(note?.text).toContain('5m')
  expect(note?.text).toContain('$1.50')
  expect(await paneText(pane)).toContain('Finished 1')
  await pane.press({ key: `${key}-continued` })
  await clock.advance(1)
  expect(await paneText(pane)).toContain(peek.now)
  expect(await pane.find({ key: 'csa-back' })).toBeDefined()
  expect(calls.some(call => call.startsWith(`csa peek ${job.job_id} `))).toBe(true)
})

test('each card leads with the model and effort in the accent, and every line of it opens the job', async ($, on) => {
  const { calls, clock } = panelWorld(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await clock.advance(1)
  const exact = async (text: string) => (await pane.findAll({ type: 'Text' })).find(item => item.text === text)
  const model = await exact('DeepSeek V4.1 Flash (free) max')
  expect(model?.props.color).toBe('warning')
  expect(model?.props.weight).toBe('semibold')
  // The runtime and the live line are quieter tiers, the live line after a status dot.
  expect((await exact('OpenCode (free)'))?.props.dimColor).toBe(true)
  expect(await exact(`● ${job.heartbeat}`)).toBeDefined()
  for (const line of ['meta', 'now']) {
    await pane.press({ key: `csa-open-job-${job.job_id}-${line}` })
    expect(await paneText(pane)).toContain('Reading job details…')
    await clock.advance(1)
    expect(calls.filter(call => call.startsWith('csa peek'))).toHaveLength(line === 'meta' ? 1 : 2)
    await pane.press({ key: 'csa-back' })
  }
})

test('Finished folds into one line that names failures, opens on a press and pages by ten', async ($, on) => {
  const finished = Array.from({ length: 13 }, (_, i): Job => ({
    ...job, job_id: `helper-${i}`, title: `Finished helper ${i}`, state: i === 0 ? 'failed' : 'done',
    outcome: i === 0 ? 'failed' : 'success', session_id: 'desktop-session', started_at: job.started_at! - 100 * (i + 1), duration_seconds: 60,
  }))
  const { clock } = panelWorld(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], helpers: finished })
  await attachDesktop($, clock)
  await clock.advance(1)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  // The session's own finished job and the 13 helpers.
  expect(await pane.find({ type: 'Button', key: 'csa-finished', text: 'Finished 14 · 1 failed ›' })).toBeDefined()
  expect((await pane.findAll({ type: 'Text' })).find(item => item.text === '1 failed')?.props.color).toBe('error')
  expect(await paneText(pane)).not.toContain('Finished helper')
  await pane.press({ key: 'csa-finished' })
  const cards = async () => (await pane.findAll({ type: 'Button' })).filter(item => /Finished helper \d+ ›$/.test(item.text ?? '')).length
  // Ten rows: the session's own finished job and nine helpers.
  expect(await cards()).toBe(9)
  expect(await paneText(pane)).toContain('Show 4 more')
  await pane.press({ key: 'csa-finished-more' })
  expect(await cards()).toBe(13)
  expect(await paneText(pane)).not.toContain('more')
  await pane.press({ key: 'csa-finished' })
  expect(await paneText(pane)).not.toContain('Finished helper')
})

test('a list kept from an earlier look shows at once with a quiet note until its fresh read lands', async ($, on) => {
  const { calls, clock, hidePane } = panelWorld(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await clock.advance(1)
  await pane.press({ key: 'csa-scope-all' })
  expect(await paneText(pane)).toContain('Other session job')
  expect(await paneText(pane)).not.toContain('Updating…')
  // Away for a minute: the all-sessions list is no longer polled.
  hidePane()
  await pane.unmount()
  await clock.advance(60_000)
  const reads = calls.filter(call => call === 'csa jobs --json --all --include-remote').length
  const kept = await mountPane($, 'csa-agents')
  expect(await paneText(kept)).toContain('Other session job')
  expect(await paneText(kept)).toContain('Updating…')
  await band.press({ key: 'csa-agents' })
  await clock.advance(1)
  expect(calls.filter(call => call === 'csa jobs --json --all --include-remote').length).toBe(reads + 1)
  expect(await paneText(kept)).not.toContain('Updating…')
})

test('Usage opens on the shared snapshot at once and refreshes in the background every 5 minutes', async ($, on) => {
  const w: World = {
    agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [],
    appLimits: [{ kind: 'five_hour', percentUsed: 40, resetsAt: new Date((now + 7200) * 1000).toISOString() }],
  }
  // The saved snapshot is ten minutes old.
  const { calls, clock } = panelWorld(on, w, undefined, now - 600)
  const usageCalls = () => calls.filter(call => call.startsWith('csa usage'))
  await attachDesktop($, clock)
  // The attach reads the saved snapshot; the slow refresh runs on a timer after it.
  expect(usageCalls()).toEqual(['csa usage --json --cached'])
  await clock.advance(1)
  expect(usageCalls()).toEqual(['csa usage --json --cached', 'csa usage --json'])
  const band = await mountBand($)
  await band.press({ key: 'csa-quota' })
  const quota = await mountPane($, 'csa-quota')
  const text = await paneText(quota)
  for (const seat of ['Claude', 'This app', 'CLI seat', 'Codex', 'Main', 'spare · Luna', 'Antigravity · Neon', 'secondary', 'agy-2']) {
    expect(text).toContain(seat)
  }
  expect(text).toContain('40%')
  expect(text).toContain('resets 1h 59m')
  expect(text).toContain('Fable')
  expect(text).toContain('1/8 jobs · checked')
  expect(text).toContain('DeepSeek (OpenRouter)')
  expect(text).toContain('$3.20 of $20.00')
  expect(text).toContain('api-key · 7 days')
  expect(text).not.toContain('stale')
  expect(text).not.toContain('plan unknown')
  // Opening the pane needs no new read: the refresh already ran.
  expect(usageCalls()).toHaveLength(2)
  await clock.advance(60_000)
  expect(usageCalls()).toHaveLength(2)
  // The next 10-second tick after the 5 minutes starts the refresh.
  await clock.advance(4 * 60_000 + 10_001)
  expect(usageCalls()).toEqual(['csa usage --json --cached', 'csa usage --json', 'csa usage --json'])
  await quota.press({ key: 'csa-refresh-usage' })
  expect(usageCalls()).toHaveLength(4)
  expect(usageCalls().at(-1)).toBe('csa usage --json --refresh')
  expect(await paneText(quota)).toContain('updated')
})

test('manual Usage refresh shows progress, replaces the figures and preserves them on failure', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] }
  let release!: (result: { exitCode: number; stdout: string }) => void
  let started!: () => void
  const requestStarted = new Promise<void>(resolve => { started = resolve })
  const result = new Promise<{ exitCode: number; stdout: string }>(resolve => { release = resolve })
  let requests = 0
  const { calls, clock } = panelWorld(on, w, undefined, now - 180, async () => {
    if (++requests > 1) return { exitCode: 1, stdout: '' }
    started()
    return result
  })
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-quota' })
  const pane = await mountPane($, 'csa-quota')
  await clock.advance(2000)
  expect(await paneText(pane)).toContain('updated 3m ago')
  const pressed = pane.press({ key: 'csa-refresh-usage' })
  await requestStarted
  expect(calls.at(-1)).toBe('csa usage --json --refresh')
  expect(await paneText(pane)).toContain('Refreshing…')
  expect(await paneText(pane)).toContain('Codex Main · weekly')
  expect(await pane.find({ key: 'csa-refresh-usage' })).toBeUndefined()
  const seat = fullUsage.accounts[0]!
  const newSeat = { ...seat, checked_at: now + 2, updated_at: now + 2,
    windows: [{ name: 'week', group: null, left_percent: 0, resets_at: now + 86400 }] }
  release({ exitCode: 0, stdout: JSON.stringify({ ...fullUsage, generated_at: now + 2,
    accounts: [newSeat, ...fullUsage.accounts.slice(1)] }) })
  await pressed
  const refreshed = await paneText(pane)
  expect(refreshed).toContain('100% used')
  expect(refreshed).toContain('CLI seat · weekly')
  expect(refreshed).toContain('updated <1m ago')
  await pane.press({ key: 'csa-refresh-usage' })
  expect(await paneText(pane)).toContain('Usage refresh failed')
  expect(await paneText(pane)).toContain('CLI seat · weekly')
})

test('csa failures leave the native band and agents pane usable', async ($, on) => {
  const agents = [agent('live', 'running')]
  const { clock } = panelWorld(on, { agents, weekly: 10, isNotifySent: false, toasts: [], notes: [] }, 'all')
  await attachDesktop($, clock)
  await clock.advance(1)
  const band = await mountBand($, 160)
  expect(await band.find({ text: 'csa not available' })).toBeDefined()
  expect(await band.find({ text: '1 subagent running' })).toBeDefined()
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  expect(await paneText(pane)).toContain('Task live')
  expect(await paneText(pane)).toContain('csa not available')
  await band.press({ key: 'csa-quota' })
  const quota = await mountPane($, 'csa-quota')
  expect(await paneText(quota)).toContain('csa not available')
  expect(await paneText(quota)).toContain('This app')
  expect(await paneText(quota)).toContain('10% used')
})

// The owner's report of 2026-12-08: a press on Agents showed "No agents or jobs". A session read
// that timed out fell back to the plain feed, which lists running jobs only, and kept using it.
test('a session read that times out keeps the finished jobs and the session filter', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] }
  const { calls, clock } = panelWorld(on, w)
  await attachDesktop($, clock)
  await clock.advance(1)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await clock.advance(1)
  expect(await paneText(pane)).toContain('Finished 1')
  w.sessionRead = 'timeout'
  await clock.advance(10_000)
  const kept = await paneText(pane)
  expect(kept).toContain('Finished 1')
  expect(kept).toContain('Fix the date parser')
  expect(kept).not.toContain('No agents or jobs')
  expect(kept).toContain('Updating…')
  // Never the running-only feed, and the next read asks for the session again.
  expect(calls).not.toContain('csa jobs --json')
  w.sessionRead = undefined
  const before = calls.length
  await clock.advance(10_000)
  expect(calls.slice(before)).toContain('csa jobs --json --all --include-remote --session desktop-session')
  expect(await paneText(pane)).not.toContain('Updating…')
})

test('a csa without `jobs --session` is read once through its whole feed, filtered here', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], sessionRead: 'unrecognized' }
  const { calls, clock } = panelWorld(on, w)
  await attachDesktop($, clock)
  await clock.advance(1)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await clock.advance(10_000)
  expect(calls.filter(call => call.includes('--session'))).toHaveLength(1)
  expect(await paneText(pane)).toContain('Fix the date parser')
  expect(await paneText(pane)).not.toContain('Other session job')
})

test('finished statuses read at a glance: done green, failures and usage limits red, cancels blue', async ($, on) => {
  const ended = (outcome: string, i: number): Job => ({
    ...job, job_id: `end-${i}`, title: `Ended ${outcome}`, state: 'done', outcome, session_id: 'desktop-session',
    started_at: job.started_at! - 100 * (i + 1), duration_seconds: 60,
  })
  const helpers = ['usage_limit', 'cancelled', 'failed', 'failed'].map(ended)
  const { clock } = panelWorld(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], helpers })
  await attachDesktop($, clock)
  await clock.advance(1)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  const texts = async () => await pane.findAll({ type: 'Text' })
  const colour = async (text: string) => (await texts()).find(item => item.text === text)?.props.color
  expect(await pane.find({ type: 'Button', key: 'csa-finished', text: 'Finished 5 · 2 failed · 1 hit usage limit · 1 cancelled ›' })).toBeDefined()
  expect(await colour('2 failed')).toBe('error')
  expect(await colour('1 hit usage limit')).toBe('error')
  expect(await colour('1 cancelled')).toBe('suggestion')
  await pane.press({ key: 'csa-finished' })
  expect(await colour('done')).toBe('success')
  expect(await colour('hit usage limit')).toBe('error')
  expect(await colour('cancelled')).toBe('suggestion')
  expect(await colour('failed')).toBe('error')
  // Colour sits on the status word alone: the title and the model keep theirs.
  expect(await colour('  Ended cancelled')).toBeUndefined()
  // A running row's age stays the default, dimmed meta.
  const age = (await texts()).find(item => item.text === '16m')
  expect(age?.props.color).toBeUndefined()
})

// The band must draw on a chat's open without waiting on a csa process: one that is slow under load
// held the attach, and the band with it, for seconds.
test('attaching waits on no csa process, and the band draws its rows before any csa figure', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], csaHangs: true }
  const { calls, clock } = panelWorld(on, w)
  const attached = await Promise.race([
    attachDesktop($).then(() => 'attached'),
    // A real timer: the mock clock stands still while the attach is held.
    new Promise(resolve => (globalThis as unknown as { setTimeout: (f: () => void, ms: number) => void })
      .setTimeout(() => resolve('held'), 2000)),
  ])
  expect(attached).toBe('attached')
  expect(calls).toEqual([])
  const band = await mountBand($)
  expect(await band.find({ key: 'csa-band-context-row' })).toBeDefined()
  expect(await band.find({ key: 'csa-band-quota-row' })).toBeDefined()
  expect(await band.find({ key: 'csa-band-activity-row' })).toBeDefined()
  await band.unmount()
  // The reads start on the next tick of the clock.
  await clock.advance(1)
  expect(calls.some(call => call.startsWith('csa jobs'))).toBe(true)
})

// While the Usage pane shows, git status repeats every 30s but rev-parse (depends only on cwd)
// runs once per cwd; returning to a seen cwd needs no new rev-parse.
test('git rev-parse is read once per cwd while status repeats', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] }
  const { calls, clock } = panelWorld(on, w)
  const revParse = () => calls.filter(call => call === 'git rev-parse --git-dir --git-common-dir').length
  const status = () => calls.filter(call => call === 'git status --porcelain=v2 --branch').length
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-quota' })
  await clock.advance(50)
  expect(status()).toBe(1)
  expect(revParse()).toBe(1)
  // Step tick by tick to the next status read (the 30s git cadence on the 10s tick grid), so the
  // counts at that read are exact however the grid aligns.
  const untilStatus = async (target: number) => {
    for (let i = 0; i < 10 && status() < target; i++) await clock.advance(10_000)
    expect(status()).toBe(target)
  }
  await untilStatus(2)
  expect(revParse()).toBe(1)
  await untilStatus(3)
  expect(revParse()).toBe(1)
  w.cwd = '/p/other'
  await untilStatus(4)
  expect(revParse()).toBe(2)
  w.cwd = '/p/repo'
  await untilStatus(5)
  expect(revParse()).toBe(2)
})

// csa processes started per 10 minutes (the proof note's spawn counts): idle with no pane, with the
// Agents pane open on this session and on All; peeks read when Finished unfolds (its first rows,
// here two), and per press on a finished job, twice.
test('csa process spawns per 10 minutes idle and with the Agents pane open, and per press', async ($, on) => {
  const finished: Job[] = [{ ...job, job_id: 'end-1', title: 'Ended job', state: 'done', outcome: 'success',
    session_id: 'desktop-session', started_at: job.started_at! - 100, duration_seconds: 60 }]
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], helpers: finished }
  const { calls, clock, hidePane } = panelWorld(on, w)
  const csa = () => calls.filter(call => call.startsWith('csa ')).length
  await attachDesktop($, clock)
  await clock.advance(60_000)
  const span = async (ms: number) => {
    const before = csa()
    await clock.advance(ms)
    return csa() - before
  }
  const idle = await span(600_000)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await clock.advance(1)
  const session = await span(600_000)
  await pane.press({ key: 'csa-scope-all' })
  await clock.advance(50)
  const all = await span(600_000)
  await pane.press({ key: 'csa-scope-session' })
  await clock.advance(50)
  const peeks = () => calls.filter(call => call.startsWith('csa peek')).length
  const unfolded = peeks()
  await pane.press({ key: 'csa-finished' })
  await clock.advance(50)
  const expand = peeks() - unfolded
  const press = async () => {
    const before = calls.filter(call => call.startsWith('csa peek')).length
    await pane.press({ key: 'csa-open-job-end-1' })
    await clock.advance(1)
    await pane.press({ key: 'csa-back' })
    return calls.filter(call => call.startsWith('csa peek')).length - before
  }
  const first = await press()
  const second = await press()
  hidePane()
  // Before this branch (43ec166): idle 12, session 62, all 121, expand 0, first 1, second 1.
  expect({ idle, session, all, expand, first, second }).toEqual({ idle: 12, session: 62, all: 71, expand: 2, first: 0, second: 0 })
})

test('a finished job opens from its kept peek at once; Refresh reads again and a failed one keeps the details', async ($, on) => {
  const finished: Job[] = [{ ...job, job_id: 'end-1', title: 'Ended job', state: 'done', outcome: 'success',
    session_id: 'desktop-session', started_at: job.started_at! - 100, duration_seconds: 60 }]
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], helpers: finished }
  const { calls, clock } = panelWorld(on, w)
  const peeks = () => calls.filter(call => call === 'csa peek end-1 --json').length
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await clock.advance(1)
  await pane.press({ key: 'csa-finished' })
  await clock.advance(50)
  expect(peeks()).toBe(1)
  await pane.press({ key: 'csa-open-job-end-1' })
  const opened = await paneText(pane)
  expect(opened).toContain(peek.now)
  expect(opened).not.toContain('Reading job details…')
  await clock.advance(1)
  expect(peeks()).toBe(1)
  await pane.press({ key: 'csa-refresh-job' })
  await clock.advance(1)
  expect(peeks()).toBe(2)
  w.peekFails = true
  await pane.press({ key: 'csa-refresh-job' })
  await clock.advance(1)
  const kept = await paneText(pane)
  expect(kept).toContain(peek.now)
  expect(kept).toContain("Couldn't refresh · showing the last details read")
  expect(kept).not.toContain('Job details unavailable')
})

// The owner's report of 2026-12-08: the count fell while subagents waited on a long command or a
// timer, then came back. Such a subagent is `idle` between its turns.
test('the band keeps counting a subagent waiting between turns and drops one that ended', async ($, on) => {
  const w: World = { agents: [agent('a1', 'running'), agent('a2', 'running')], weekly: 10, isNotifySent: false, toasts: [], notes: [] }
  world(on, w)
  await completeTurn($, 't0')
  expect(await bandText($)).toContain('2 subagents running')
  w.agents = [agent('a1', 'idle'), agent('a2', 'waiting')]
  await completeTurn($, 't1')
  expect(await bandText($)).toContain('2 subagents running')
  for (const ended of ['completed', 'failed', 'killed'] as const) {
    w.agents = [agent('a1', 'idle'), agent('a2', ended)]
    await completeTurn($, `t-${ended}`)
    expect(await bandText($)).toContain('1 subagent running')
    expect(await viewText($, 'csa-agents')).toContain('Running 1')
  }
})

test('a press on the band opens its pane asking for the front, so it shows over the app’s own panel', async ($, on) => {
  const { clock, focused } = panelWorld(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await attachDesktop($, clock)
  const band = await mountBand($)
  for (const key of ['csa-agents', 'csa-quota', 'csa-cost']) await band.press({ key })
  expect(focused).toEqual(['csa-agents', 'csa-quota', 'csa-spend'])
})

test('a press on Agents, Usage or Cost first returns to the main conversation, then opens its pane', async ($, on) => {
  const { clock, focused, mainViews, sequence } = panelWorld(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await attachDesktop($, clock)
  const band = await mountBand($)
  for (const key of ['csa-agents', 'csa-quota', 'csa-cost']) await band.press({ key })
  expect(mainViews).toEqual([{}, {}, {}])
  expect(sequence).toEqual([
    'view:{}', 'open:csa-agents',
    'view:{}', 'open:csa-quota',
    'view:{}', 'open:csa-spend',
  ])
  expect(focused).toEqual(['csa-agents', 'csa-quota', 'csa-spend'])
})

test('a denied return to the main conversation does not stop the pane opening', async ($, on) => {
  const { clock, focused, mainViews, opened } = panelWorld(
    on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] },
    undefined, now, undefined, 'deny')
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  expect(mainViews).toEqual([{}])
  expect(focused).toEqual(['csa-agents'])
  expect(opened()).toBe('csa-agents')
})

test('a failed return to the main conversation does not stop the pane opening', async ($, on) => {
  const { clock, focused, mainViews, opened } = panelWorld(
    on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] },
    undefined, now, undefined, 'throw')
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  expect(mainViews).toEqual([{}])
  expect(focused).toEqual(['csa-agents'])
  expect(opened()).toBe('csa-agents')
})

// A press must not wait for a full data tick: with every csa read hanging, the press still
// returns after view->open, spawns nothing yet, and the tick's spawns happen after the draw.
test('pressing Agents opens the pane without waiting for the data tick', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], csaHangs: true }
  const { calls, clock, sequence, opened } = panelWorld(on, w)
  const band = await mountBand($)
  const pressed = await Promise.race([
    band.press({ key: 'csa-agents' }).then(() => 'pressed'),
    new Promise(resolve => (globalThis as unknown as { setTimeout: (f: () => void, ms: number) => void })
      .setTimeout(() => resolve('held'), 2000)),
  ])
  expect(pressed).toBe('pressed')
  expect(sequence).toEqual(['view:{}', 'open:csa-agents'])
  expect(opened()).toBe('csa-agents')
  expect(calls).toEqual([])
  // The reads still start after the draw: the deferred tick and the All prefetch spawn.
  await clock.advance(50)
  expect(calls.filter(call => call === 'csa jobs --json --all --include-remote --session desktop-session')).toHaveLength(1)
  expect(calls.filter(call => call === 'csa jobs --json --all --include-remote')).toHaveLength(1)
})

// An identical jobs payload must not update the atom (no redraw); a changed one must.
test('an identical jobs poll does not redraw the pane, a changed poll does, and a failed poll keeps the figures', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] }
  // The band's handler calls next(e) on every render, so this wrap (registered before the
  // engine stand-in beneath it) counts the band's redraws; the band reads the jobs atom.
  let renders = 0
  on('ui.render', { component: 'AbovePrompt' }, (_$, e, next) => {
    renders++
    return next(e)
  })
  const { calls, clock } = panelWorld(on, w)
  const sessionCalls = () => calls.filter(call => call === 'csa jobs --json --all --include-remote --session desktop-session').length
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  // Flush the press's deferred tick and the All prefetch, then take the baseline.
  await clock.advance(50)
  expect(await paneText(pane)).toContain('Fix the date parser')
  const baseline = renders
  const readsAtBaseline = sessionCalls()
  // Two identical polls: each still reads (cadence kept) but neither updates the atom.
  await clock.advance(10_000)
  await clock.advance(10_000)
  expect(sessionCalls()).toBe(readsAtBaseline + 2)
  expect(renders - baseline).toBe(0)
  expect(await paneText(pane)).not.toContain('Updating…')
  w.activeJob = { ...job, title: 'Changed parser title' }
  await clock.advance(10_000)
  expect(sessionCalls()).toBe(readsAtBaseline + 3)
  expect(renders - baseline).toBe(1)
  expect(await paneText(pane)).toContain('Changed parser title')
  // A failed poll keeps the last figures, marked, and the next tick retries and clears the mark.
  w.sessionRead = 'timeout'
  await clock.advance(10_000)
  expect(sessionCalls()).toBe(readsAtBaseline + 4)
  const keptText = await paneText(pane)
  expect(keptText).toContain('Changed parser title')
  expect(keptText).toContain('Updating…')
  w.sessionRead = undefined
  await clock.advance(10_000)
  expect(sessionCalls()).toBe(readsAtBaseline + 5)
  expect(await paneText(pane)).not.toContain('Updating…')
  await pane.unmount()
})

// An idle live feed backs off: gaps of 2.5s, 5s, then 10s while nothing new arrives, and the
// first read with new items puts the next one back to 2.5s.
test('the live feed backs off while nothing new arrives and resets at once on new items', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [],
    feed: feedOf([{ kind: 'message', text: 'First item.' }]) }
  const { calls, clock } = panelWorld(on, w)
  await attachDesktop($, clock)
  const { pane } = await openLiveJob($, clock)
  expect(liveCalls(calls)).toHaveLength(1)
  expect(await paneText(pane)).toContain('First item.')
  // Nothing new after the first read: spawns at 2.5s, 5s, 10s, 20s after it.
  await clock.advance(2_500)
  expect(liveCalls(calls)).toHaveLength(2)
  await clock.advance(2_500)
  expect(liveCalls(calls)).toHaveLength(3)
  await clock.advance(2_500)
  expect(liveCalls(calls)).toHaveLength(3)
  await clock.advance(2_500)
  expect(liveCalls(calls)).toHaveLength(4)
  await clock.advance(10_000)
  expect(liveCalls(calls)).toHaveLength(5)
  // 59s after the first read: 8 spawns in all (9 by 60s, where a fixed 2.5s feed makes 24).
  await clock.advance(39_000)
  expect(liveCalls(calls)).toHaveLength(8)
  // A read with new items resets the gap: the next spawn is 2.5s later, not 10s.
  w.feed = (cursor, id) => ({ job_id: id, cursor: `${cursor}+`, reset: false, running: true, state: 'running',
    heartbeat: 'DeepSeek: thinking', items: [{ kind: 'message', text: 'Fresh item.' }], skipped: 0, open_questions: [] })
  await clock.advance(1_000)
  expect(liveCalls(calls)).toHaveLength(9)
  expect(await paneText(pane)).toContain('Fresh item.')
  await clock.advance(2_500)
  expect(liveCalls(calls)).toHaveLength(10)
  await pane.unmount()
})

// A jobs list that keeps failing is retried after 10s, 20s, then every 30s: the delay is capped
// at 30s, so one slow read cannot push the next try minutes away while a new job goes unnoticed.
// Only the first failure redraws (the failed mark); the last figures stay, marked Updating…,
// until a success closes the stretch and the normal cadence resumes.
test('repeated jobs failures retry at 10s, 20s, then every 30s, keep the last list, and reset on success', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] }
  let renders = 0
  on('ui.render', { component: 'AbovePrompt' }, (_$, e, next) => {
    renders++
    return next(e)
  })
  const { calls, clock } = panelWorld(on, w)
  const sessionCalls = () => calls.filter(call => call === 'csa jobs --json --all --include-remote --session desktop-session').length
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await clock.advance(50)
  expect(await paneText(pane)).toContain('Fix the date parser')
  const readsAtStart = sessionCalls()
  const rendersAtStart = renders
  w.sessionRead = 'timeout'
  await clock.advance(10_000)
  expect(sessionCalls()).toBe(readsAtStart + 1)
  const failed = await paneText(pane)
  expect(failed).toContain('Fix the date parser')
  expect(failed).toContain('Updating…')
  // The next tries land 10s, then 20s, then every 30s after the failure before them (the cap):
  // covered by checking the exact tick each try is due on and the ticks before it.
  await clock.advance(10_000)
  expect(sessionCalls()).toBe(readsAtStart + 2)
  await clock.advance(10_000)
  expect(sessionCalls()).toBe(readsAtStart + 2)
  await clock.advance(10_000)
  expect(sessionCalls()).toBe(readsAtStart + 3)
  await clock.advance(30_000)
  expect(sessionCalls()).toBe(readsAtStart + 4)
  await clock.advance(30_000)
  expect(sessionCalls()).toBe(readsAtStart + 5)
  // Only the failed mark redraws from the jobs polls, however many tries the cap allows in
  // between; the one extra redraw is the snapshot refresh timer begin() now starts, firing
  // once in this 100s window (it redraws with fresh figures on its own minute cadence).
  expect(renders - rendersAtStart).toBe(2)
  const kept = await paneText(pane)
  expect(kept).toContain('Fix the date parser')
  expect(kept).toContain('Updating…')
  // The next try is due 30s after the last failure; its success clears the mark…
  w.sessionRead = undefined
  await clock.advance(30_000)
  expect(await paneText(pane)).not.toContain('Updating…')
  // …and the poll after it is back at the normal 10s cadence.
  const readsAfterReset = sessionCalls()
  await clock.advance(10_000)
  expect(sessionCalls()).toBe(readsAfterReset + 1)
  await pane.unmount()
})

// The band must not claim nothing is running from a read that never landed: a first read that
// fails, and a last-good list kept past a failure, both read as unknown/stale instead. Only a
// fresh successful read with no active jobs may say so.
test('a failed first session read and a stale zero list never claim no subagents running', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], sessionRead: 'timeout' }
  const { clock } = panelWorld(on, w)
  await attachDesktop($, clock)
  await clock.advance(1)
  const failedFirst = await bandText($)
  expect(failedFirst).not.toContain('No subagents running')
  expect(failedFirst).toContain('Subagents …')
  expect(failedFirst).toContain('Updating…')
  // A fresh successful read whose list has nothing active may claim it.
  w.sessionRead = undefined
  w.activeJob = { ...job, state: 'done', outcome: 'success' }
  await clock.advance(60_000)
  const freshZero = await bandText($)
  expect(freshZero).toContain('No subagents running')
  expect(freshZero).not.toContain('Updating…')
  // Once reads fail again, the kept zero list is stale: unknown again, never the none claim.
  w.sessionRead = 'timeout'
  await clock.advance(60_000)
  const staleZero = await bandText($)
  expect(staleZero).not.toContain('No subagents running')
  expect(staleZero).toContain('Subagents …')
  expect(staleZero).toContain('Updating…')
})

// A job this session starts or continues must show up at once, not at the next band poll: a Bash
// `csa run|message|start|resume` (and the subagent tools) refresh the session list right after
// the call, even while failure retries are backed off. Other commands, and a read-only
// `csa jobs`, refresh nothing; `echo csa run` is not a csa command.
test('a csa job tool call refreshes the session list at once, even during back-off', async ($, on) => {
  on('tool.call', (_$, e) => ({ result: { tool: e.tool, ok: true } } as never))
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], sessionRead: 'timeout' }
  const { calls, clock } = panelWorld(on, w)
  const sessionCalls = () => calls.filter(call => call === 'csa jobs --json --all --include-remote --session desktop-session').length
  const toolCall = async (tool: string, input: object) => {
    await $.tool.call({ tool, input } as never)
    await clock.advance(2000)
  }
  await attachDesktop($, clock)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await clock.advance(50)
  // Two failures in: the next retry is backed off 20s, past any tick in this test's steps.
  await clock.advance(10_000)
  const backedOff = sessionCalls()
  let expected = backedOff
  // Alternating on purpose: a firing call attempts a read that resets the back-off, so no
  // plain poll lands inside a non-firing call's step and muddies its count. Firing forms:
  // plain, env-assigned, after a separator/background `&`, behind time/sudo/env, inside
  // `$(...)` or `(...)`, as a path, and as `csa.exe`. Non-firing: other commands, a read-only
  // jobs read, look-alike wrappers, and the words `csa run` as another command's argument.
  const commands: [string, boolean][] = [
    ['csa run --watch some-job', true],
    ['ls -la', false],
    ['csa message some-job -', true],
    ['echo csa run', false],
    ['CSA_X=1 csa start some-job', true],
    ['csa jobs --json --all --include-remote', false],
    ['cd /p/repo && csa resume some-job', true],
    ['grep csa run notes.txt', false],
    ['start-job & csa run some-job', true],
    ['times csa run some-job', false],
    ['time csa run some-job', true],
    ['sudo echo csa run', false],
    ['sudo csa run some-job', true],
    ['echo $(csa run some-job)', false],
    ['env csa run some-job', true],
    ['$(csa run some-job)', true],
    ['env FOO=1 csa start some-job', true],
    ['(csa run some-job)', true],
    ['csa.exe run some-job', true],
    ['/usr/bin/csa.exe message some-job -', true],
    ['echo "a && csa run x"', false],
    ['echo "a && b" && csa run x', true],
    ["echo 'a; csa run x'", false],
    ['cat <<EOF\ncsa run x\nEOF', false],
    ['cat <<EOF\nbody\nEOF\ncsa run x', true],
    ['CSA.EXE run x', true],
    ['csa --account a jobs', false],
    ['csa --account a run x', true],
    ['nohup csa run x', true],
    ['command csa run x', true],
    ['nice csa run x', true],
    ['csa remote prepare job', false],
    ['csa remote start job', true],
    ['csa cloud status job', false],
    ['csa codespace reserve job', true],
    ['csa-cloud status job', false],
    ['csa-cloud collect job', true],
    ['echo csa-cloud start job', false],
    ['csa cloud start job', true],
    ['csa --account=a message x -', true],
  ]
  for (const [command, fires] of commands) {
    await toolCall('Bash', { command })
    if (fires) expected++
    expect(sessionCalls()).toBe(expected)
  }
  for (const tool of ['subagent_start', 'subagent_message', 'mcp__cli-subagents__subagent_start']) {
    await toolCall(tool, {})
    expected++
    expect(sessionCalls()).toBe(expected)
  }
  await pane.unmount()
})

// After `csa update` reloads the mod in a running session, no session.start may reach this
// instance (or it fires before the desktop surface is bound, so starting polling no-ops), and
// the band keeps drawing from its atoms. The timers must still start on their own: with the
// pane closed, a job started elsewhere shows up within one band cadence of the redraw.
test('after a reload with no session.start, the band picks up a new job within one band cadence', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] }
  const { calls, clock } = panelWorld(on, w)
  const sessionCalls = () => calls.filter(call => call === 'csa jobs --json --all --include-remote --session desktop-session').length
  // No attach and no session.start: the module is live and the band draws, nothing else.
  const band = await mountBand($)
  expect(sessionCalls()).toBe(0)
  await clock.advance(1)
  expect(sessionCalls()).toBe(1)
  expect(await paneText(band)).toContain('1 subagent running')
  const listsAtStart = w.agentLists ?? 0
  // A job starts elsewhere; the band's own once-a-minute poll, pane closed, picks it up, and
  // the snapshot refresh timer recurs on the same cadence (one agent-list read per refresh).
  w.helpers = [{ ...job, job_id: 'second', session_id: 'desktop-session' }]
  await clock.advance(60_000)
  expect(sessionCalls()).toBe(2)
  expect((w.agentLists ?? 0) - listsAtStart).toBe(1)
  expect(await paneText(band)).toContain('2 subagents running')
  // A native agent appearing is the snapshot timer's news to carry: next minute, the count grows.
  w.agents = [agent('native-1', 'running')]
  await clock.advance(60_000)
  expect(sessionCalls()).toBe(3)
  expect((w.agentLists ?? 0) - listsAtStart).toBe(2)
  expect(await paneText(band)).toContain('3 subagents running')
  await band.unmount()
})

// Starting the timers more than once — the redraw that noticed the reload, then session.start
// (twice), then an attach — must not double any timer: over five minutes the session list is
// read once a minute and the snapshot refresh runs once a minute, exactly as with one start.
test('timers started by a redraw, session.start and an attach together poll once per cadence', async ($, on) => {
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] }
  const { calls, clock } = panelWorld(on, w)
  on('session.start', (_$, e) => ({ cwd: (e as { cwd?: string }).cwd ?? '/p/repo' } as never))
  const sessionCalls = () => calls.filter(call => call === 'csa jobs --json --all --include-remote --session desktop-session').length
  const band = await mountBand($)
  await clock.advance(1)
  expect(sessionCalls()).toBe(1)
  await $.session.start({ cwd: '/p/repo' } as never)
  await $.session.start({ cwd: '/p/repo' } as never)
  await attachDesktop($, clock)
  const readsAtBaseline = sessionCalls()
  const listsAtBaseline = w.agentLists ?? 0
  await clock.advance(300_000)
  expect(sessionCalls() - readsAtBaseline).toBe(5)
  expect((w.agentLists ?? 0) - listsAtBaseline).toBe(5)
  await band.unmount()
})

// The tool-call refresh is a desktop read like the polls: on a CLI session (no desktop
// surface) a `csa run` Bash call must not spawn a jobs read nobody will draw from.
test('on a CLI session a csa Bash call spawns no jobs read', async ($, on) => {
  on('tool.call', (_$, e) => ({ result: { ok: true } } as never))
  const w: World = { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [], surfaces: [] }
  const { calls, clock } = panelWorld(on, w)
  const sessionCalls = () => calls.filter(call => call === 'csa jobs --json --all --include-remote --session desktop-session').length
  await $.tool.call({ tool: 'Bash', input: { command: 'csa run --watch some-job' } } as never)
  await clock.advance(2000)
  expect(sessionCalls()).toBe(0)
  // Paired desktop assertion, so the test has teeth on its own: the same call, same mock,
  // with a desktop surface present, does refresh the list.
  w.surfaces = ['desktop']
  await $.tool.call({ tool: 'Bash', input: { command: 'csa run --watch some-job' } } as never)
  await clock.advance(2000)
  expect(sessionCalls()).toBe(1)
})
