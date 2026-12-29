import { expect, test } from 'claude-code/testing'
import type { AgentInfo } from 'claude-code'
import type { Account } from '../types'

import {
  activeJob, agentRows, ago, appendLive, appRow, cleanTitle, costSummary, detailStatus, endedJobs, jobControls, modelName, parseFeed,
  parseJobs, parsePeek, parseUsage, sessionJobs, tidyLine, usageView,
} from '../hooks/csa-status/data'
import { fullUsage, job, now, peek, usage } from './csa-panel-fixtures'

const native = (id: string, extra: Partial<AgentInfo> = {}): AgentInfo => ({
  id, description: `task ${id}`, type: 'general-purpose', status: 'running', kind: 'local_agent', taskStatus: 'running',
  label: '', startTime: now * 1000 - 600_000, cwd: '/p', tokenCount: 0, tokenSamples: [], hasRow: true, ...extra,
})

test('job scoping checks the session first, normalizes Windows cwd only for missing IDs, and follows helpers', () => {
  const local = { ...job, job_id: 'local', session_id: 'me', cwd: '/elsewhere' }
  const foreign = { ...job, job_id: 'foreign', session_id: 'other' }
  const helper = { ...job, job_id: 'helper', session_id: 'worker-session', parent_job: 'local' }
  const finished = { ...job, job_id: 'finished', state: 'done' }
  const matched = sessionJobs([job, local, foreign, finished, helper], 'me', 'c:/github/demo-app/')
  expect(matched.filter(activeJob).map(row => row.job_id)).toEqual([job.job_id, 'local', 'helper'])
  expect(sessionJobs([{ ...job, cwd: '/Repo' }], 'me', '/repo')).toEqual([])
})

test('titles drop the routing header and heartbeats read as what a command does', () => {
  expect(cleanTitle('[depth 1 of 2: do not delegate further] fix the date parser')).toBe('Fix the date parser')
  expect(cleanTitle('[depth 1 of 2: you may start up to 2 helpers; DeepSeek, api-key Hai')).toBe(null)
  expect(tidyLine('Codex: running "C:\\\\WINDOWS\\\\System32\\\\WindowsPowerShell\\\\v1.0\\\\powershell.exe" -Command \'$r = 1\''))
    .toBe('Codex: running a PowerShell command')
  expect(tidyLine('Neon: running C:\\GitHub\\repo\\tools\\build.cmd  --fast')).toBe('Neon: running build.cmd --fast')
  expect(modelName('gpt-6.2-sol')).toBe('Sol 6.2')
  expect(modelName('claude-opus-5-5')).toBe('Opus 5.5')
  expect(modelName('claude-opus-5-6')).toBe('Opus 5.6')
  expect(modelName('gemini-4-neon-medium')).toBe('Gemini 4 Neon')
  expect(modelName('deepseek/deepseek-v4.1-flash-1017')).toBe('DeepSeek V4.1 Flash')
  expect(modelName('opencode/deepseek-v4.1-flash-free')).toBe('DeepSeek V4.1 Flash (free)')
  expect(ago(3 * 3600_000)).toBe('3h')
  expect(ago((3 * 1440 + 14 * 60) * 60_000)).toBe('3d 14h')
})

test('every csa job opens its details, and an agent of the retired viewers is a native row of its own', () => {
  const left = native('relay', { type: 'cli-subagents:cli-subagents-codex', description: 'Sol 6.2 high · edit · csa panel data logic', model: 'claude-haiku-5-5' })
  const codex = { ...job, job_id: 'sol', runtime: 'codex', model: 'gpt-6.2-sol', effort: 'high', title: 'Fill the quota windows' }
  const { running } = agentRows([left], [codex, job], now * 1000)
  expect(running).toHaveLength(3)
  const row = running.find(r => r.key === 'job-sol')!
  expect(row.title).toBe('Fill the quota windows')
  expect(row.meta).toBe('Sol 6.2 high · Codex (free)')
  expect(row.line).toBe(job.heartbeat)
  expect(row.open).toEqual({ kind: 'peek', jobId: 'sol', remote: false })
  expect(running.find(r => r.key === 'native-relay')!.open).toEqual({ kind: 'view', agentId: 'relay' })
})

