import { expect, test } from 'claude-code/testing'
import type { AgentInfo } from 'claude-code'

import {
  activeJob, agentRows, ago, appRow, cleanTitle, costSummary, modelName, parseJobs, parsePeek, parseUsage,
  relayJobId, sessionJobs, tidyLine, usageView,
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
  const matched = sessionJobs([job, local, foreign, finished, helper], 'me', 'c:/GitHub/demo-app/')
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
  expect(modelName('gemini-4-neon-medium')).toBe('Gemini 4 Neon')
  expect(modelName('deepseek/deepseek-v4.1-flash-1017')).toBe('DeepSeek V4.1 Flash')
  expect(modelName('opencode/deepseek-v4.1-flash-free')).toBe('DeepSeek V4.1 Flash (free)')
  expect(ago(3 * 3600_000)).toBe('3h')
  expect(ago((3 * 1440 + 14 * 60) * 60_000)).toBe('3d 14h')
})

test('a viewer relay and its csa job are one row with the job model, title and heartbeat, opening the transcript', () => {
  const relay = native('relay', { type: 'cli-subagents:cli-subagents-codex', description: 'Sol 6.2 high · edit · csa panel data logic', model: 'claude-haiku-5-5' })
  const codex = { ...job, job_id: 'sol', runtime: 'codex', model: 'gpt-6.2-sol', effort: 'high', title: 'Fill the quota windows' }
  const { running } = agentRows([relay], [codex, job], { relay: 'sol' }, now * 1000)
  expect(running).toHaveLength(2)
  const row = running.find(r => r.key === 'job-sol')!
  expect(row.title).toBe('Fill the quota windows')
  expect(row.meta).toBe('Sol 6.2 high · Codex (free)')
  expect(row.line).toBe(job.heartbeat)
  expect(row.open).toEqual({ kind: 'view', agentId: 'relay' })
  // A job without a viewer opens its details.
  expect(running.find(r => r.key === `job-${job.job_id}`)!.open).toEqual({ kind: 'peek', jobId: job.job_id })
  // A relay spawned before the mod loaded matches by runtime and start time.
  const unrecorded = agentRows([{ ...relay, startTime: 1764999000 * 1000 + 30_000 }], [{ ...codex, started_at: 1764999000 }], {}, now * 1000)
  expect(unrecorded.running).toHaveLength(1)
  expect(relayJobId('view=20261207-143210-sol001')).toBe('20261207-143210-sol001')
  expect(relayJobId('do the task')).toBe(null)
})

test('finished rows carry outcome and duration, never a heartbeat', () => {
  const done = { ...job, job_id: 'done', state: 'done', outcome: 'success', duration_seconds: 2520, heartbeat: 'Codex: running "C:\\\\x.exe"' }
  const limited = { ...job, job_id: 'limit', state: 'failed', outcome: 'usage_limit', duration_seconds: 240 }
  const { finished } = agentRows([native('n1', { status: 'completed' })], [done, limited], {}, now * 1000)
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
  const relay = native('viewer', { type: 'cli-subagents:cli-subagents-opencode' })
  const feed = parseJobs({ jobs: [middle, origin, latest] })!
  const session = sessionJobs(feed, 'me', '/repo')
  expect(session.map(row => row.job_id)).toEqual(['middle', 'origin', 'latest'])
  expect(session.filter(row => row.chain_context).map(row => row.job_id)).toEqual(['middle', 'origin'])
  const { running, finished } = agentRows([relay], feed, { viewer: 'origin' }, now * 1000)
  expect(running).toHaveLength(1)
  expect(finished).toHaveLength(0)
  expect(running[0]).toMatchObject({
    meta: 'Opus 5.5 medium · Antigravity (free)', continuation: 'continued ×2 · 8m · $1.50',
    status: '1m', line: latest.heartbeat, open: { kind: 'peek', jobId: 'latest' },
  })
  const done = { ...latest, state: 'done', outcome: 'success', model: 'gemini-4-neon-high', effort: 'high' }
  const completed = agentRows([], [origin, done, middle], {}, now * 1000).finished
  expect(completed).toHaveLength(1)
  expect(completed[0]).toMatchObject({
    meta: 'Gemini 4 Neon high · Antigravity (free)', continuation: 'continued ×2 · 8m · $1.50',
    status: 'done', line: null, sortAt: now * 1000,
  })
})

test('usage hides key-only accounts and treats a passed timestamped reset as refreshing', () => {
  const feed = {
    accounts: [
      ...usage.accounts,
      { ...usage.accounts[0]!, runtime: 'claude', account: 'api-key', label: 'api-key', windows: [] },
      { ...usage.accounts[0]!, runtime: 'claude', account: 'primary', label: null, plan: 'plan unknown',
        checked_at: now - 61, updated_at: now - 61,
        windows: [{ name: '5h', group: null, left_percent: 75, resets_at: now - 60 }] },
    ],
    spend: [...usage.spend, { account: 'api-key', period: '36500d', used_usd: 12.00, cap_usd: 300 }],
  }
  const view = usageView(parseUsage(feed), [{ kind: 'five_hour', percent: 6, resetsAt: new Date((now + 3600) * 1000).toISOString() }], now * 1000)
  expect(view.sections.map(s => s.key)).toEqual(['claude', 'codex', 'neon', 'deepseek', 'other'])
  const claude = view.sections[0]!.items.filter(item => item.kind === 'row')
  expect(claude.map(item => item.name)).toEqual(['This app', 'CLI seat'])
  const seat = claude[1]!
  expect(seat.kind === 'row' && seat.five).toEqual({ left: null, reset: 'refreshing' })
  expect(seat.plan).toBe(null)
  const codex = view.sections[1]!.items[0]!
  expect(codex.kind === 'row' && [codex.name, codex.plan, codex.note]).toEqual(['Main', 'Pro', 'up to 8 jobs · updated 2h 46m ago'])
  expect(view.sections[2]!.items.map(item => item.kind)).toEqual(['row'])
  expect(view.tightest).toEqual({ name: 'Codex Main', window: 'weekly', left: 10, reset: '3d 11h' })
})

