// Adapted from desktop-statusline 0.2.1, Copyright (c) 2026 George Liu.
// The upstream MIT license is in this directory.
import { atom, read, update } from 'claude-code'
import type { AgentInfo, EngineInterface, ModelUsage, ProcessRunResult, Register, RenderInput, Timer } from 'claude-code'

import type { Job, JobControlVerb, Limit, Peek, QuotaReading, Reading, Snapshot, WorkflowRun } from '../../types'
import {
  activeAgent, activeJob, agentRows, ago, appendLive, appRow, canControl, cleanTitle, combinedCost, costSummary, endedJobs, jobLocation, jobRow, modelName,
  parseFeed, parseJobs, parsePeek, parseUsage, readOnlyJob, sessionJobs, usageView, windowLabel, workflowActive,
} from './data'
import type { AgentRow } from './data'
import { agentsPane, band, detailPane, splitMeta, spendPane, usagePane } from './views'

const snapshot = atom({ plugin: 'cli-subagents', key: 'snap' } as const, null)
const warned = atom({ plugin: 'cli-subagents', key: 'warned' } as const, [])
const lastTurn = atom({ plugin: 'cli-subagents', key: 'lastTurn' } as const, null)
const compactions = atom({ plugin: 'cli-subagents', key: 'compactions' } as const, null)
const workflowRuns = atom({ plugin: 'cli-subagents', key: 'runTally' } as const, {})
// An agent out this long without an answer stops counting as active: one killed without an
// answer, or a remote one, whose answer never reaches this session.
const AGENT_STALE_MS = 60 * 60_000
const MAX_RUNS = 20
// Answers from subagent loops that matched no tracked run yet: a fast workflow agent can answer
// before its spawn hook has recorded it. Newest last, a few kept.
const early = new Map<string, 'done' | 'failed'>()
const EARLY_MAX = 50

// Server tools (web search, advisor, ...) the API ran inside the main loop's current turn.
let serverTurnId: string | null = null
let serverTools: Record<string, number> = {}

const REFRESH_MS = 60_000
const WARN_AT = [95, 80]
const tokens = (n: number) =>
  n >= 1_000_000 ? `${+(n / 1_000_000).toFixed(1)}M` : n >= 1000 ? `${Math.round(n / 1000)}k` : `${n}`

const until = (iso: string, now: number) => {
  const minutes = Math.max(0, Math.round((Date.parse(iso) - now) / 60_000))
  if (minutes < 60) return `${minutes}m`
  if (minutes < 1440) return `${Math.floor(minutes / 60)}h ${minutes % 60}m`
  return `${Math.floor(minutes / 1440)}d ${Math.floor((minutes % 1440) / 60)}h`
}

const elapsed = (ms: number) => {
  const s = Math.round(ms / 1000)
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
}

const cacheHit = (u: ModelUsage) => {
  const input = u.input_tokens + u.cache_creation_input_tokens + u.cache_read_input_tokens
  return input === 0 ? null : Math.round((u.cache_read_input_tokens / input) * 100)
}

const isOnDesktop = async ($: EngineInterface) => (await $.session.surfaces()).includes('desktop')

const warn = async ($: EngineInterface, limits: Limit[], now: number) => {
  const seen = await read($, warned)
  const fresh: string[] = []

  for (const limit of limits) {
    const threshold = WARN_AT.find(t => limit.percent >= t)
    const key = `${limit.kind}@${threshold}@${limit.resetsAt}`
    if (threshold === undefined || seen.includes(key)) continue

    fresh.push(key)
    const resets = limit.resetsAt ? ` · resets in ${until(limit.resetsAt, now)}` : ''
    const text = `${windowLabel(limit.kind)} usage limit at ${limit.percent}%${resets}`
    // A system notification where the person's channel delivers one; the toast otherwise.
    if (!(await $.ui.notify(text, { title: 'Usage limit' })).isSent) $.ui.toast(text, { timeoutMs: 8000 })
  }

  if (fresh.length > 0) await update($, warned, s => [...s, ...fresh].slice(-50))
}

const refresh = async ($: EngineInterface) => {
  if (!(await isOnDesktop($))) return

  const [usage, now, agents, prompts, tracked] = await Promise.all([
    // A local estimate (no API calls), asked for only its compaction window.
    $.session.usage({ breakdown: 'summary' }),
    $.clock.now(),
    $.agent.list(),
    $.session.turns(),
    read($, workflowRuns),
  ])
  // `$.agent.list()` leaves a workflow's agents out, so runs are counted from their own spawn and
  // turn.complete events while any agent is active and the run is not stale.
  const runs: WorkflowRun[] = []
  for (const [runId, run] of Object.entries(tracked)) {
    const active = Object.entries(run.active).flatMap(([id, entry]) => {
      const agent = typeof entry === 'number' ? { at: entry, name: 'Workflow agent', model: 'model unavailable' } : entry
      return now - agent.at <= AGENT_STALE_MS ? [[id, agent] as const] : []
    })
    if (active.length === 0) continue
    runs.push({ runId, total: active.length + run.done + run.failed, active: Object.fromEntries(active), done: run.done, failed: run.failed })
  }
  const limits = usage.rateLimits.map(r => ({
    kind: r.kind,
    percent: r.percentUsed,
    resetsAt: r.resetsAt ?? null,
  }))
  // Measure against the auto-compact window when one smaller than the model's is set (the
  // autoCompactWindow setting, /autocompact, CLAUDE_CODE_AUTO_COMPACT_WINDOW), as /context does.
  const { tokens: contextTokens, window: modelWindow, breakdown } = usage.context
  const contextWindow = breakdown?.isAutoCompactEnabled ? Math.min(modelWindow, breakdown.rawMaxTokens) : modelWindow
  // An idle teammate waits for its next task, so the band leaves it out; the pane lists it.
  const active = agents.filter(a => activeAgent(a) && !(a.status === 'idle' && a.teammateId))

  const snap: Snapshot = {
    at: now,
    startedAt: usage.startedAt,
    prompts,
    contextPercent: contextTokens === undefined ? null : Math.round((contextTokens / contextWindow) * 100),
    contextTokens: contextTokens ?? null,
    contextWindow,
    costUsd: usage.cost?.usd ?? null,
    limits,
    nativeActive: active.length,
    runs,
  }

  await update($, snapshot, () => snap)
  await warn($, limits, now)
}

const AGENTS_PANE = 'csa-agents'
const QUOTA_PANE = 'csa-quota'
const SPEND_PANE = 'csa-spend'
const PANEL_TITLES = { [AGENTS_PANE]: 'Agents', [QUOTA_PANE]: 'Usage', [SPEND_PANE]: 'Spend' } as const
const BAND_MS = 60_000
const JOBS_PANE_MS = 10_000
// Usage opens on csa's saved snapshot at once; a refresh runs in the background when the
// snapshot is older than this, and again this often while the session is open.
const USAGE_FRESH_MS = 5 * 60_000
const GIT_MS = 30_000
const COMMAND_TIMEOUT_MS = 5_000
// A jobs list is the band's and pane's lifeline and reads a whole feed, so it gets longer than
// a peek: a slow, loaded machine must still answer within it rather than read as a failure.
const JOBS_TIMEOUT_MS = 15_000
// A control is not a read: cancel waits up to 15 s for the worker to stop, so it gets longer.
const CONTROL_TIMEOUT_MS = 20_000
// A read a press starts waits this long, so the redraw the press asked for goes out first.
const AFTER_DRAW_MS = 50
const USAGE_TIMEOUT_MS = 22_000 // Allow for another writer and bounded provider reads.