test('only local waiting jobs need answers, remote reservations stay pending', () => {
  for (const backend of ['cloud', 'ssh', 'codespace', 'local', undefined] as const) {
    const remote = backend !== undefined && backend !== 'local'
    const waiting = { ...job, backend, state: 'waiting' }
    const row = agentRows([], [waiting], now * 1000).running[0]!
    expect(row.status).toBe(remote ? 'pending' : 'needs an answer')
    expect(row.tone).toBe('warning')
  }
})

test('finished rows carry outcome and duration, never a heartbeat', () => {
  const done = { ...job, job_id: 'done', state: 'done', outcome: 'success', duration_seconds: 2520, heartbeat: 'Codex: running "C:\\\\x.exe"' }
  const limited = { ...job, job_id: 'limit', state: 'failed', outcome: 'usage_limit', duration_seconds: 240 }
  const { finished } = agentRows([native('n1', { status: 'completed' })], [done, limited], now * 1000)
  const row = finished.find(r => r.key === 'job-done')!
  expect(row.status).toBe('done')
  expect(row.line).toBe(null)
  expect(row.meta).toContain('· 42m')
  expect(finished.find(r => r.key === 'job-limit')!.status).toBe('hit usage limit')
  expect(finished.find(r => r.key === 'native-n1')!.open).toEqual({ kind: 'view', agentId: 'n1' })
})

test('continuations use the newest run and total the chain duration and cost', () => {
  const origin = { ...job, job_id: 'origin', state: 'failed', outcome: 'failed', session_id: 'other',
    started_at: now - 900, duration_seconds: 300, cost: { usd: 1.25, kind: 'billed' } as const }
  const middle = { ...origin, job_id: 'middle', continues: 'origin', started_at: now - 60, duration_seconds: 120, cost: null }
  const latest = { ...job, job_id: 'latest', continues: 'middle', session_id: 'me', started_at: now - 60,
    duration_seconds: 60, cost: { usd: 0.25, kind: 'billed' } as const, runtime: 'antigravity',
    model: 'claude-opus-5-5-medium', effort: 'medium' }
  const feed = parseJobs({ jobs: [middle, origin, latest] })!
  const session = sessionJobs(feed, 'me', '/repo')
  expect(session.map(row => row.job_id)).toEqual(['middle', 'origin', 'latest'])
  expect(session.filter(row => row.chain_context).map(row => row.job_id)).toEqual(['middle', 'origin'])
  const { running, finished } = agentRows([], feed, now * 1000)
  expect(running).toHaveLength(1)
  expect(finished).toHaveLength(0)
  expect(running[0]).toMatchObject({
    meta: 'Opus 5.5 medium · Antigravity (free)', continuation: 'continued ×2 · 8m · $1.50',
    status: '1m', line: latest.heartbeat, open: { kind: 'peek', jobId: 'latest' },
  })
  const done = { ...latest, state: 'done', outcome: 'success', model: 'gemini-4-neon-high', effort: 'high' }
  const completed = agentRows([], [origin, done, middle], now * 1000).finished
  expect(completed).toHaveLength(1)
  expect(completed[0]).toMatchObject({
    meta: 'Gemini 4 Neon high · Antigravity (free)', continuation: 'continued ×2 · 8m · $1.50',
    status: 'done', line: null, sortAt: now * 1000,
  })
})

test('a job card names the account, its plan and that the job is a separate process', () => {
  const meta = (extra: Record<string, unknown>) => agentRows([], [{ ...job, ...extra }], now * 1000).running[0]!.meta
  const parsed = parseJobs({ jobs: [{ ...job, account_plan: 'max-20x plan' }] })
  expect(parsed).not.toBe(null)
  expect(meta({ account: 'work', account_plan: 'max-20x plan' }))
    .toBe('DeepSeek V4.1 Flash (free) max · OpenCode (work, max-20x plan), separate process')
  expect(meta({ account: 'primary', account_plan: null })).toBe('DeepSeek V4.1 Flash (free) max · OpenCode (primary), separate process')
  expect(meta({})).toBe('DeepSeek V4.1 Flash (free) max · OpenCode (free)')
})

