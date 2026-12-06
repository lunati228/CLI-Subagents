import { test, expect, mock } from 'claude-code/testing'
import type { Engine } from 'claude-code/testing'
import type { AgentInfo, On, SessionRateLimit } from 'claude-code'
import { fullUsage, job, now, peek } from './csa-panel-fixtures'

type World = {
  beneath?: string; agents: AgentInfo[]; weekly: number; appLimits?: SessionRateLimit[]
  isNotifySent: boolean; toasts: string[]; notes: string[]
}

// The engine beneath the plugin: a desktop session in a clean repo, its agents and limits from `w`.
const world = (on: On, w: World, time = 1_000_000) => {
  const clock = mock.clock(on, { now: time })
  on('session.surfaces', () => ({ value: ['desktop'] }) as never)
  on('session.cwd', () => ({ value: '/p/repo' }) as never)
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
  on('agent.list', () => ({ value: w.agents }) as never)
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

const completeTurn = ($: Engine, turnId: string) =>
  $.turn.complete({ answer: 'ok', durationMs: 4000, isAborted: false, turnId, reason: 'answer' } as never)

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
  expect(await bandText($)).toContain('3 active subagents')
  const rows = await viewText($, 'csa-agents')
  expect(rows).toContain('Workflow wf_abc123 · 3 active')
  expect(rows.match(/claude-sonnet-5-5 · running/g)).toHaveLength(3)

  await agentAnswer($, 'w2')
  await agentAnswer($, 'w3', { isAborted: true, reason: 'aborted' })
  expect(await bandText($)).toContain('1 active subagent')
  const text = await viewText($, 'csa-agents')
  expect(text).toContain('Workflow wf_abc123 · 1 active')
  expect(text).toContain('1/3 done · 1 failed')

  // The last agent answers: the run row goes.
  await agentAnswer($, 'w1')
  expect(await viewText($, 'csa-agents')).not.toContain('wf_abc123')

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
  expect(text).toContain('task w2')
  expect(text).toContain('Workflow wf_one · 1 active')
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
  expect(text).toContain('Workflow wf_fast · 1 active')
  expect(text).toContain('1/2 done')
})