const jobs = atom({ plugin: 'cli-subagents', key: 'jobs' } as const, null)
const ownJobs = atom({ plugin: 'cli-subagents', key: 'sessionJobs' } as const, null)
const quota = atom({ plugin: 'cli-subagents', key: 'quota' } as const, null)
const allJobs = atom({ plugin: 'cli-subagents', key: 'allJobs' } as const, false)
const jobDetail = atom({ plugin: 'cli-subagents', key: 'jobDetail' } as const, null)
const finishedShown = atom({ plugin: 'cli-subagents', key: 'finishedShown' } as const, 0)
const viewDenied = atom({ plugin: 'cli-subagents', key: 'viewDenied' } as const, null)
const jobControl = atom({ plugin: 'cli-subagents', key: 'jobControl' } as const, null)
const git = atom({ plugin: 'cli-subagents', key: 'git' } as const, null)

// A command's result, or null when it could not start or ran past its timeout.
const run = async (command: () => Promise<ProcessRunResult>) => {
  try {
    return await command()
  } catch {
    return null
  }
}

const json = (result: ProcessRunResult | null): unknown => {
  if (!result || result.exitCode !== 0 || result.isStdoutTruncated) return null
  try {
    return JSON.parse(result.stdout)
  } catch {
    return null
  }
}

const payload = async (command: () => Promise<ProcessRunResult>) => json(await run(command))

// Track attempts separately for each list. Identical reads keep the atom's timestamp
// to avoid a redraw, but still count toward the next poll.
const newJobPoll = () => ({ checkedAt: 0, retryAt: 0, retryDelay: JOBS_PANE_MS })
const ownPoll = newJobPoll()
const allPoll = newJobPoll()
const pollFor = (all: boolean) => all ? allPoll : ownPoll
// The band judges freshness from the session list's last successful read.
let ownJobsOkAt = 0

// Retry failures after 10s, 20s, then every 30s. A longer delay could hide new jobs for minutes.
const JOB_FAIL_MAX_MS = 30_000
const jobsReady = (all: boolean, now: number, interval: number) => {
  const poll = pollFor(all)
  return now - poll.checkedAt >= interval && now >= poll.retryAt
}
const resetRetry = (poll: ReturnType<typeof newJobPoll>) => {
  poll.retryAt = 0
  poll.retryDelay = JOBS_PANE_MS
}

// What a jobs read leaves: changed figures, or the last good ones when the read failed.
// Identical figures keep the atom as it is; only clearing a failed mark counts as a change.
// A failure after one already marked keeps the atom too: the mark is already shown, so marking
// it again would only redraw the pane for every backed-off retry.
const keptJobs = (prev: Reading<Job[]> | null, data: Job[] | null, now: number, all: boolean): Reading<Job[]> => {
  const poll = pollFor(all)
  const gap = now - poll.checkedAt
  poll.checkedAt = now
  if (data === null) {
    poll.retryAt = now + poll.retryDelay
    poll.retryDelay = Math.min(poll.retryDelay * 2, JOB_FAIL_MAX_MS)
    if (!prev) return { at: now, data }
    if (!prev.data || prev.failed) return prev
    return { ...prev, at: now, failed: true }
  }
  resetRetry(poll)
  if (!all) ownJobsOkAt = now
  if (prev?.data && JSON.stringify(prev.data) === JSON.stringify(data)) {
    // Unchanged figures skip the redraw, except once when this poll ends a stale stretch the
    // pane was showing as Updating…, or clears a failed mark: then the pane must redraw.
    return prev.failed || gap >= 2 * JOBS_PANE_MS ? { at: now, data: prev.data } : prev
  }
  return { at: now, data }
}

// git's answer, null when it ran and failed (no repository), undefined when it never answered.
const output = async (command: () => Promise<ProcessRunResult>) => {
  const ran = await run(command)
  return ran === null ? undefined : ran.exitCode === 0 ? ran.stdout.trim() : null
}

let panelsStarted = false
// The band's session list is stale when its last read failed (marked, or never landed at all),
// when polling has begun but no read has landed yet, or when the last good read is older than
// the band's cadence by a poll's margin. A stale list is shown as such, never as a fresh zero.
const BAND_STALE_MS = BAND_MS + JOBS_PANE_MS
const sessionJobsStale = (own: Reading<Job[]> | null, now: number) =>
  own === null ? panelsStarted
    : own.data === null || own.failed === true || ownJobsOkAt === 0 || now - ownJobsOkAt >= BAND_STALE_MS
let pollingJobs = false
let readingAll = false
let refreshingQuota = false
let peekRequest = 0
let prefetching = false
// Peeks read this session, newest last. A finished job's never changes, so its own is the answer.
const peeks = new Map<string, Peek>()
const PEEKS_KEPT = 100
const PREFETCH_ROWS = 3
const LIVE_STATES = ['queued', 'running', 'waiting']
const isFinal = (peek: Peek | undefined): peek is Peek => peek !== undefined && peek.state !== 'stale' && !LIVE_STATES.includes(peek.state)
// csa before `jobs --session` refuses the argument as argparse does (exit 2, "unrecognized
// arguments"): then its whole recent feed, filtered here. Only that refusal turns the filter off;
// a slow or failed read is a failed read.
let hasSessionFilter = true
let includeRemote = true
const refusesArgument = (result: ProcessRunResult | null) =>
  result?.exitCode === 2 && /unrecognized arguments/.test(result.stderr)

// An older CLI can lack either flag or both. Drop only the named, unsupported flag and
// remember it for both scopes. A failed session read must never become an unfiltered one.
const readJobs = async ($: EngineInterface, session?: string): Promise<Job[] | null> => {
  const argv = ['csa', 'jobs', '--json', '--all']
  if (includeRemote) argv.push('--include-remote')
  if (session && hasSessionFilter) argv.push('--session', session)
  // Only a scoped poll from the Desktop surface can refresh the seat preference.
  // The host supplies its account and organization in the inherited environment.
  const env = session && hasSessionFilter ? { CLI_SUBAGENTS_DESKTOP_POLL: '1' } : undefined
  const result = await run(() => $.process.run(argv, { timeoutMs: JOBS_TIMEOUT_MS, env }))
  if (refusesArgument(result)) {
    const unsupported = result!.stderr.split('unrecognized arguments:').at(-1)!.trim().split(/\s+/)
    const dropRemote = argv.includes('--include-remote') && unsupported.includes('--include-remote')
    const dropSession = argv.includes('--session') && unsupported.includes('--session')
    if (dropRemote) includeRemote = false
    if (dropSession) hasSessionFilter = false
    if (dropRemote || dropSession) return readJobs($, session)
  }
  const data = parseJobs(json(result))
  return data && session && !argv.includes('--session') ? sessionJobs(data, session, await $.session.cwd()) : data
}