test('usage hides key-only accounts and treats a passed timestamped reset as refreshing', () => {
  const feed = {
    accounts: [
      ...usage.accounts,
      { ...usage.accounts[0]!, runtime: 'claude', account: 'api-key', label: 'api-key', kind: 'api', windows: [] },
      { ...usage.accounts[0]!, runtime: 'claude', account: 'primary', label: null, plan: 'plan unknown',
        checked_at: now - 61, updated_at: now - 61,
        windows: [{ name: '5h', group: null, left_percent: 75, resets_at: now - 60 }] },
    ],
    spend: [...usage.spend, { account: 'api-key', period: '36500d', used_usd: 12, cap_usd: 100 }],
  }
  const view = usageView(parseUsage(feed), [{ kind: 'five_hour', percent: 6, resetsAt: new Date((now + 3600) * 1000).toISOString() }], now * 1000)
  expect(view.sections.map(s => s.key)).toEqual(['claude', 'codex', 'neon', 'key:DeepSeek (OpenRouter)', 'other'])
  const claude = view.sections[0]!.items.filter(item => item.kind === 'row')
  expect(claude.map(item => item.name)).toEqual(['This app', 'CLI seat'])
  const seat = claude[1]!
  expect(seat.kind === 'row' && seat.five).toEqual({ left: null, reset: 'refreshing' })
  expect(seat.plan).toBe(null)
  const codex = view.sections[1]!.items[0]!
  expect(codex.kind === 'row' && [codex.name, codex.plan, codex.note]).toEqual(['Main', 'Pro', '1/8 jobs · updated 2h 46m ago'])
  expect(view.sections[2]!.items.map(item => item.kind)).toEqual(['row'])
  expect(view.tightest).toEqual({ name: 'Codex Main', window: 'weekly', left: 10, reset: '3d 11h' })
})

test('usage shows occupancy per seat, keeping the old capacity label when counts are absent', () => {
  const seat = fullUsage.accounts[0]!
  const { running_jobs: _, ...legacy } = usage.accounts[0]!
  const accounts = [
    { ...seat, running_jobs: 2, max_jobs: 3 },
    { ...seat, account: 'second', running_jobs: 0, max_jobs: 6 },
    legacy,
    { ...legacy, account: 'spare', running_jobs: 1, max_jobs: 4 },
  ]
  const rows = usageView(parseUsage({ accounts, spend: [] }), [], now * 1000)
    .sections.flatMap(section => section.items).filter(item => item.kind === 'row')
  const note = (name: string) => rows.find(row => row.name === name)?.note
  expect(note('CLI seat')).toBe('2/3 jobs · checked <1m ago')
  expect(note('second')).toBe('0/6 jobs · checked <1m ago')
  expect(note('Fable')).toBe(null)
  expect(note('Main')).toBe('up to 8 jobs · updated 2h 46m ago')
  expect(note('spare')).toContain('1/4 jobs')
  expect(parseUsage({ accounts: [{ ...seat, running_jobs: 'two' }], spend: [] })).toBe(null)
})

test('usage puts important pools first and leaves muted pools out of the closest-limit summary', () => {
  const view = usageView({ ...fullUsage, accounts: [...fullUsage.accounts].reverse() }, [], now * 1000)
  expect(view.sections.map(section => [section.key, section.muted])).toEqual([
    ['claude', false], ['codex', false], ['neon', false], ['key:DeepSeek (OpenRouter)', false], ['agy-claude', true], ['other', true],
  ])
  expect(view.sections.map(section => section.items.map(item => item.kind === 'row' ? item.name : item.label))).toEqual([
    ['This app', 'CLI seat', 'Fable'], ['Main'], ['agy-2', 'secondary'],
    ['This month', 'This week · soft cap'], ['agy-2', 'secondary'],
    ['spare · Luna', 'api-key · 7 days', 'api-key · all time'],
  ])
  expect(view.tightest?.name).toBe('Codex Main')
  const seat = fullUsage.accounts[0]!
  const untimestamped = usageView({ accounts: [{ ...seat, checked_at: null }], spend: [] }, [], now * 1000)
  expect(untimestamped.sections[0]!.items[1]).toMatchObject({ week: null })
  expect(untimestamped.tightest).toBe(null)
})