test('usage puts important pools first and leaves muted pools out of the closest-limit summary', () => {
  const view = usageView({ ...fullUsage, accounts: [...fullUsage.accounts].reverse() }, [], now * 1000)
  expect(view.sections.map(section => [section.key, section.muted])).toEqual([
    ['claude', false], ['codex', false], ['neon', false], ['deepseek', false], ['agy-claude', true], ['other', true],
  ])
  expect(view.sections.map(section => section.items.map(item => item.kind === 'row' ? item.name : item.label))).toEqual([
    ['This app', 'CLI seat', 'Fable'], ['Main'], ['agy-2', 'secondary'],
    ['This month', 'This week · soft cap'], ['agy-2', 'secondary'],
    ['codex-2 · Luna', 'api-key · 7 days', 'api-key · all time'],
  ])
  expect(view.tightest?.name).toBe('Codex Main')
  const seat = fullUsage.accounts[0]!
  const untimestamped = usageView({ accounts: [{ ...seat, checked_at: null }], spend: [] }, [], now * 1000)
  expect(untimestamped.sections[0]!.items[1]).toMatchObject({ week: null })
  expect(untimestamped.tightest).toBe(null)
})

test('spend over its cap stands out, and app windows convert percent used', () => {
  const view = usageView({ accounts: [], spend: [{ account: 'deepseek', period: 'week', used_usd: 24.50, cap_usd: 20, label: 'DeepSeek · this week', over_cap: true }] }, [], now * 1000)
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
  expect(parseJobs({ jobs: [] })).toEqual([])
  expect(parseUsage(usage)).toEqual({ accounts: usage.accounts, spend: usage.spend })
  expect(parseUsage({ ...usage, accounts: [{ ...usage.accounts[0], windows: null }] })).toBe(null)
  expect(parseUsage({ accounts: [], spend: [] })).toEqual({ accounts: [], spend: [] })
})

test('peek projects the selected job details and rejects unrelated or malformed reports', () => {
  expect(parsePeek(peek, job.job_id)).toEqual({
    state: 'running', model: peek.worker_model, now: peek.now, message: null,
    tools: ['Bash · Run the unit tests · (done) · 4 tests passed'],
    lastNote: peek.last_note, lastMessage: peek.last_message,
  })
  expect(parsePeek(peek, 'wrong-job')).toBe(null)
  expect(parsePeek({ ...peek, tool_calls: null }, job.job_id)).toBe(null)
})

test('each finished outcome reads as done, failed, a usage limit or a cancel', () => {
  const ended = (outcome: string) => ({ ...job, job_id: `o-${outcome.replace(/_/g, '-')}`, state: 'done', outcome, duration_seconds: 60 })
  const outcomes = ['success', 'usage_limit', 'cancelled', 'failed']
  const { finished } = agentRows([
    native('ok', { status: 'completed' }), native('broke', { status: 'failed' }), native('stopped', { status: 'killed' }),
  ], outcomes.map(ended), {}, now * 1000)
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
  expect(agentRows([native('live')], [job], {}, now * 1000).running.every(row => row.result === undefined)).toBe(true)
})

test('a csa job counts as active while queued, running or waiting on an answer, never once ended', () => {
  // The feed (peek.py `_job_row`) writes `running` for a worker inside a long command, `starting`
  // included, and `waiting` for one with an open question.
  for (const state of ['queued', 'running', 'waiting']) expect(activeJob({ ...job, state })).toBe(true)
  for (const state of ['done', 'failed', 'cancelled']) expect(activeJob({ ...job, state })).toBe(false)
})

// The owner's Agents pane of 2026-12-08 showed "Haiku 5.5 xhigh · ... · cli-subagents:cli-subagents-codex":
// a relay for a Codex job of another session, absent from this session's feed.
test('a relay whose job is not listed shows the model and runtime its description names, never its own', () => {
  const relay = native('relay', { type: 'cli-subagents:cli-subagents-codex', model: 'claude-haiku-5-5',
    description: 'Sol 6.2 xhigh · edit · logging core and DevTest' })
  const { running } = agentRows([relay], [], { relay: '20261208-170518-df36f0' }, now * 1000)
  expect(running).toHaveLength(1)
  expect(running[0]!.meta).toBe('Sol 6.2 xhigh · Codex')
  expect(running[0]!.title).toBe('Logging core and DevTest')
  const plain = agentRows([{ ...relay, description: 'watch a job' }], [], {}, now * 1000).running[0]!
  expect(plain.meta).toBe('Codex · Codex')
  expect(plain.meta).not.toContain('Haiku')
})