const readSessionJobs = async ($: EngineInterface) => {
  const id = await $.session.id()
  return id ? readJobs($, id) : null
}

// The pane switches to the job at once, with what its row already knew or a peek read before; the
// peek runs after the press has returned, so a slow read never holds the press, and a later press
// supersedes it. A finished job's kept peek is final: no read, unless Refresh asks for one.
const loadJob = async ($: EngineInterface, id: string, title: string, model: string | null = null,
  { force = false, remote = false }: { force?: boolean; remote?: boolean } = {}) => {
  const request = ++peekRequest
  const known = peeks.get(id)
  const settled = !force && isFinal(known)
  if (liveId !== id) stopLive()
  await update($, jobDetail, before => request !== peekRequest ? before : ({
    request, id, title, remote, model: model ?? (before?.id === id ? before.model ?? null : null),
    loading: !settled, data: known ?? (before?.id === id ? before.data : null),
    live: before?.id === id ? before.live ?? null : null,
  }))
  if (!settled) $.clock.after(1, () => void readPeek($, id, request).catch(() => undefined))
}

const fetchPeek = async ($: EngineInterface, id: string) => {
  const data = parsePeek(await payload(() => $.process.run(['csa', 'peek', id, '--json'], { timeoutMs: COMMAND_TIMEOUT_MS })), id)
  if (data === null) return null
  peeks.delete(id)
  peeks.set(id, data)
  if (peeks.size > PEEKS_KEPT) peeks.delete(peeks.keys().next().value!)
  return data
}

// A failed read keeps the details shown, marked; it never blanks them. A job still at work then
// streams its live feed into the view, unless the feed itself just said it stopped (`follow` false).
const readPeek = async ($: EngineInterface, id: string, request: number, follow = true) => {
  if (request !== peekRequest) return
  const data = await fetchPeek($, id)
  const detail = await update($, jobDetail, current => {
    if (current?.request !== request) return current
    const { failed: _, ...shown } = current
    if (data === null) return { ...shown, loading: false, failed: true as const }
    // A recovered worker's fresh status supersedes an indeterminate final live read.
    const live = shown.remote || shown.live?.state === 'stale' ? null : shown.live
    return { ...shown, loading: false, live, data }
  })
  if (request !== peekRequest || detail?.request !== request) return
  if (detail.remote && data && isFinal(data)) {
    if (liveId === id) stopLive()
  } else if (follow && (detail.remote || (data && LIVE_STATES.includes(data.state)))) {
    startLive($, id, detail.remote)
  }
}

// The open job's live feed (`csa peek <job> --json --since <cursor>`, docs/live-feed.md): read
// every LIVE_MS while the job runs and its details are open, skipped while another pane shows,
// and stopped when the job ends, the view goes back or the pane closes. While reads keep coming
// back with nothing new the gap backs off through the LIVE_MS ticks — the first empty read
// leaves it at 2.5s, then 5s, then 10s at the cap — and a read with new items puts the next
// one back to a single tick.
const LIVE_MS = 2_500
const LIVE_MAX_MS = 10_000
let liveTimer: Timer | null = null
let liveId: string | null = null
let liveReading = false
let liveDelayMs = LIVE_MS
let liveWaitTicks = 0

const stopLive = () => {
  liveTimer?.cancel()
  liveTimer = null
  liveId = null
  liveDelayMs = LIVE_MS
  liveWaitTicks = 0
}

const startLive = ($: EngineInterface, id: string, remote = false) => {
  if (liveId === id) return
  stopLive()
  liveId = id
  const poll = () => void readLive($, id).catch(() => undefined)
  liveTimer = $.clock.every(remote ? JOBS_PANE_MS : LIVE_MS, poll)
  if (!remote) $.clock.after(1, poll)
}

const readLive = async ($: EngineInterface, id: string) => {
  if (liveReading || liveId !== id) return
  const [detail, panes] = await Promise.all([read($, jobDetail), $.ui.panes()])
  const pane = panes.find(open => open.id === AGENTS_PANE)
  if (detail?.id !== id || !pane) {
    if (liveId === id) stopLive()
    return
  }
  if (!pane.isShown) return
  // Backing off: this tick is one of the gap's, spent without a read.
  if (liveWaitTicks > 0) {
    liveWaitTicks--
    return
  }
  liveReading = true
  try {
    // A remote feed only repeats its status notice. Refresh the full status while visible,
    // including unknown observations that can recover after a missed heartbeat.
    if (detail.remote) {
      if (!detail.loading) await readPeek($, id, detail.request, false)
      return
    }
    const argv = ['csa', 'peek', id, '--json', '--since', detail.live?.cursor ?? '0']
    const result = await run(() => $.process.run(argv, { timeoutMs: COMMAND_TIMEOUT_MS }))
    // Another job opened while this read ran: its answer is not wanted.
    if (liveId !== id) return
    // A csa older than the live feed: the details read before stay, and nothing is asked again.
    if (refusesArgument(result)) return stopLive()
    const data = parseFeed(json(result), id)
    // New items (or a restarted feed) reset the gap; nothing new doubles it for the read after
    // next, up to the cap. Skipped items count as new: the view gains a notice for them.
    if (data !== null && (data.items.length > 0 || data.reset || data.skipped > 0)) {
      liveDelayMs = LIVE_MS
      liveWaitTicks = 0
    } else {
      liveWaitTicks = liveDelayMs / LIVE_MS - 1
      liveDelayMs = Math.min(liveDelayMs * 2, LIVE_MAX_MS)
    }
    const updated = await update($, jobDetail, current => {
      if (current?.id !== id) return current
      if (data === null) return current.live ? { ...current, live: { ...current.live, failed: true as const } } : current
      return { ...current, live: appendLive(current.live ?? null, data) }
    })
    // Its last read: the details once more, final now.
    if (data && !data.running) {
      stopLive()
      if (updated?.id === id) await readPeek($, id, updated.request, false)
    }
  } finally {
    liveReading = false
  }
}

// The first finished rows a press shows, read one at a time in the background, so their details
// open at once. Finished jobs only: their peeks never change.
const prefetchPeeks = async ($: EngineInterface, ids: string[]) => {
  if (prefetching) return
  prefetching = true
  try {
    for (const id of ids) if (!isFinal(peeks.get(id))) await fetchPeek($, id)
  } finally {
    prefetching = false
  }
}

const clearJob = async ($: EngineInterface) => {
  peekRequest++
  stopLive()
  await update($, jobDetail, () => null)
  await update($, jobControl, () => null)
}

// Every session's newest jobs. Its own guard: a session read in flight never makes a switch to
// All wait for the next poll.
const readAllJobs = async ($: EngineInterface, now: number) => {
  if (readingAll) return
  readingAll = true
  try {
    const data = await readJobs($)
    const prev = await read($, jobs)
    const next = keptJobs(prev, data, now, true)
    if (next !== prev) await update($, jobs, () => next)
  } finally {
    readingAll = false
  }
}

// Stamped with the time the pane opened, as a poll is with its tick's: the two keep one cadence.
const prefetchAllJobs = async ($: EngineInterface, opened: number) => {
  if (jobsReady(true, opened, JOBS_PANE_MS)) await readAllJobs($, opened)
}