test('usage treats the main login as such under any name', () => {
  const rename = (account: Record<string, unknown>) => account.account === 'primary'
    ? { ...account, account: 'main-seat', primary: true } : account
  const plain = usageView(parseUsage(fullUsage)!, [], now * 1000)
  const renamed = usageView(parseUsage({ ...fullUsage, accounts: fullUsage.accounts.map(rename) })!, [], now * 1000)
  expect(JSON.stringify(renamed).replaceAll('main-seat', 'primary')).toBe(JSON.stringify(plain))
})

test('usage shows extra subscription seats under the CLI seat with its refresh notes', () => {
  type Reading = Pick<Account, 'updated_at' | 'checked_at' | 'check_failed'>
  const seat = (account: string, plan: string, extra: Reading) => ({
    runtime: 'claude', account, plan, state: 'ok', cooldown_until: null, running_jobs: 0, max_jobs: 2,
    source: 'claude /usage', label: account, check_failed: false,
    windows: [
      { name: '5h', group: null, left_percent: 80, resets_at: now + 7200 },
      { name: 'week', group: null, left_percent: 40, resets_at: now + 300000 },
    ],
    ...extra,
  })
  const view = usageView({ accounts: [
    { ...fullUsage.accounts[0]! },
    seat('personal', 'pro', { checked_at: now - 10, updated_at: now - 10 }),
    seat('maxseat', 'max', { checked_at: now - 4000, updated_at: now - 4000, check_failed: true }),
    seat('teamseat', 'team', { checked_at: now - 4000, updated_at: now - 4000 }),
  ], spend: [] }, [], now * 1000)
  const claude = view.sections.find(section => section.key === 'claude')!
  // Right under the CLI seat (and its nested Fable row), each under its own name.
  expect(claude.items.map(item => item.kind === 'row' ? item.name : item.label))
    .toEqual(['This app', 'CLI seat', 'Fable', 'personal', 'maxseat', 'teamseat'])
  const pro = claude.items.find(item => item.kind === 'row' && item.name === 'personal')!
  expect(pro.kind === 'row' && pro.plan).toBe('Pro')
  expect(pro.kind === 'row' && pro.five).toEqual({ left: 80, reset: '2h' })
  expect(pro.kind === 'row' && pro.week?.left).toBe(40)
  expect(pro.kind === 'row' && pro.note).toContain('checked <1m ago')
  expect(pro.kind === 'row' && pro.note).not.toContain('refresh failed')
  const expired = claude.items.find(item => item.kind === 'row' && item.name === 'maxseat')!
  expect(expired.kind === 'row' && expired.plan).toBe('Max')
  expect(expired.kind === 'row' && expired.note).toContain('refresh failed')
  expect(expired.kind === 'row' && expired.five).toBeNull()
  const stale = claude.items.find(item => item.kind === 'row' && item.name === 'teamseat')!
  expect(stale.kind === 'row' && stale.note).toContain('figures expired')
  expect(stale.kind === 'row' && stale.five).toBeNull()
  // The extra seats are not filed under Other accounts.
  expect(view.sections.find(section => section.key === 'other')?.items ?? []).toEqual([])
})

test('usage leaves out an account that is turned off, but not a main login', () => {
  const off = (account: string, extra: Record<string, unknown> = {}) => ({
    runtime: 'claude', account, plan: null, state: 'disabled', cooldown_until: null, running_jobs: 0, max_jobs: 2,
    source: null, label: account, updated_at: null, windows: [], ...extra,
  })
  const view = usageView({ accounts: [off('trial'), off('main', { primary: true, checked_at: null })], spend: [] }, [], now * 1000)
  const names = view.sections.flatMap(section => section.items).map(item => item.kind === 'row' ? item.name : item.label)
  expect(names).toEqual(['This app', 'main'])
})

test('spend over its cap stands out, and app windows convert percent used', () => {
  const view = usageView({ accounts: [], spend: [{ account: 'router', period: 'week', used_usd: 24.5, cap_usd: 20, label: 'router · this week', over_cap: true, source: 'openrouter', section: 'Router key' }] }, [], now * 1000)
  expect(view.sections[1]!.items[0]).toMatchObject({ isOver: true, detail: '$24.50 of $20.00 · $4.50 over' })
  expect(appRow([
    { kind: 'five_hour', percent: 40, resetsAt: new Date((now + 7200) * 1000).toISOString() },
    { kind: 'seven_day', percent: 100, resetsAt: null },
  ], now * 1000)).toMatchObject({ five: { left: 60, reset: '2h' }, week: { left: 0, reset: null } })
})