test('an agent out an hour with no answer stops counting, and a later spawn does not revive it', async ($, on) => {
  const clock = world(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await $.agent.spawn(wf('wf_stuck', 1)) // w1, never answers
  await completeTurn($, 't0')
  expect(await viewText($, 'csa-agents')).toContain('wf_stuck · 1 active')
  await clock.advance(61 * 60_000)
  await completeTurn($, 't1')
  expect(await viewText($, 'csa-agents')).not.toContain('wf_stuck')
  // A later phase of the same run: only the new agent is active.
  await $.agent.spawn(wf('wf_stuck', 2)) // w2
  await completeTurn($, 't2')
  expect(await viewText($, 'csa-agents')).toContain('wf_stuck · 1 active')
})

test('a workflow spawn with no local agentId (remote) adds no run', async ($, on) => {
  world(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await $.agent.spawn(wf('wf_remote', 1, 'remote'))
  await completeTurn($, 't0')
  expect(await viewText($, 'csa-agents')).not.toContain('wf_remote')
})

test('only the newest 20 runs are kept', async ($, on) => {
  world(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  for (let i = 1; i <= 21; i++) await $.agent.spawn(wf(`wf_${i}`, 1))
  await completeTurn($, 't0')
  const text = await viewText($, 'csa-agents')
  expect(text).not.toContain('wf_1 ')
  expect(text).toContain('wf_2 ')
  expect(text).toContain('wf_21 ')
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

  const text = await bandText($)
  expect(text).toContain('3 active subagents')
  expect(text).not.toContain('task a1')
  const pane = await viewText($, 'csa-agents')
  for (const id of ['a1', 'a2', 'a3', 't1', 'a4', 'a5']) expect(pane).toContain(`task ${id}`)
  for (const state of ['running', 'waiting', 'pending', 'idle', 'completed']) expect(pane).toContain(` · ${state} · `)
})

test('the idle teammate remains listed when there are no active agents', async ($, on) => {
  const w: World = { agents: [agent('t1', 'idle', { teammateId: 'rev@team' })], weekly: 10, isNotifySent: false, toasts: [], notes: [] }
  world(on, w)
  await completeTurn($, 't0')
  expect(await bandText($)).toContain('No active subagents')
  expect(await viewText($, 'csa-agents')).toContain('task t1')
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

  // A new turn counts afresh.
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

test('a narrow band keeps the three meters and cache status while secondary figures stay in Usage', async ($, on) => {
  const reset = new Date(7 * 86400_000).toISOString()
  const w: World = {
    agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [],
    appLimits: [{ kind: 'five_hour', percentUsed: 20, resetsAt: reset }, { kind: 'seven_day', percentUsed: 10, resetsAt: reset }],
  }
  const clock = world(on, w)
  await completeTurn($, 't0')
  await clock.advance(61 * 60_000)
  await $.session.measure({ context: { window: 1_000_000 }, rateLimits: [], changed: ['context'] })
  const band = await mountBand($, 26)
  const found = [...await band.findAll({ type: 'Text' }), ...await band.findAll({ type: 'Button' })].map(item => item.text ?? '')
  expect(found).toEqual(expect.arrayContaining(['Context', '5-hour', 'Weekly', 'Usage', 'Cache · 1h 1m idle · cold']))
  expect(await band.findAll({ type: 'Svg' })).toHaveLength(3)
  expect(await band.find({ text: '50k / 1M' })).toBeUndefined()
  expect(await band.find({ text: '3 prompts' })).toBeUndefined()
  expect(await viewText($, 'csa-quota')).toContain('Context 50k / 1M tokens')
})

const panelWorld = (on: On, w: World, failure?: 'all' | 'peek') => {
  const clock = world(on, w, now * 1000)
  const calls: string[] = []
  let pane: string | null = null
  on('session.id', () => ({ value: 'desktop-session' }) as never)
  on('session.attach', (_$, e) => ({ clientId: e.clientId }) as never)
  on('ui.open', (_$, e) => {
    pane = e.id
    return { value: { isPlaced: true } } as never
  })
  on('ui.panes', () => ({ value: pane ? [{ id: pane, isPlaced: true, isShown: true }] : [] }) as never)
  on('process.run', (_$, { argv }) => {
    calls.push(argv.join(' '))
    const jobs = [
      { ...job, session_id: 'desktop-session' },
      { ...job, job_id: 'other', title: 'Other session job', session_id: 'other-session' },
    ]
    if (argv.includes('--all')) jobs.push({ ...job, job_id: 'done', title: 'Finished job', state: 'done', session_id: 'desktop-session' })
    const data = argv[1] === 'jobs' ? { generated_at: now, jobs } : argv[1] === 'peek' ? peek : fullUsage
    const failed = failure === 'all' || (failure === 'peek' && argv[1] === 'peek')
    return { value: { exitCode: failed ? 1 : 0, stdout: JSON.stringify(data) } } as never
  })
  return { calls, clock, hidePane: () => { pane = null } }
}

const attachDesktop = ($: Engine) => $.session.attach({ surface: 'desktop', clientId: 'desktop-test' } as never)

const mountPane = ($: Engine, requestId: string) => $.ui.mount({
  plugin: 'cli-subagents', surface: 'desktop', component: 'Pane', requestId,
  props: { bodyColumns: 44, title: requestId, isFocused: true, placement: 'dock' } as never,
})

const paneText = async (pane: Awaited<ReturnType<typeof mountPane>>) =>
  [...await pane.findAll({ type: 'Text' }), ...await pane.findAll({ type: 'Button' })].map(t => t.text ?? '').join('\n')

const viewText = async ($: Engine, id: string) => {
  const pane = await mountPane($, id)
  const text = await paneText(pane)
  await pane.unmount()
  return text
}

test('the band counts csa jobs and opens the complete agents pane', async ($, on) => {
  const agents = [agent('live', 'running', { model: 'native-model', startTime: now * 1000 - 1_000_000 }), agent('finished', 'completed')]
  const { calls, clock } = panelWorld(on, { agents, weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await attachDesktop($)
  const band = await mountBand($)
  expect(await band.find({ key: 'csa-agents', text: '2 active subagents' })).toBeDefined()
  expect(await band.find({ text: job.heartbeat })).toBeUndefined()
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  const text = await paneText(pane)
  expect(text).toContain('native-model · running · 16m')
  expect(text).toContain('task finished')
  expect(text).toContain(job.model)
  expect(text).toContain(job.heartbeat)
  expect(text).not.toContain('Other session job')
  await pane.press({ key: 'csa-all-jobs' })
  expect(calls).toContain('csa jobs --json --all')
  expect(await paneText(pane)).toContain('Other session job')
  expect(await paneText(pane)).toContain('Finished job')
  await clock.advance(10_000)
  expect(calls).toEqual(['csa jobs --json', 'csa jobs --json --all', 'csa jobs --json --all'])
  await pane.press({ key: 'csa-all-jobs' })
  expect(await paneText(pane)).not.toContain('Other session job')
  expect(await paneText(pane)).not.toContain('Finished job')
})

test('three native agents and one csa job use a single band control', async ($, on) => {
  const agents = ['one', 'two', 'three'].map(id => agent(id, 'running'))
  panelWorld(on, { agents, weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await attachDesktop($)
  const band = await mountBand($)
  expect(await band.findAll({ type: 'Button' })).toHaveLength(2)
  expect(await band.find({ key: 'csa-agents', text: '4 active subagents' })).toBeDefined()
  expect(await band.find({ text: 'task three' })).toBeUndefined()
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  const text = await paneText(pane)
  expect(text).toContain('task three')
  expect(text).toContain(job.heartbeat)
})

test('clicking a csa job reads one peek and allows refresh and return', async ($, on) => {
  const { calls, clock } = panelWorld(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] })
  await attachDesktop($)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  const command = `csa peek ${job.job_id} --json`
  expect(calls).toEqual(['csa jobs --json'])
  await pane.press({ key: `csa-${job.job_id}` })
  const detail = await paneText(pane)
  expect(calls).toEqual(['csa jobs --json', command])
  expect(detail).toContain('DeepSeek V4.1 Flash · running')
  expect(detail).toContain(peek.now)
  expect(detail).toContain('4 tests passed')
  expect(detail).toContain(peek.last_note)
  expect(detail).toContain('No further edits needed.')
  await clock.advance(10_000)
  expect(calls).toEqual(['csa jobs --json', command])
  await pane.press({ key: 'csa-refresh-job' })
  expect(calls).toEqual(['csa jobs --json', command, command])
  await pane.press({ key: 'csa-back' })
  expect(await paneText(pane)).toContain(job.title)
  expect(await paneText(pane)).not.toContain('4 tests passed')
})

test('a failed peek stays in the pane with a route back to the jobs', async ($, on) => {
  panelWorld(on, { agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [] }, 'peek')
  await attachDesktop($)
  const band = await mountBand($)
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  await pane.press({ key: `csa-${job.job_id}` })
  expect(await paneText(pane)).toContain('Job details unavailable')
  await pane.press({ key: 'csa-back' })
  expect(await paneText(pane)).toContain(job.heartbeat)
})

test('quota refreshes only while visible, and closed band reads only jobs once a minute', async ($, on) => {
  const w: World = {
    agents: [], weekly: 10, isNotifySent: false, toasts: [], notes: [],
    appLimits: [{ kind: 'five_hour', percentUsed: 40, resetsAt: new Date((now + 7200) * 1000).toISOString() }],
  }
  const { calls, clock, hidePane } = panelWorld(on, w)
  await attachDesktop($)
  const band = await mountBand($)
  expect(calls).toEqual(['csa jobs --json'])
  await completeTurn($, 't1')
  await completeTurn($, 't2')
  await clock.advance(10_000)
  expect(calls).toEqual(['csa jobs --json'])
  expect(await band.find({ key: 'csa-quota', text: 'Usage' })).toBeDefined()
  await band.press({ key: 'csa-quota' })
  const quota = await mountPane($, 'csa-quota')
  const text = await paneText(quota)
  for (const seat of ['Claude · this app', 'claude / cli-seat', 'codex / primary', 'codex / codex-2', 'antigravity / secondary', 'antigravity / agy-2']) {
    expect(text).toContain(seat)
  }
  expect(text).toContain('60% left · resets in 1h 59m')
  expect(text).toContain('10% left')
  expect(text).toContain('stale')
  expect(text).toContain('Gemini Models')
  expect(text).toContain('$3.20 / $20.00')
  expect(text).toContain('api-key · 7d · $2.00 / $25.00')
  expect(calls).toEqual(['csa jobs --json', 'csa usage --json'])
  await clock.advance(30_000)
  expect(calls).toEqual(['csa jobs --json', 'csa usage --json', 'csa usage --json'])
  hidePane()
  await clock.advance(30_000)
  expect(calls).toEqual(['csa jobs --json', 'csa usage --json', 'csa usage --json', 'csa jobs --json'])
})

test('csa failures leave the native band and agents pane usable', async ($, on) => {
  const agents = [agent('live', 'running')]
  panelWorld(on, { agents, weekly: 10, isNotifySent: false, toasts: [], notes: [] }, 'all')
  await attachDesktop($)
  const band = await mountBand($)
  expect(await band.find({ text: 'csa not available' })).toBeDefined()
  expect(await band.find({ text: '1 active subagent' })).toBeDefined()
  await band.press({ key: 'csa-agents' })
  const pane = await mountPane($, 'csa-agents')
  expect(await paneText(pane)).toContain('task live')
  expect(await paneText(pane)).toContain('csa not available')
  await band.press({ key: 'csa-quota' })
  const quota = await mountPane($, 'csa-quota')
  expect(await paneText(quota)).toContain('csa not available')
  expect(await paneText(quota)).toContain('Claude · this app')
  expect(await paneText(quota)).toContain('90% left')
})