// A job this session started has stopped: a system notification where the person's channel
// delivers one, the toast otherwise.
const announceEnded = async ($: EngineInterface, before: Job[] | null, after: Job[], now: number) => {
  for (const ended of endedJobs(before, after)) {
    const row = jobRow(ended, now)
    const status = row.status.charAt(0).toUpperCase() + row.status.slice(1)
    const sent = await $.ui.notify(`${status} · ${row.meta}`, { title: row.title, key: `csa-job-${ended.job_id}` })
      .catch(() => ({ isSent: false }))
    if (!sent.isSent) $.ui.toast(`${row.title}: ${row.status}`, { timeoutMs: 8000 })
  }
}

const pollJobs = async ($: EngineInterface, now: number, agentsShown: boolean, spendShown: boolean) => {
  if (pollingJobs) return
  pollingJobs = true
  try {
    const [own, showAll] = await Promise.all([read($, ownJobs), read($, allJobs)])
    const reads: Promise<unknown>[] = []
    // A personal bridge can update the ledger outside this app, with no tool event to wake us.
    // Follow active remote jobs at the pane's pace. Idle sessions stay on the band's cadence.
    const watchingRemote = own?.data?.some(job => activeJob(job) && readOnlyJob(job))
    if (jobsReady(false, now, (agentsShown && !showAll) || spendShown || watchingRemote ? JOBS_PANE_MS : BAND_MS)) {
      reads.push(readSessionJobs($).then(async data => {
        const prev = await read($, ownJobs)
        const next = keptJobs(prev, data, now, false)
        if (next !== prev) await update($, ownJobs, () => next)
        if (data) await announceEnded($, own?.data ?? null, data, now)
      }))
    }
    if (agentsShown && showAll && jobsReady(true, now, JOBS_PANE_MS)) reads.push(readAllJobs($, now))
    await Promise.all(reads)
  } finally {
    pollingJobs = false
  }
}

// The open job's controls (`csa pause|resume|cancel <id>`). A press writes its pending word and
// returns; the command runs after that draw, like every read a press starts. Its raw result is
// read, not a JSON payload: a control answers in words, and a failure is shown in the detail.

// A direct read, bypassing the poll's staleness: a control just changed the job, so the lists
// are refreshed now and not at the next tick. Returns this session's fresh list.
const refreshJobLists = async ($: EngineInterface) => {
  const now = await $.clock.now()
  const data = await readSessionJobs($)
  const prev = await read($, ownJobs)
  const next = keptJobs(prev, data, now, false)
  if (next !== prev) await update($, ownJobs, () => next)
  if (await read($, allJobs)) await readAllJobs($, now)
  return data
}

// A job this session just started or continued, from a tool call: read the session list now,
// with the failure back-off reset, instead of waiting for the next poll to notice the job.
const refreshSessionJobsNow = async ($: EngineInterface) => {
  if (!(await isOnDesktop($))) return
  resetRetry(ownPoll)
  await refreshJobLists($)
}

// The verbs that start or continue a job, as opposed to reading about one (`csa jobs`, `peek`).
const CSA_JOB_VERBS = new Set(['run', 'message', 'start', 'resume'])
const REMOTE_JOB_VERBS = new Set(['start', 'reserve', 'cancel', 'collect'])

// Words that only wrap the real command (`time csa run`, `sudo csa ...`, `env FOO=1 csa ...`,
// `nohup`/`command`/`nice` likewise). Wrappers that take their own arguments (`timeout 30`,
// `sudo -u x`, `time -p`) are not recognised: telling them apart needs real argument parsing.
const CSA_WRAPPERS = new Set(['time', 'sudo', 'env', 'nohup', 'command', 'nice'])