test('the cost adds the session to its jobs by model and labels billed, estimated and missing figures', () => {
  const jobs = [
    { ...job, job_id: 'a', model: 'gpt-6.2-sol', cost: { usd: 6.2, kind: 'api_estimate' as const } },
    { ...job, job_id: 'b', model: 'gpt-6.2-sol', cost: { usd: null, kind: 'none' as const } },
    { ...job, job_id: 'c', model: 'deepseek/deepseek-v4.1-flash-1017', cost: { usd: 1.12, kind: 'billed' as const } },
    { ...job, job_id: 'd', model: 'gemini-4-neon-high', cost: { usd: null, kind: 'none' as const } },
    { ...job, job_id: 'e', model: 'gemini-4-neon-high' },
    { ...job, job_id: 'f', model: 'gpt-6.2-sol', cost: { usd: 0.25, kind: 'billed' as const } },
  ]
  const agent = native('n1', { model: 'claude-haiku-5-5', cost: { usd: 0.5 } })
  const missing = native('n2', { model: 'gemini-4-neon-high' })
  const cost = costSummary(10, 'claude-opus-5-5', [agent, missing], jobs)
  expect(cost.total?.toFixed(2)).toBe('17.57')
  expect(cost.models.flatMap(entry => entry.amounts.map(amount => [entry.model, amount.usd, amount.kind]))).toEqual([
    ['Opus 5.5', 9.5, 'api_estimate'],
    ['Sol 6.2', 6.2, 'api_estimate'],
    ['Sol 6.2', 0.25, 'billed'],
    ['DeepSeek V4.1 Flash', 1.12, 'billed'],
    ['Haiku 5.5', 0.5, 'api_estimate'],
  ])
  expect(cost.models.map(entry => [entry.model, entry.missingJobs, entry.missingAgents])).toEqual([
    ['Opus 5.5', 0, 0], ['Sol 6.2', 1, 0], ['DeepSeek V4.1 Flash', 0, 0], ['Haiku 5.5', 0, 0], ['Gemini 4 Neon', 2, 1],
  ])
  expect(costSummary(0.25, 'claude-opus-5-5', [agent], []).total).toBe(0.25)
  expect(costSummary(null, null, [], []).total).toBe(null)
})

test('data readers reject malformed JSON shapes and accept empty CLI lists and older feeds', () => {
  expect(parseJobs({ generated_at: now, jobs: [job] })).toEqual([job])
  expect(parseJobs({ jobs: [{ ...job, started_at: 'yesterday' }] })).toBe(null)
  expect(parseJobs({ jobs: [{ ...job, job_id: '--help' }] })).toBe(null)
  expect(parseJobs({ jobs: [{ ...job, cost: { usd: 1, kind: 'free money' } }] })).toBe(null)
  expect(parseJobs({ jobs: [{ ...job, backend: 'unrelated' }] })).toBe(null)
  expect(parseJobs({ jobs: [{ ...job, read_only: 'false' }] })).toBe(null)
  expect(parseJobs({ jobs: [] })).toEqual([])
  expect(parseUsage(usage)).toEqual({ accounts: usage.accounts, spend: usage.spend })
  expect(parseUsage({ ...usage, accounts: [{ ...usage.accounts[0], windows: null }] })).toBe(null)
  expect(parseUsage({ accounts: [], spend: [] })).toEqual({ accounts: [], spend: [] })
})

test('peek projects the selected job details and rejects unrelated or malformed reports', () => {
  expect(parsePeek(peek, job.job_id)).toEqual({
    state: 'running', outcome: null, model: peek.worker_model, now: peek.now, message: null,
    tools: ['Bash · Run the unit tests · (done) · 4 tests passed'],
    lastNote: peek.last_note, lastMessage: peek.last_message,
  })
  expect(parsePeek({ ...peek, thread_id: 'private value' }, job.job_id)?.threadId).toBeUndefined()
  expect(parsePeek(peek, 'wrong-job')).toBe(null)
  expect(parsePeek({ ...peek, tool_calls: null }, job.job_id)).toBe(null)
})