// The command with heredoc bodies removed: lines between a `<<DELIM` opener (outside quotes)
// and its terminator are data for the opener's command, never commands themselves. The opener
// line itself stays, so a real command after it on the same line still counts.
const withoutHeredocs = (command: string) => {
  const kept: string[] = []
  let delimiter: string | null = null
  for (const line of command.split('\n')) {
    if (delimiter) {
      if (line.trim() === delimiter) delimiter = null
      continue
    }
    kept.push(line)
    let quote: string | null = null
    for (let i = 0; i + 1 < line.length; i++) {
      const ch = line[i]!
      if (quote) { if (ch === quote) quote = null; continue }
      if (ch === '"' || ch === "'") quote = ch
      else if (ch === '<' && line[i + 1] === '<') {
        const opener = /^<<-?\s*["']?([A-Za-z_][A-Za-z0-9_]*)/.exec(line.slice(i))
        if (opener) delimiter = opener[1]!
        break
      }
    }
  }
  return kept.join('\n')
}

// Splits a command into its segments at `&&`, `||`, `;`, `&`, `|` and newlines, ignoring
// separators inside quotes (a backslash escapes the next character outside single quotes, and
// inside double quotes where the shell lets it). Quote characters stay in the segments; the
// word check below only ever reads a segment's first words.
const commandSegments = (command: string) => {
  const segments: string[] = []
  let current = ''
  let quote: string | null = null
  for (let i = 0; i < command.length; i++) {
    const ch = command[i]!
    if (quote) {
      current += ch
      if (ch === '\\' && quote === '"' && i + 1 < command.length) current += command[++i]
      else if (ch === quote) quote = null
      continue
    }
    if (ch === '"' || ch === "'") { quote = ch; current += ch; continue }
    if (ch === '\\' && i + 1 < command.length) { current += ch + command[++i]; continue }
    if (ch === '&' || ch === '|' || ch === ';' || ch === '\n') { segments.push(current); current = ''; continue }
    current += ch
  }
  segments.push(current)
  return segments
}

// Whether a Bash command starts or continues a csa job: some command in it is `csa` (any case,
// `csa.exe` included) with one of those verbs, after a separator, an env assignment or a
// wrapper word, inside `$(...)` or `(...)`, possibly as a path's last part and possibly after
// global flags (`csa --account a run`; `--account` is the one flag before the verb that takes a
// separate value). The same words as another command's argument (`echo csa run`), inside
// quotes or in a heredoc body, start nothing.
const startsCsaJob = (command: string) =>
  commandSegments(withoutHeredocs(command)).some(segment => {
    let text = segment.trim()
    while (text.startsWith('$(') || text.startsWith('(')) text = text.slice(text.startsWith('$(') ? 2 : 1).trimStart()
    const words = text.split(/\s+/).filter(Boolean)
    let at = 0
    while (at < words.length && (CSA_WRAPPERS.has(words[at]!) || /^[A-Za-z_][A-Za-z0-9_]*=\S+$/.test(words[at]!))) at++
    const program = (words[at] ?? '').replace(/^["']|["']$/g, '').split(/[\\/]/).pop()?.replace(/\.exe$/i, '').toLowerCase()
    if (program === 'csa-cloud') return REMOTE_JOB_VERBS.has(words[at + 1] ?? '')
    if (program !== 'csa') return false
    let verbAt = at + 1
    while (verbAt < words.length && words[verbAt]!.startsWith('-'))
      verbAt += words[verbAt]!.includes('=') || words[verbAt] !== '--account' ? 1 : 2
    const verb = words[verbAt] ?? ''
    if (['remote', 'codespace', 'cloud'].includes(verb)) return REMOTE_JOB_VERBS.has(words[verbAt + 1] ?? '')
    return CSA_JOB_VERBS.has(verb)
  })

// The job a resume started: the id its output names when the refreshed lists know it, else the
// timestamped id it printed, else the newest job linked from the one it continues.
const continuationId = (stdout: string, jobs: Job[] | null, extra: Job[] | null, from: string) => {
  const pool = [...(jobs ?? []), ...(extra ?? [])]
  const named = stdout.match(/[a-z0-9][a-z0-9-]{1,63}/g) ?? []
  const known = named.find(id => id !== from && pool.some(job => job.job_id === id))
  if (known) return known
  const patterned = stdout.match(/\b\d{8}-\d{6}-[a-z0-9][a-z0-9-]*\b/)?.[0]
  if (patterned && patterned !== from) return patterned
  const by = pool.find(job => job.job_id === from)?.continued_by
  const linked = pool.filter(job => job.continues === from || job.job_id === by)
  return linked.sort((a, b) => (b.started_at ?? 0) - (a.started_at ?? 0) || b.job_id.localeCompare(a.job_id))[0]?.job_id ?? null
}

const controlFailure = (verb: JobControlVerb, result: ProcessRunResult | null) => {
  const line = (text: string) => text.split('\n').map(part => part.trim()).find(Boolean)
  const reason = result === null ? 'csa did not answer' : line(result.stderr) ?? line(result.stdout) ?? `csa exited ${result.exitCode}`
  return `Couldn't ${verb} the job: ${reason}`
}

const finishJobControl = async ($: EngineInterface, verb: JobControlVerb, id: string) => {
  // A queued press can outlive the row that offered it.
  if (!(await read($, ownJobs))?.data?.some(job => job.job_id === id && canControl(job))) {
    await update($, jobControl, prev => prev?.id === id ? null : prev)
    return
  }
  const result = await run(() => $.process.run(['csa', verb, id], { timeoutMs: CONTROL_TIMEOUT_MS }))
  if (result === null || result.exitCode !== 0) {
    await update($, jobControl, prev => prev?.id === id
      ? { id, pending: null, confirmCancel: false, error: controlFailure(verb, result) } : prev)
    return
  }
  // The job changed: forget its kept peek, stop its live feed, and read lists and detail fresh.
  peeks.delete(id)
  if (liveId === id) stopLive()
  await update($, jobControl, prev => prev?.id === id ? null : prev)
  const ownData = await refreshJobLists($)
  const current = await read($, jobDetail)
  if (current?.id !== id) return
  // The kept live feed still says the old state and would outrank the fresh peek; drop it.
  await update($, jobDetail, prev => prev?.id === id ? { ...prev, live: null } : prev)
  if (verb !== 'resume') {
    await loadJob($, id, current.title, current.model ?? null, { force: true })
    return
  }
  // A resume is a new job continuing this one; the detail follows it as the same agent.
  const all = await read($, jobs)
  const nextId = continuationId(result.stdout, ownData, all?.data ?? null, id)
  if (nextId === null || nextId === id) {
    await loadJob($, id, current.title, current.model ?? null, { force: true })
    return
  }
  const next = [...(ownData ?? []), ...(all?.data ?? [])].find(job => job.job_id === nextId)
  await loadJob($, nextId, next ? cleanTitle(next.title) ?? current.title : current.title, current.model ?? null, { force: true })
}

// Pressing a control again while one runs changes nothing.
const runJobControl = async ($: EngineInterface, verb: JobControlVerb, id: string) => {
  const current = await read($, jobControl)
  if (current?.pending) return
  await update($, jobControl, () => ({ id, pending: verb, confirmCancel: false, error: null }))
  $.clock.after(AFTER_DRAW_MS, () => void finishJobControl($, verb, id).catch(() => undefined))
}

// Cancel asks first: its press only shows the Yes/No row; Yes runs the same path as the others.
const askCancel = async ($: EngineInterface, id: string) => {
  const current = await read($, jobControl)
  if (current?.id === id && current.pending) return
  await update($, jobControl, () => ({ id, pending: null, confirmCancel: true, error: null }))
}

const dismissCancel = async ($: EngineInterface, id: string) => {
  await update($, jobControl, prev => prev?.id === id ? { ...prev, confirmCancel: false } : prev)
}

// rev-parse's answer depends only on the cwd, so it is kept per cwd and read once; status still
// repeats. A git that never answered (undefined) is not kept: a later read may succeed.
const gitDirs = new Map<string, string | null>()

const readGit = async ($: EngineInterface, now: number) => {
  const cwd = await $.session.cwd()
  const [status, dirs] = await Promise.all([
    output(() => $.process.run(['git', 'status', '--porcelain=v2', '--branch'], { cwd, timeoutMs: 5000 })),
    gitDirs.has(cwd) ? Promise.resolve(gitDirs.get(cwd))
      : output(() => $.process.run(['git', 'rev-parse', '--git-dir', '--git-common-dir'], { cwd, timeoutMs: 5000 }))
        .then(answer => {
          if (answer !== undefined) gitDirs.set(cwd, answer)
          return answer
        }),
  ])
  // A git that never answered leaves the branch shown; one that answered "no repository" clears it.
  if (status === undefined) return update($, git, prev => prev && { ...prev, at: now })
  if (status === null) return update($, git, () => ({ at: now, branch: null, isWorktree: false, ahead: 0, behind: 0, changed: 0 }))
  const lines = status.split('\n')
  const head = lines.find(l => l.startsWith('# branch.head '))?.slice(14)
  const ab = lines.find(l => l.startsWith('# branch.ab '))?.match(/\+(\d+) -(\d+)/)
  const [gitDir, commonDir] = dirs?.split('\n') ?? []
  await update($, git, () => ({
    at: now,
    branch: head && head !== '(detached)' ? head : null,
    isWorktree: gitDir !== commonDir,
    ahead: Number(ab?.[1] ?? 0),
    behind: Number(ab?.[2] ?? 0),
    changed: lines.filter(l => l && !l.startsWith('#')).length,
  }))
}

const generatedAt = (result: unknown) =>
  typeof result === 'object' && result !== null && !(result as { refresh_pending?: boolean }).refresh_pending
    && typeof (result as { generated_at?: unknown }).generated_at === 'number'
    ? (result as { generated_at: number }).generated_at : null

// The snapshot every session shares (`--cached`): figures at once, never a blank pane.
const readCachedQuota = async ($: EngineInterface) => {
  const result = await payload(() => $.process.run(['csa', 'usage', '--json', '--cached'], { timeoutMs: COMMAND_TIMEOUT_MS }))
  const data = parseUsage(result)
  if (data === null) return
  const made = generatedAt(result)
  await update($, quota, prev => prev?.data && (prev.generatedAt ?? 0) >= (made ?? 0) ? prev
    : { at: prev?.at ?? 0, data, generatedAt: made, refreshing: prev?.refreshing ?? false })
}

// A fresh read, which also rewrites the shared snapshot. A failed one keeps the figures shown.
const refreshQuota = async ($: EngineInterface, manual = false) => {
  if (refreshingQuota) return
  refreshingQuota = true
  try {
    const now = await $.clock.now()
    await update($, quota, prev => ({ at: now, data: prev?.data ?? null, generatedAt: prev?.generatedAt ?? null, refreshing: true }))
    const argv = ['csa', 'usage', '--json']
    if (manual) argv.push('--refresh')
    const result = await payload(() => $.process.run(argv, { timeoutMs: USAGE_TIMEOUT_MS }))
    const data = parseUsage(result)
    await update($, quota, prev => data === null
      ? { at: now, data: prev?.data ?? null, generatedAt: prev?.generatedAt ?? null, refreshing: false, refreshFailed: true }
      : { at: now, data, generatedAt: generatedAt(result) ?? Math.floor(now / 1000), refreshing: false })
  } finally {
    refreshingQuota = false
  }
}

const quotaDue = (reading: QuotaReading | null, now: number) => !reading || (now - reading.at >= USAGE_FRESH_MS &&
  (reading.generatedAt === null || now - reading.generatedAt * 1000 >= USAGE_FRESH_MS))

const keepQuota = async ($: EngineInterface, now: number) => {
  if (await read($, quota) === null) await readCachedQuota($)
  // On a timer, so the hook that asked (an attach, a pane opening) never waits for it.
  if (quotaDue(await read($, quota), now)) $.clock.after(1, () => void refreshQuota($).catch(() => undefined))
}

const tick = async ($: EngineInterface) => {
  if (!(await isOnDesktop($))) return
  const [panes, now] = await Promise.all([$.ui.panes(), $.clock.now()])
  const shown = panes.find(pane => pane.isShown)?.id
  const agentsShown = shown === AGENTS_PANE && await read($, jobDetail) === null
  const repo = await read($, git)
  await Promise.all([
    pollJobs($, now, agentsShown, shown === SPEND_PANE),
    keepQuota($, now),
    shown === QUOTA_PANE && (!repo || now - repo.at >= GIT_MS) ? readGit($, now) : undefined,
  ])
}

const startPanelPolling = async ($: EngineInterface) => {
  if (!(await isOnDesktop($))) return
  if (!panelsStarted) {
    panelsStarted = true
    $.clock.every(JOBS_PANE_MS, () => tick($).catch(() => undefined))
  }
  await tick($)
}

const openPanel = async ($: EngineInterface, id: keyof typeof PANEL_TITLES) => {
  if (id === AGENTS_PANE) await clearJob($)
  // Back to the main conversation in the same press: with Background tasks shown in this seat,
  // `focus` alone leaves the pane underneath it, so it does nothing. A refused or failed
  // return changes nothing — the pane still opens below.
  await $.ui.view({}).catch(() => undefined)
  // `focus` asks the surface to raise the pane over what is shown in its seat (the app's own
  // Background tasks among them); the surface grants it only over an empty composer.
  const pane = await $.ui.open({ id, title: PANEL_TITLES[id], focus: true, closeOnEscape: true })
  if (!pane.isPlaced) return
  // Read every session's jobs once in the background, so a switch to All shows them at once.
  if (id === AGENTS_PANE) {
    const opened = await $.clock.now()
    $.clock.after(1, () => void prefetchAllJobs($, opened).catch(() => undefined))
  }
  // The press draws first, like a scope switch: the tick runs after that draw, so a slow
  // read never holds the press. It also starts the polling interval on first use.
  $.clock.after(AFTER_DRAW_MS, () => void startPanelPolling($).catch(() => undefined))
}

// A row's press: a native agent's transcript in the main view, else the csa job's details here.
// `$.ui.view` works only while answering the press itself.
const openRow = ($: EngineInterface, row: AgentRow) => async () => {
  if (row.open?.kind === 'view') {
    const shown = await $.ui.view({ agentId: row.open.agentId })
    await update($, viewDenied, () => shown.deny ? { id: row.key, reason: shown.deny } : null)
  } else if (row.open?.kind === 'peek') {
    await update($, viewDenied, () => null)
    await update($, jobControl, () => null)
    await loadJob($, row.open.jobId, row.title, splitMeta(row.meta).model, { remote: row.open.remote })
  }
}

const sessionLines = async ($: EngineInterface, snap: Snapshot) => {
  const [turn, compact] = await Promise.all([read($, lastTurn), read($, compactions)])
  const lines: string[] = []
  if (snap.contextTokens !== null) lines.push(`Context ${tokens(snap.contextTokens)} / ${tokens(snap.contextWindow)} tokens`)
  if (turn && turn.at >= snap.startedAt) {
    lines.push(`Last turn ${elapsed(turn.durationMs)}${turn.model ? ` on ${modelName(turn.model)}` : ''}${turn.cacheHit === null ? '' : ` · ${turn.cacheHit}% cache hit`}`)
    for (const [name, count] of Object.entries(turn.serverTools ?? {})) lines.push(`${name.replace(/_/g, ' ')} ×${count}`)
  }
  if (compact && compact.since === snap.startedAt) {
    lines.push(`Compacted ${compact.count}×${compact.before === null || compact.after === null
      ? '' : ` · last ${tokens(compact.before)} → ${tokens(compact.after)}`}`)
  }
  const runs = snap.runs ?? []
  if (runs.length) lines.push(`${runs.length} workflow run${runs.length === 1 ? '' : 's'} · ${workflowActive(runs)} agents active`)
  return lines
}

// Every read a draw needs goes out at once, one round trip, so a press redraws without a wait.
const renderAgents = async ($: EngineInterface, e: RenderInput<'Pane', 'desktop'>) => {
  const ui = $.ui.resolve(e)
  const [now, detail, native, own, all, showAll, snap, more, denied, control] = await Promise.all([
    $.clock.now(), read($, jobDetail), $.agent.list().catch((): AgentInfo[] => []), read($, ownJobs), read($, jobs),
    read($, allJobs), read($, snapshot), read($, finishedShown), read($, viewDenied), read($, jobControl),
  ])
  if (detail !== null) {
    const { id, title, loading, data } = detail
    const model = detail.model ?? null
    const live = detail.live ?? null
    const ownJob = own?.data?.find(job => job.job_id === id)
    const job = ownJob ?? all?.data?.find(job => job.job_id === id)
    const controllable = !detail.remote && ownJob !== undefined && canControl(ownJob)
    const controlState = controllable && control?.id === id ? control : null
    return detailPane(ui, {
      title, model, loading, failed: detail.failed === true,
      data: data && { ...data, model: modelName(data.model), state: detail.remote && data.state === 'waiting' ? 'pending' : data.state },
      live: live && { items: live.items, heartbeat: live.heartbeat, state: live.state, outcome: live.outcome, running: live.running, failed: live.failed === true },
      location: job ? jobLocation(job) : null,
      readOnly: detail.remote || !job || readOnlyJob(job),
      jobId: id,
      threadId: job?.backend === 'bridge' ? data?.threadId : undefined,
      own: controllable,
      pending: controlState?.pending ?? null,
      confirmCancel: controlState?.confirmCancel === true,
      controlError: controlState?.error ?? null,
    }, {
      back: () => clearJob($), refresh: () => loadJob($, id, title, model, { force: true, remote: detail.remote }),
      pause: () => runJobControl($, 'pause', id), resume: () => runJobControl($, 'resume', id),
      cancel: () => askCancel($, id), confirmCancel: () => runJobControl($, 'cancel', id),
      dismissCancel: () => dismissCancel($, id),
    })
  }

  const reading = showAll ? all : own
  const { running, unknown, finished } = agentRows(native, reading?.data ?? [], now)
  return agentsPane(ui, {
    showAll,
    running,
    unknown,
    finished,
    workflows: (snap?.runs ?? []).map(run => ({
      runId: run.runId,
      summary: `${run.done}/${run.total} done${run.failed > 0 ? ` · ${run.failed} failed` : ''}`,
      active: Object.entries(run.active).map(([id, agent]) => ({
        id, name: agent.name, model: modelName(agent.model) ?? agent.model, age: ago(now - agent.at),
      })),
    })),
    finishedShown: more,
    notice: denied ? `Couldn't show that agent: ${denied.reason}` : null,
    csaState: reading === null ? 'reading' : reading.data === null ? 'missing' : 'ready',
    // A list kept from an earlier look while its fresh read runs, or from before a read that failed;
    // a regular poll never shows it.
    isUpdating: reading !== null && (reading.failed === true || now - pollFor(showAll).checkedAt >= 2 * JOBS_PANE_MS),
  }, {
    // The switch draws from the kept list at once; the fresh read runs after that redraw.
    scope: value => async () => {
      await update($, allJobs, () => value)
      $.clock.after(AFTER_DRAW_MS, () => void tick($).catch(() => undefined))
    },
    open: row => openRow($, row),
    finished: shown => async () => {
      await update($, finishedShown, () => shown)
      const ids = finished.slice(0, shown).flatMap(row => row.open?.kind === 'peek' ? [row.open.jobId] : [])
        .filter(id => !isFinal(peeks.get(id))).slice(0, PREFETCH_ROWS)
      if (ids.length) $.clock.after(AFTER_DRAW_MS, () => void prefetchPeeks($, ids).catch(() => undefined))
    },
  })
}

const renderUsage = async ($: EngineInterface, e: RenderInput<'Pane', 'desktop'>, now: number) => {
  const ui = $.ui.resolve(e)
  const [current, snap, repo] = await Promise.all([read($, quota), read($, snapshot), read($, git)])
  const view = usageView(current?.data ?? null, snap?.limits ?? [], now)
  const gitLine = repo?.branch ? `Branch ${repo.branch}${repo.isWorktree ? ' · worktree' : ''}` +
    `${repo.ahead ? ` · ↑${repo.ahead}` : ''}${repo.behind ? ` · ↓${repo.behind}` : ''}` +
    `${repo.changed ? ` · ${repo.changed} changed` : ''}` : null
  return usagePane(ui, {
    sections: view.sections,
    tightest: view.tightest,
    csaState: current?.data ? 'ready' : current === null || current.refreshing ? 'reading' : 'missing',
    updated: current?.generatedAt == null ? null : `updated ${ago(now - current.generatedAt * 1000)} ago`,
    isRefreshing: current?.refreshing ?? false,
    refreshFailed: current?.refreshFailed ?? false,
    session: snap ? { git: gitLine, lines: await sessionLines($, snap) } : null,
  }, () => { void refreshQuota($, true) })
}

const renderPane = async ($: EngineInterface, e: RenderInput<'Pane', 'desktop'>) => {
  if (e.requestId === SPEND_PANE) {
    const [snap, turn, own, agents] = await Promise.all([
      read($, snapshot), read($, lastTurn), read($, ownJobs), $.agent.list().catch((): AgentInfo[] => []),
    ])
    const model = snap && turn && turn.at >= snap.startedAt
      ? turn.costModel === undefined ? turn.model : turn.costModel
      : null
    const cost = costSummary(snap?.costUsd ?? null, model, agents, own?.data?.filter(job => !job.chain_context) ?? [])
    return spendPane($.ui.resolve(e), cost, own === null ? 'reading' : own.data === null ? 'missing' : 'ready')
  }
  return e.requestId === AGENTS_PANE ? renderAgents($, e) : renderUsage($, e, await $.clock.now())
}

// The desktop app attaches on its first ask to draw, so a session hook waits on nothing: the band
// draws at once from what is known, and the figures fill in as their reads land. Queued once at a
// time: a reload can leave this instance drawing with no session.start or attach reaching it (or
// with a start that ran before the desktop surface was bound, when starting polling no-ops), so
// every band draw asks again until polling is running; the queue flag stops the asks doubling up.
let beginQueued = false
// The snapshot refresh timer, started wherever the module comes alive on the desktop: the guard
// keeps one timer however often session.start (first prompt, again after a reload) or a band
// draw after a reload asks for it. refresh() itself no-ops off the desktop.
let refreshTimerStarted = false
const startRefreshTimer = ($: EngineInterface) => {
  if (refreshTimerStarted) return
  refreshTimerStarted = true
  $.clock.every(REFRESH_MS, () => void refresh($))
}
const begin = ($: EngineInterface) => {
  if (beginQueued) return
  beginQueued = true
  $.clock.after(1, () => {
    startRefreshTimer($)
    void Promise.all([refresh($), startPanelPolling($)]).catch(() => undefined)
      .finally(() => { beginQueued = false })
  })
}

export const register: Register = (on, options) => {
  if (options.desktop_status === false) return
  // The main conversation's prompt-cache TTL (the `cache_ttl` option): 1 hour on a Claude
  // subscription within plan usage, 5 minutes with pay-as-you-go API billing, a cloud provider or usage credits.
  const cacheTtlMs = options.cache_ttl === '5m' ? 5 * 60_000 : 60 * 60_000
  on('session.start', async ($, e, next) => {
    const started = await next(e)
    begin($)
    startRefreshTimer($)

    return started
  })

  on('session.attach', { surface: 'desktop' }, async ($, e, next) => {
    const attached = await next(e)
    begin($)

    return attached
  })

  on('session.measure', async ($, e, next) => {
    const measured = await next(e)
    await refresh($)

    return measured
  })

  on('turn.complete', async ($, e, next) => {
    const completed = await next(e)
    if (!e.agentId) {
      const at = await $.clock.now()
      const snap = await read($, snapshot)
      const model = e.usage?.model ?? null
      await update($, lastTurn, prev => {
        const previous = snap && prev && prev.at >= snap.startedAt
          ? prev.costModel === undefined ? prev.model ?? undefined : prev.costModel
          : undefined
        // The API gives a single dollar total for the conversation. Once we've seen two
        // main models, keep the amount together instead of attributing it to the last one.
        const costModel = previous === null || (previous && model && previous !== model) ? null : model ?? previous
        return {
          at, durationMs: e.durationMs, model, costModel,
          cacheHit: e.usage ? cacheHit(e.usage) : null,
          serverTools: serverTurnId === e.turnId ? serverTools : {},
        }
      })
    } else {
      // A workflow agent's answer: mark it in its run, if it is one this mod tracks.
      const agentId = e.agentId
      // Aborted, refused or errored all count as failed.
      const state = e.reason === 'answer' ? 'done' : 'failed'
      const runId = Object.entries(await read($, workflowRuns)).find(([, r]) => agentId in r.active)?.[0]
      if (runId === undefined) {
        early.set(agentId, state)
        if (early.size > EARLY_MAX) early.delete(early.keys().next().value!)
      } else {
        const at = await $.clock.now()
        await update($, workflowRuns, m => {
          const run = m[runId]
          if (!run || !(agentId in run.active)) return m
          const { [agentId]: _, ...active } = run.active
          return { ...m, [runId]: { ...run, at, active, [state]: run[state] + 1 } }
        })
      }
    }
    await refresh($)

    return completed
  })

  // A streaming event: forward the chunks untouched and read the step's result at the end.
  on('turn.step', async function* (_$, e, next) {
    const step = yield* next(e)
    if (e.agentId || !step.serverToolUses?.length) return step

    if (serverTurnId !== e.turnId) {
      serverTurnId = e.turnId
      serverTools = {}
    }
    for (const use of step.serverToolUses) serverTools[use.name] = (serverTools[use.name] ?? 0) + 1

    return step
  })

  on('agent.spawn', async ($, e, next) => {
    const spawned = await next(e)
    if (e.workflow && spawned.agentId) {
      const { runId } = e.workflow
      const agentId = spawned.agentId
      const at = await $.clock.now()
      const answered = early.get(agentId)
      early.delete(agentId)
      // Newest runs last; keep the last MAX_RUNS. Agents out past AGENT_STALE_MS are let go here.
      await update($, workflowRuns, m => {
        const { [runId]: run, ...rest } = m
        const kept = Object.fromEntries(Object.entries(run?.active ?? {})
          .filter(([, agent]) => at - (typeof agent === 'number' ? agent : agent.at) <= AGENT_STALE_MS))
        const base = { at, done: run?.done ?? 0, failed: run?.failed ?? 0, active: kept }
        const agent = { at, name: e.description || 'Workflow agent', model: spawned.model }
        const touched = answered ? { ...base, [answered]: base[answered] + 1 } : { ...base, active: { ...kept, [agentId]: agent } }
        return Object.fromEntries([...Object.entries(rest), [runId, touched]].slice(-MAX_RUNS))
      })
      // Not an Agent tool call, so the tool.call hook below misses it.
      $.clock.after(2000, () => void refresh($))
    }

    return spawned
  }).catch((_$, e, next) => next(e))

  // A spawned agent shows as running only once it has started; look again shortly after. A csa
  // job this session starts or continues (a Bash `csa run|message|start|resume`, or the subagent
  // tools, whose names carry their server as a prefix) likewise: refresh this session's list
  // right after the call, back-off or not, instead of waiting for the next poll.
  on('tool.call', ($, e, next) => {
    const { tool, input } = e as unknown as { tool?: unknown; input?: { command?: unknown } }
    const name = typeof tool === 'string' ? tool : ''
    if (name === 'Agent') {
      $.clock.after(2000, () => void refresh($))
    } else if (name === 'Bash') {
      if (typeof input?.command === 'string' && startsCsaJob(input.command))
        $.clock.after(2000, () => void refreshSessionJobsNow($).catch(() => undefined))
    } else if (/(?:^|__)subagent_(?:start|message)$/.test(name)) {
      $.clock.after(2000, () => void refreshSessionJobsNow($).catch(() => undefined))
    }

    return next(e)
  })

  on('session.compact', async ($, e, next) => {
    const result = await next(e)
    if (e.trigger === 'precompute' || e.agentId || result.messages === undefined) return result

    const { startedAt } = await $.session.usage()
    await update($, compactions, c => ({
      since: startedAt,
      count: (c?.since === startedAt ? c.count : 0) + 1,
      before: result.tokensBefore ?? null,
      after: result.tokensAfter ?? null,
    }))

    return result
  })

  // A closed Agents pane stops the live reads of the job it showed.
  on('ui.close', (_$, e, next) => {
    if (e.id === AGENTS_PANE) stopLive()
    return next(e)
  })

  on('ui.render', { component: 'Pane' }, ($, e, next) => {
    if (e.surface !== 'desktop' || !Object.hasOwn(PANEL_TITLES, e.requestId)) return next(e)
    return renderPane($, e)
  })

  on('ui.render', { component: 'AbovePromptList' }, (_$, e, next) => {
    const { rows } = e.props
    if (e.surface !== 'desktop' || !rows.some(row => row.plugin.split('@', 1)[0] === 'cli-subagents')) return next(e)
    // The standalone upstream mod shows these same meters. Leave other plugin rows in place.
    const visible = rows.filter(row => row.plugin.split('@', 1)[0] !== 'desktop-statusline')
    return visible.length === rows.length ? next(e) : next({ ...e, props: { ...e.props, rows: visible } })
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (e.surface !== 'desktop' || e.props.hasSurvey) return next(e)
    // The draw itself proves this instance is live on the desktop, timers or not (a reload can
    // strand it drawing on old atoms): (re)start them here, once, until polling is running.
    if (!panelsStarted) begin($)

    const ui = $.ui.resolve(e)
    const { Box } = ui
    // The band is one site for every plugin: what the plugins beneath draw stays, under this one.
    const [now, snap, turn, own, below] = await Promise.all([$.clock.now(), read($, snapshot), read($, lastTurn), read($, ownJobs), next(e)])
    const turnShown = snap !== null && turn !== null && turn.at >= snap.startedAt
    const idleMs = turnShown && !e.props.isWorking ? Math.max(0, snap.at - turn.at) : null
    const app = snap && appRow(snap.limits, snap.at)
    const csaJobs = own?.data ?? null
    const agents = snap ? snap.nativeActive + (csaJobs?.filter(activeJob).length ?? 0) + workflowActive(snap.runs ?? []) : null

    return (
      <Box flexDirection="column" rowGap="sm">
        {band(ui, e.props.bodyColumns, {
          context: {
            percent: snap?.contextPercent ?? null,
            tokens: snap && snap.contextTokens !== null ? `${tokens(snap.contextTokens)} / ${tokens(snap.contextWindow)}` : null,
          },
          cache: turnShown ? {
            hit: turn.cacheHit,
            turn: elapsed(turn.durationMs),
            idle: idleMs === null ? null : ago(idleMs),
            isCold: idleMs !== null && idleMs >= cacheTtlMs,
          } : null,
          five: app?.five ?? null,
          week: app?.week ?? null,
          agents,
          unknown: csaJobs?.filter(job => job.state === 'stale').length ?? 0,
          session: snap && { age: ago(snap.at - snap.startedAt), prompts: snap.prompts },
          cost: combinedCost(snap?.costUsd ?? null, csaJobs?.filter(job => !job.chain_context) ?? []),
          csaMissing: own !== null && own.data === null,
          agentsStale: sessionJobsStale(own, now),
        }, {
          agents: () => openPanel($, AGENTS_PANE),
          usage: () => openPanel($, QUOTA_PANE),
          cost: () => openPanel($, SPEND_PANE),
        })}
        {below}
      </Box>
    )
  })
}