test('each finished outcome reads as done, failed, a usage limit or a cancel', () => {
  const ended = (outcome: string) => ({ ...job, job_id: `o-${outcome.replace(/_/g, '-')}`, state: 'done', outcome, duration_seconds: 60 })
  const outcomes = ['success', 'usage_limit', 'cancelled', 'failed']
  const { finished } = agentRows([
    native('ok', { status: 'completed' }), native('broke', { status: 'failed' }), native('stopped', { status: 'killed' }),
  ], outcomes.map(ended), now * 1000)
  const by = (key: string) => finished.find(row => row.key === key)!
  const seen = (key: string) => [by(key).status, by(key).result]
  expect(seen('job-o-success')).toEqual(['done', 'done'])
  expect(seen('job-o-usage-limit')).toEqual(['hit usage limit', 'limit'])
  expect(seen('job-o-cancelled')).toEqual(['cancelled', 'cancelled'])
  expect(seen('job-o-failed')).toEqual(['failed', 'failed'])
  expect(seen('native-ok')).toEqual(['done', 'done'])
  expect(seen('native-broke')).toEqual(['failed', 'failed'])
  expect(seen('native-stopped')).toEqual(['stopped', 'cancelled'])
  // A running row has no result: its status stays the default colour.
  expect(agentRows([native('live')], [job], now * 1000).running.every(row => row.result === undefined)).toBe(true)
})

test('a csa job counts as active while queued, running or waiting on an answer, never once ended', () => {
  // The feed (peek.py `_job_row`) writes `running` for a worker inside a long command, `starting`
  // included, and `waiting` for one with an open question.
  for (const state of ['queued', 'running', 'waiting']) expect(activeJob({ ...job, state })).toBe(true)
  for (const state of ['done', 'failed', 'cancelled', 'paused']) expect(activeJob({ ...job, state })).toBe(false)
})

test('refresh after cancellation retires controls even when the feed stopped at pause', () => {
  const paused = { state: 'paused', outcome: 'paused' }
  const cancelled = { state: 'done', outcome: 'cancelled' }
  const fresh = detailStatus(cancelled, paused)
  expect(fresh).toEqual(cancelled)
  expect(jobControls(fresh.state, fresh.outcome)).toEqual({ pause: false, resume: false, cancel: false })
  expect(detailStatus({ state: 'running', outcome: null }, paused)).toEqual(paused)
  expect(detailStatus(paused, cancelled)).toEqual(cancelled)
  expect(detailStatus(null, paused)).toEqual(paused)
})

test('controls follow the job\'s state: pause and cancel while it runs, resume a paused, usage-limited or errored job, none once cancelled or done', () => {
  expect(jobControls('running')).toEqual({ pause: true, resume: false, cancel: true })
  expect(jobControls('waiting')).toEqual({ pause: true, resume: false, cancel: true })
  expect(jobControls('queued')).toEqual({ pause: true, resume: false, cancel: true })
  expect(jobControls('paused', 'paused')).toEqual({ pause: false, resume: true, cancel: true })
  expect(jobControls('paused')).toEqual({ pause: false, resume: true, cancel: true })
  expect(jobControls('done', 'usage_limit')).toEqual({ pause: false, resume: true, cancel: false })
  expect(jobControls('failed', 'failed')).toEqual({ pause: false, resume: true, cancel: false })
  expect(jobControls('failed')).toEqual({ pause: false, resume: true, cancel: false })
  expect(jobControls('done', 'timeout')).toEqual({ pause: false, resume: true, cancel: false })
  expect(jobControls('cancelled', 'cancelled')).toEqual({ pause: false, resume: false, cancel: false })
  expect(jobControls('done', 'success')).toEqual({ pause: false, resume: false, cancel: false })
  expect(jobControls('done')).toEqual({ pause: false, resume: false, cancel: false })
  expect(jobControls(null)).toEqual({ pause: false, resume: false, cancel: false })
  // The state wins over a stale outcome read beside it: a paused outcome resurrects nothing on a
  // cancelled, done or active job, and a cancelled outcome does not hide a paused job's controls.
  const none = { pause: false, resume: false, cancel: false }
  const resumeOnly = { pause: false, resume: true, cancel: false }
  expect(jobControls('cancelled', 'paused')).toEqual(none)
  expect(jobControls('paused', 'cancelled')).toEqual({ pause: false, resume: true, cancel: true })
  expect(jobControls('running', 'paused')).toEqual({ pause: true, resume: false, cancel: true })
  expect(jobControls('waiting', 'cancelled')).toEqual({ pause: true, resume: false, cancel: true })
  expect(jobControls('done', 'paused')).toEqual(none)
  expect(jobControls('success', 'paused')).toEqual(none)
  expect(jobControls('failed', 'paused')).toEqual(resumeOnly)
  // With no known state the outcome decides, as before.
  expect(jobControls(null, 'paused')).toEqual({ pause: false, resume: true, cancel: true })
  expect(jobControls(null, 'usage_limit')).toEqual(resumeOnly)
  expect(jobControls(undefined, 'timeout')).toEqual(resumeOnly)
  expect(jobControls(null, 'cancelled')).toEqual(none)
  expect(jobControls(null, 'success')).toEqual(none)
})

test('a job row follows its state over a stale outcome: cancelled, done, failed and successful jobs are not paused, paused is not cancelled, running is not paused', () => {
  const row = (state: string, outcome: string, id: string) => ({ ...job, job_id: id, state, outcome, duration_seconds: 60 })
  const { running, finished } = agentRows([], [
    row('cancelled', 'paused', 'st-cancelled-paused'),
    row('paused', 'cancelled', 'st-paused-cancelled'),
    row('paused', 'paused', 'st-paused'),
    row('done', 'paused', 'st-done-paused'),
    row('failed', 'paused', 'st-failed-paused'),
    row('success', 'paused', 'st-success-paused'),
    row('failed', 'usage_limit', 'st-failed-limit'),
    row('running', 'paused', 'st-running-paused'),
  ], now * 1000)
  const seen = (key: string) => {
    const found = finished.find(r => r.key === key)!
    return [found.status, found.result]
  }
  expect(seen('job-st-cancelled-paused')).toEqual(['cancelled', 'cancelled'])
  expect(seen('job-st-paused-cancelled')).toEqual(['paused', 'paused'])
  expect(seen('job-st-paused')).toEqual(['paused', 'paused'])
  expect(seen('job-st-done-paused')).toEqual(['done', 'done'])
  expect(seen('job-st-failed-paused')).toEqual(['failed', 'failed'])
  expect(seen('job-st-success-paused')).toEqual(['done', 'done'])
  // The feed writes a usage-limited job as state `failed` with outcome `usage_limit`; it stays a limit.
  expect(seen('job-st-failed-limit')).toEqual(['hit usage limit', 'limit'])
  const live = running.find(r => r.key === 'job-st-running-paused')!
  expect(live.result).toBe(undefined)
  expect(live.status).not.toBe('paused')
})

const feed = {
  job_id: job.job_id, cursor: 'c2', reset: false, running: true, state: 'running', outcome: null,
  heartbeat: 'DeepSeek: thinking', heartbeat_at: now, steps: 3, elapsed_seconds: 40,
  items: [
    { kind: 'thinking', text: 'The parser drops the timezone.', offset: 10 },
    { kind: 'step', text: 'tool: Bash · python -m pytest -q', offset: 90 },
    { kind: 'message', text: 'Two tests fail; fixing the parser next.', offset: 160 },
    { kind: 'note', text: 'Halfway: parser fixed.', id: 'a1b2' },
  ],
  skipped: 0, open_questions: [],
}

test('the live feed reads each item and the cursor, and rejects another job or a malformed read', () => {
  expect(parseFeed(feed, job.job_id)).toEqual({
    cursor: 'c2', reset: false, running: true, state: 'running', outcome: null, heartbeat: 'DeepSeek: thinking', skipped: 0,
    items: [
      { kind: 'thinking', text: 'The parser drops the timezone.' },
      { kind: 'step', text: 'tool: Bash · python -m pytest -q' },
      { kind: 'message', text: 'Two tests fail; fixing the parser next.' },
      { kind: 'note', text: 'Halfway: parser fixed.' },
    ],
  })
  expect(parseFeed(feed, 'other')).toBe(null)
  expect(parseFeed({ ...feed, cursor: 7 }, job.job_id)).toBe(null)
  expect(parseFeed({ ...feed, items: null }, job.job_id)).toBe(null)
  // A kind a newer csa adds reads as a notice; an item without text is left out.
  expect(parseFeed({ ...feed, items: [{ kind: 'plan', text: 'step 1' }, { kind: 'step' }] }, job.job_id)!.items)
    .toEqual([{ kind: 'notice', text: 'step 1' }])
})

test('live reads append in order, a reset starts over, items left out are named, and the newest 200 stay', () => {
  const first = appendLive(null, parseFeed(feed, job.job_id)!)
  expect(first.items.map(item => [item.n, item.kind])).toEqual([[0, 'thinking'], [1, 'step'], [2, 'message'], [3, 'note']])
  expect(first).toMatchObject({ cursor: 'c2', running: true, heartbeat: 'DeepSeek: thinking', next: 4 })
  const quiet = appendLive(first, { ...parseFeed(feed, job.job_id)!, cursor: 'c3', items: [], heartbeat: null })
  expect(quiet.items).toHaveLength(4)
  expect(quiet.heartbeat).toBe(null)
  const later = appendLive(first, { ...parseFeed(feed, job.job_id)!, cursor: 'c3', skipped: 5,
    items: [{ kind: 'message', text: 'Done.' }], running: false, state: 'done' })
  expect(later.items.slice(4).map(item => [item.n, item.text])).toEqual([[4, '5 earlier items not shown'], [5, 'Done.']])
  expect(later).toMatchObject({ cursor: 'c3', running: false, state: 'done' })
  const reset = appendLive(later, { ...parseFeed(feed, job.job_id)!, reset: true, items: [{ kind: 'step', text: '$ ls' }] })
  expect(reset.items.map(item => item.text)).toEqual(['$ ls'])
  const many = Array.from({ length: 250 }, (_, i) => ({ kind: 'step' as const, text: `step ${i}` }))
  const kept = appendLive(first, { ...parseFeed(feed, job.job_id)!, items: many })
  expect(kept.items).toHaveLength(200)
  expect(kept.items.at(-1)!.text).toBe('step 249')
  expect(kept.failed).toBe(undefined)
})

test('a job this session started that stopped is named once; helpers, context and jobs already ended are not', () => {
  const running = { ...job, job_id: 'mine', session_id: 'me' }
  const helper = { ...job, job_id: 'helper', parent_job: 'mine' }
  const context = { ...job, job_id: 'context', chain_context: true }
  const before = [running, helper, context, { ...job, job_id: 'old', state: 'done' }]
  const after = [{ ...running, state: 'done', outcome: 'success' }, { ...helper, state: 'done' }, { ...context, state: 'done' },
    { ...job, job_id: 'old', state: 'done' }]
  expect(endedJobs(before, after).map(row => row.job_id)).toEqual(['mine'])
  expect(endedJobs(null, after)).toEqual([])
  expect(endedJobs(before, before)).toEqual([])
  // Waiting on an answer is no end.
  expect(endedJobs(before, [{ ...running, state: 'waiting' }])).toEqual([])
})

test('usage files accounts by their config, not by their names', () => {
  const view = usageView({
    accounts: [
      { ...usage.accounts[0]!, runtime: 'claude', account: 'deepseek', label: 'deepseek', kind: 'subscription', checked_at: null,
        windows: [{ name: 'week', group: null, left_percent: 50, resets_at: now + 1000 }] },
      { ...usage.accounts[0]!, runtime: 'codex', account: 'codex-2', label: 'codex-2', plan: 'free', windows: [] },
      { ...usage.accounts[0]!, runtime: 'claude', account: 'my-router', label: 'my-router', kind: 'openrouter', windows: [] },
    ],
    spend: [
      { account: 'my-router', period: 'month', used_usd: 1, cap_usd: 10, source: 'openrouter', section: 'My key' },
      { account: 'deepseek', period: 'week', used_usd: 1, cap_usd: 10, source: 'openrouter' },
    ],
  }, [], now * 1000)
  expect(view.sections.map(s => s.key)).toEqual(['claude', 'key:My key', 'other'])
  const names = view.sections.flatMap(s => s.items.map(item => item.kind === 'row' ? item.name : item.label))
  expect(names).toContain('codex-2')
  expect(names).not.toContain('codex-2 · Luna')
  expect(names).not.toContain('my-router')
})
