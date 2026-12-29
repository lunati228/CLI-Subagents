import type { AgentInfo } from 'claude-code'

import type {
  Account, CostKind, Job, JobBackend, JobCost, Limit, Live, LiveItem, LiveKind, LiveRead, Peek, QuotaWindow, Spend, Usage, WorkflowRun,
} from '../../types'

const STALE_AFTER_SECONDS = 1800 // Matches usage_view.py.
const WINDOW_LABELS: Record<string, string> = { '5h': '5-hour', five_hour: '5-hour', week: 'Weekly', seven_day: 'Weekly' }

export const windowLabel = (name: string) => WINDOW_LABELS[name] ?? name.replace(/_/g, ' ')

// Reading the csa JSON feeds. Fields newer csa releases add are optional, so an older feed still
// parses; a field that is present must have the right shape.

const record = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
const text = (value: unknown): value is string => typeof value === 'string'
const number = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
const nullableText = (value: unknown): value is string | null => value === null || text(value)
const nullableNumber = (value: unknown): value is number | null => value === null || number(value)
const optional = (value: unknown, check: (v: unknown) => boolean) => value === undefined || check(value)
const arrayOf = <T>(value: unknown, check: (row: unknown) => row is T): value is T[] =>
  Array.isArray(value) && value.every(check)

const COST_KINDS = ['billed', 'api_estimate', 'none']
const isCost = (value: unknown): value is JobCost =>
  record(value) && nullableNumber(value.usd) && text(value.kind) && COST_KINDS.includes(value.kind)

const LOCATIONS: Record<JobBackend, string> = {
  local: 'Local', bridge: 'PC bridge', ssh: 'SSH', codespace: 'Codespace', cloud: 'Codex Cloud',
}
export const jobLocation = (job: Job) => LOCATIONS[job.backend ?? 'local']
const remoteJob = (job: Job) => (job.backend ?? 'local') !== 'local'
export const readOnlyJob = (job: Job) => job.read_only === true || remoteJob(job)
export const canControl = (job: Job) => !readOnlyJob(job) && !job.chain_context && !job.parent_job

const isJob = (row: unknown): row is Job =>
  record(row) && text(row.job_id) && /^[a-z0-9][a-z0-9-]{0,63}$/.test(row.job_id) &&
  optional(row.backend, v => text(v) && Object.hasOwn(LOCATIONS, v)) &&
  optional(row.read_only, v => typeof v === 'boolean') &&
  text(row.runtime) && nullableText(row.model) &&
  text(row.state) && text(row.title) && text(row.cwd) && nullableText(row.session_id) &&
  nullableNumber(row.started_at) && nullableText(row.heartbeat) &&
  optional(row.account, nullableText) && optional(row.account_plan, nullableText) && optional(row.effort, nullableText) &&
  optional(row.continues, nullableText) && optional(row.continued_by, nullableText) &&
  optional(row.chain_context, v => typeof v === 'boolean') &&
  optional(row.parent_job, nullableText) && optional(row.outcome, nullableText) &&
  optional(row.duration_seconds, nullableNumber) && optional(row.cost, v => v === null || isCost(v))

const isWindow = (row: unknown): row is QuotaWindow =>
  record(row) && text(row.name) && nullableText(row.group) &&
  nullableNumber(row.left_percent) && nullableNumber(row.resets_at) &&
  optional(row.reset_passed, v => typeof v === 'boolean')

const isAccount = (row: unknown): row is Account =>
  record(row) && text(row.runtime) && text(row.account) && nullableText(row.plan) &&
  text(row.state) && nullableNumber(row.cooldown_until) && nullableNumber(row.updated_at) &&
  optional(row.checked_at, nullableNumber) && optional(row.check_failed, v => typeof v === 'boolean') &&
  optional(row.running_jobs, nullableNumber) && optional(row.max_jobs, nullableNumber) &&
  arrayOf(row.windows, isWindow) && optional(row.label, nullableText) && optional(row.provider, nullableText) &&
  optional(row.kind, nullableText) && optional(row.primary, v => typeof v === 'boolean')

const isSpend = (row: unknown): row is Spend =>
  record(row) && text(row.account) && text(row.period) && nullableNumber(row.used_usd) && nullableNumber(row.cap_usd) &&
  optional(row.source, text) &&
  optional(row.label, nullableText) && optional(row.over_cap, v => typeof v === 'boolean') &&
  optional(row.section, nullableText)

export const parseJobs = (payload: unknown): Job[] | null =>
  record(payload) && arrayOf(payload.jobs, isJob) ? payload.jobs : null

export const parseUsage = (payload: unknown): Usage | null =>
  record(payload) && arrayOf(payload.accounts, isAccount) && arrayOf(payload.spend, isSpend)
    ? { accounts: payload.accounts, spend: payload.spend }
    : null

const present = (value: unknown) => text(value) && value.trim() ? value : null

export const parsePeek = (payload: unknown, id: string): Peek | null => {
  if (!record(payload) || payload.job_id !== id || !text(payload.state) || !Array.isArray(payload.tool_calls)) return null
  const now = present(payload.now)
  return {
    ...(text(payload.thread_id) && /^[a-f0-9]{12}$/.test(payload.thread_id) ? { threadId: payload.thread_id } : {}),
    state: payload.state,
    outcome: present(payload.outcome),
    model: present(payload.worker_model) ?? present(payload.model),
    now: now && tidyLine(now),
    message: present(payload.message),
    tools: payload.tool_calls.filter(record).map(call => {
      const status = present(call.status)
      return tidyLine([
        present(call.tool) ?? 'Tool', present(call.summary), status && `(${status})`,
        present(call.error) ?? present(call.result),
      ].filter(Boolean).join(' · '))
    }),
    lastNote: present(payload.last_note),
    lastMessage: present(payload.last_message),
  }
}

const LIVE_KINDS: readonly LiveKind[] = ['thinking', 'message', 'step', 'notice', 'note', 'question']
// What the detail view keeps of a job's live feed: the newest items, enough for a few minutes.
export const LIVE_KEPT = 200

// One read of `csa peek <job> --json --since <cursor>` (docs/live-feed.md). A kind a newer csa
// adds shows as a notice.
export const parseFeed = (payload: unknown, id: string): LiveRead | null => {
  if (!record(payload) || payload.job_id !== id || !text(payload.cursor) || !text(payload.state) ||
    typeof payload.running !== 'boolean' || !Array.isArray(payload.items)) return null
  return {
    cursor: payload.cursor,
    reset: payload.reset === true,
    running: payload.running,
    state: payload.state,
    outcome: present(payload.outcome),
    heartbeat: present(payload.heartbeat),
    skipped: number(payload.skipped) ? payload.skipped : 0,
    items: payload.items.flatMap((item): LiveItem[] => {
      if (!record(item)) return []
      const body = present(item.text)
      if (!body) return []
      const kind = LIVE_KINDS.find(candidate => candidate === item.kind) ?? 'notice'
      return [{ kind, text: body }]
    }),
  }
}

// A read added to what the view keeps: a reset starts over, and items `--limit` left out are named.
export const appendLive = (live: Live | null, read: LiveRead): Live => {
  const reset = read.reset || !live
  const kept = reset ? [] : live.items
  let next = reset ? 0 : live.next
  const fresh: LiveItem[] = read.skipped > 0
    ? [{ kind: 'notice', text: `${read.skipped} earlier item${read.skipped === 1 ? '' : 's'} not shown` }, ...read.items]
    : read.items
  const items = [...kept, ...fresh.map(item => ({ ...item, n: next++ }))].slice(-LIVE_KEPT)
  return { cursor: read.cursor, running: read.running, state: read.state, outcome: read.outcome, heartbeat: read.heartbeat, items, next }
}

const capital = (word: string) => word.charAt(0).toUpperCase() + word.slice(1)

// A brief's routing header (`[depth 1 of 2: ...]`) says nothing about the task. csa strips it
// from `title`; an older feed still carries it, cut at 100 characters.
export const cleanTitle = (title: string | null | undefined) => {
  const trimmed = (title ?? '').replace(/\s+/g, ' ').trim()
  if (!/^\[depth\b/i.test(trimmed)) return capital(trimmed) || null
  const close = trimmed.indexOf(']')
  return close === -1 ? null : capital(trimmed.slice(close + 1).trim()) || null
}

// One readable line: a shell command reads as what it runs, never as an escaped path.
export const tidyLine = (line: string) => line
  .replace(/\s+/g, ' ')
  .replace(/"?[A-Za-z]:(?:\\{1,2}[^\\"'\s]+)*\\{1,2}powershell(?:\.exe)?"?\s+-Command\b.*$/i, 'a PowerShell command')
  .replace(/"?[A-Za-z]:(?:\\{1,2}[^\\"'\s]+)*\\{1,2}([^\\"'\s]+)"?/g, '$1')
  .trim()

export const heartbeatLine = (job: Job) => (job.heartbeat ? tidyLine(job.heartbeat) : '') || null

// Model ids in spoken form: `gpt-6.3-astra` is Astra 6.3, `claude-opus-5-5` Opus 5.5.
export const modelName = (id: string | null | undefined) => {
  if (!id) return null
  const model = id.replace(/^[a-z]+\//, '')
  let m = /^claude-([a-z]+)-(\d+)-(\d+)/.exec(model)
  if (m) return `${capital(m[1]!)} ${m[2]}.${m[3]}`
  m = /^gpt-(\d+(?:\.\d+)?)-([a-z]+)$/.exec(model)
  if (m) return `${capital(m[2]!)} ${m[1]}`
  m = /^gemini-(\d+(?:\.\d+)?)-([a-z]+?)(?:-(?:low|medium|high|xhigh|max))?$/.exec(model)
  if (m) return `Gemini ${m[1]} ${capital(m[2]!)}`
  m = /^deepseek-v([\d.]+)-([a-z]+)(?:-(free|\d+))?$/.exec(model)
  if (m) return `DeepSeek V${m[1]} ${capital(m[2]!)}${m[3] === 'free' ? ' (free)' : ''}`
  return model
}

const RUNTIMES: Record<string, string> = { claude: 'Claude', codex: 'Codex', antigravity: 'Antigravity', opencode: 'OpenCode' }
export const runtimeName = (runtime: string) => RUNTIMES[runtime] ?? capital(runtime)

// Two units at most, a zero second unit left out: "3h", "4h 50m", "2d", "3d 14h".
export const ago = (ms: number) => {
  const minutes = Math.floor(ms / 60_000)
  if (minutes < 1) return '<1m'
  if (minutes < 60) return `${minutes}m`
  const [big, small, units] = minutes < 1440
    ? [Math.floor(minutes / 60), minutes % 60, ['h', 'm']]
    : [Math.floor(minutes / 1440), Math.floor((minutes % 1440) / 60), ['d', 'h']]
  return small ? `${big}${units[0]} ${small}${units[1]}` : `${big}${units[0]}`
}

export const usd = (value: number) => `$${value.toFixed(2)}`

const isWindowsPath = (path: string) => /^(?:[a-z]:[\\/]|[\\/]{2}[^\\/])/i.test(path)
const comparablePath = (path: string) => isWindowsPath(path)
  ? path.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase()
  : path.replace(/\/+$/, '') || '/'

const addLink = (links: Map<string, Job[]>, id: string, job: Job) => {
  const linked = links.get(id)
  if (linked) linked.push(job)
  else links.set(id, [job])
}

const continuations = (jobs: Job[]) => {
  const byId = new Map(jobs.map(job => [job.job_id, job]))
  const links = new Map<string, Job[]>()
  const superseded = new Set<string>()
  for (const job of jobs) {
    const previous = job.continues ? byId.get(job.continues) : undefined
    if (!previous || previous === job || readOnlyJob(previous) || readOnlyJob(job)) continue
    addLink(links, previous.job_id, job)
    addLink(links, job.job_id, previous)
    superseded.add(previous.job_id)
  }
  return { links, superseded }
}

const reachableJobs = (pending: Job[], links: Map<string, Job[]>, extra?: Map<string, Job[]>) => {
  const seen = new Map<string, Job>()
  while (pending.length) {
    const job = pending.pop()!
    if (seen.has(job.job_id)) continue
    seen.set(job.job_id, job)
    for (const linked of links.get(job.job_id) ?? []) pending.push(linked)
    for (const linked of extra?.get(job.job_id) ?? []) pending.push(linked)
  }
  return seen
}

// Fallback for older csa versions without `--session`.
export const sessionJobs = (jobs: Job[], sessionId: string, cwd: string) => {
  const dir = comparablePath(cwd)
  const children = new Map<string, Job[]>()
  for (const job of jobs) {
    if (!readOnlyJob(job) && job.parent_job) addLink(children, job.parent_job, job)
  }
  const own = reachableJobs(jobs.filter(job => job.session_id === null
    ? !readOnlyJob(job) && comparablePath(job.cwd) === dir : job.session_id === sessionId), children)
  const matched = reachableJobs([...own.values()], children, continuations(jobs).links)
  return jobs.filter(job => matched.has(job.job_id))
    .map(job => own.has(job.job_id) ? job : { ...job, chain_context: true })
}

export const activeJob = (job: Job) => job.state === 'queued' || job.state === 'running' || job.state === 'waiting'

// Jobs this session started (not a helper's, not a continuation's context) that were at work in
// the earlier read and have stopped in this one. A first read names none.
export const endedJobs = (before: Job[] | null, after: Job[]) => {
  const pending = new Set((before ?? []).filter(job => activeJob(job) || job.state === 'stale').map(job => job.job_id))
  return after.filter(job => pending.has(job.job_id) && !activeJob(job) && job.state !== 'stale' && !job.parent_job && !job.chain_context)
}

// The Agents pane: one row per piece of work, a native agent or a csa job (with its continuations).

export type RowOpen = { kind: 'view'; agentId: string } | { kind: 'peek'; jobId: string; remote: boolean } | null
// Amber for a pending reservation or a question. A finished row's colour comes from its result.
export type RowTone = 'warning' | undefined
// How a finished piece of work ended, or that it was paused, which sets its status colour.
export type RowResult = 'done' | 'failed' | 'limit' | 'cancelled' | 'paused'
export type AgentRow = {
  key: string
  title: string
  // Model and where it runs, e.g. "Astra 6.3 high · Codex".
  meta: string
  // Right of the title: age while running, outcome once finished.
  status: string
  tone: RowTone
  // Finished rows only.
  result?: RowResult
  // What it is doing now; finished rows have none.
  line: string | null
  continuation?: string
  open: RowOpen
  sortAt: number
}

// A native agent still at work, for the band's count and the pane's Running alike: `idle` too, the
// state of a subagent between turns until a message (a finished command, a timer) wakes it.
const ACTIVE_NATIVE = ['pending', 'running', 'waiting', 'idle']
export const activeAgent = (agent: Pick<AgentInfo, 'status'>) => ACTIVE_NATIVE.includes(agent.status)
const effortText = (effort: string | null | undefined) => effort && effort !== 'default' ? ` ${effort}` : ''

// The feed names success, cancelled and usage_limit; every other ending reaches it as `failed`,
// without its reason (peek.py `_job_row`), which `csa peek` keeps.
const inactiveJobOutcome = (job: Job): { status: string; result: RowResult } => {
  const outcome = job.outcome ?? (job.state === 'done' ? 'success' : job.state)
  // The state wins over the outcome: the two can disagree when a stale outcome is read beside a
  // fresher state, and a stale `paused` must not resurrect a cancelled, active, done, failed or
  // successful job. A failed state with a `usage_limit` outcome still reads as a limit below:
  // the feed writes exactly that pair for a usage-limited job.
  if (job.state === 'cancelled') return { status: 'cancelled', result: 'cancelled' }
  if (job.state === 'paused') return { status: 'paused', result: 'paused' }
  if (job.state === 'success') return { status: 'done', result: 'done' }
  if (outcome === 'success' || outcome === 'done') return { status: 'done', result: 'done' }
  if (job.state === 'done' && outcome === 'paused') return { status: 'done', result: 'done' }
  if (job.state !== 'starting' && job.state !== 'failed' && outcome === 'paused') return { status: 'paused', result: 'paused' }
  if (outcome === 'cancelled') return { status: 'cancelled', result: 'cancelled' }
  if (outcome === 'usage_limit') return { status: 'hit usage limit', result: 'limit' }
  return { status: 'failed', result: 'failed' }
}

type JobStatus = { state: string; outcome: string | null }

export const detailStatus = (data: JobStatus | null, live: JobStatus | null) => {
  // A paused feed stops polling. Only a fresh peek sees a later cancellation from another client.
  if (data?.state === 'cancelled' || (data?.state === 'done' && data.outcome === 'cancelled')) return data
  return { state: live?.state ?? data?.state ?? null, outcome: live?.outcome ?? data?.outcome ?? null }
}

// Which controls a job's detail offers. The state decides first, because the detail reads the
// live state beside a peek outcome that can be stale: an active job (queued, running on its
// worker, or waiting on an answer) can be paused or cancelled whatever the outcome says; a
// paused one resumed or cancelled; a cancelled or successfully finished one offers none. Peek
// calls every ending `done` and keeps the real one in `outcome`, so a `done` state still offers
// Resume for a usage-limit or error outcome — but a stale `paused` outcome on a done job does
// not resurrect controls. With no known state, the outcome decides as before: paused resumes
// and cancels, a limit or error resumes, cancelled or success offers none.
export const jobControls = (state: string | null | undefined, outcome?: string | null) => {
  if (state === 'queued' || state === 'running' || state === 'waiting' || state === 'starting')
    return { pause: true, resume: false, cancel: true }
  if (state === 'paused') return { pause: false, resume: true, cancel: true }
  if (state === 'cancelled' || state === 'success' || (state === 'done' && outcome === 'paused'))
    return { pause: false, resume: false, cancel: false }
  if (state === 'failed') return { pause: false, resume: true, cancel: false }
  if (outcome === 'paused') return { pause: false, resume: true, cancel: true }
  if (outcome && outcome !== 'cancelled' && outcome !== 'success' && outcome !== 'done')
    return { pause: false, resume: true, cancel: false }
  return { pause: false, resume: false, cancel: false }
}

const continuationNote = (chain: Job[]) => {
  const times = chain.flatMap(job => job.duration_seconds == null ? [] : [job.duration_seconds])
  const total = combinedCost(null, chain)
  const estimated = chain.some(job => job.cost?.kind === 'api_estimate' && job.cost.usd !== null)
  return [
    `continued ×${chain.length - 1}`,
    times.length ? ago(times.reduce((sum, seconds) => sum + seconds, 0) * 1000) : null,
    total === null ? null : `${usd(total)}${estimated ? ' est.' : ''}`,
  ].filter(Boolean).join(' · ')
}

export const jobRow = (job: Job, now: number, chain = [job]): AgentRow => {
  const active = activeJob(job)
  const startedMs = job.started_at === null ? null : job.started_at * 1000
  const suffix = `-${job.effort}`
  const id = job.runtime === 'antigravity' && job.effort && job.model?.endsWith(suffix)
    ? job.model.slice(0, -suffix.length) : job.model
  const model = `${modelName(id) ?? runtimeName(job.runtime)}${effortText(job.effort)}`
  // The legacy feed only distinguished separate processes by their account plan.
  const runtime = runtimeName(job.runtime)
  const location = job.backend === 'cloud' ? jobLocation(job) : job.backend ? `${jobLocation(job)} · ${runtime}` : runtime
  const account = job.backend || job.account_plan !== undefined
    ? [job.account, job.account_plan].filter(Boolean).join(', ')
    : job.account !== 'primary' ? job.account : null
  const process = !job.backend && job.account && job.account_plan !== undefined ? ', separate process' : ''
  const where = `${location}${account ? ` (${account})` : ''}${process}`
  const title = cleanTitle(job.title) ?? `${runtimeName(job.runtime)} job`
  const continuation = chain.length > 1 ? continuationNote(chain) : undefined
  const open: RowOpen = { kind: 'peek', jobId: job.job_id, remote: remoteJob(job) }
  if (job.state === 'stale') {
    return {
      key: `job-${job.job_id}`, title, meta: `${model} · ${where}`,
      status: 'unknown', tone: 'warning', line: null, open, sortAt: startedMs ?? 0,
    }
  }
  if (active) {
    // The remote ledger reserves a slot before dispatch. Only local workers can ask a question.
    const waiting = job.state === 'waiting'
    const question = waiting && !open.remote
    return {
      key: `job-${job.job_id}`, title, meta: `${model} · ${where}`,
      status: question ? 'needs an answer' : waiting ? 'pending' : startedMs === null ? 'running' : ago(now - startedMs),
      tone: waiting ? 'warning' : undefined,
      line: heartbeatLine(job), continuation, open, sortAt: startedMs ?? now,
    }
  }
  const { status, result } = inactiveJobOutcome(job)
  const took = !continuation && job.duration_seconds != null ? ` · ${ago(job.duration_seconds * 1000)}` : ''
  const ended = startedMs !== null && job.duration_seconds != null ? startedMs + job.duration_seconds * 1000 : startedMs ?? 0
  return { key: `job-${job.job_id}`, title, meta: `${model} · ${where}${took}`, status, tone: undefined, result, line: null, continuation, open, sortAt: ended }
}

const firstLine = (value: string) => value.split('\n').map(line => line.trim()).find(Boolean) ?? ''

// A description in the routing form "<model> <effort> · <access> · <task>" leads with the task;
// the model and effort it names go to the meta line.
const ROUTED = /^(.+?) · (?:read|edit|write|full|plan|review) · (.+)$/

export const nativeRow = (agent: AgentInfo, now: number): AgentRow => {
  const active = activeAgent(agent)
  const label = tidyLine(firstLine(agent.label ?? ''))
  const routed = ROUTED.exec(agent.description ?? '')
  const effort = routed ? / (low|medium|high|xhigh|max)$/.exec(routed[1]!)?.[1] : undefined
  const model = `${modelName(agent.model) ?? 'model unavailable'}${effort ? ` ${effort}` : ''}`
  const where = agent.type === 'general-purpose' ? 'subagent' : agent.type
  // A killed agent was stopped, as a cancelled job was.
  const result: RowResult | undefined = active ? undefined
    : agent.status === 'completed' ? 'done' : agent.status === 'killed' ? 'cancelled' : 'failed'
  const status = result === 'done' ? 'done' : result === 'cancelled' ? 'stopped'
    : !active || agent.status !== 'running' ? agent.status : ago(now - agent.startTime)
  return {
    key: `native-${agent.id}`,
    title: capital(routed?.[2] ?? (agent.description || agent.type)),
    meta: `${model} · ${where}`,
    status,
    tone: agent.status === 'waiting' ? 'warning' : undefined,
    result,
    line: active && label && label !== agent.description ? label : null,
    open: { kind: 'view', agentId: agent.id },
    sortAt: agent.startTime,
  }
}

export const agentRows = (native: AgentInfo[], jobs: Job[], now: number) => {
  const running: AgentRow[] = []
  const unknown: AgentRow[] = []
  const finished: AgentRow[] = []
  for (const agent of native) {
    const row = nativeRow(agent, now);
    (activeAgent(agent) ? running : finished).push(row)
  }
  const { links, superseded } = continuations(jobs)
  const seen = new Set<string>()
  for (const job of jobs) {
    if (seen.has(job.job_id)) continue
    const chain = [...reachableJobs([job], links).values()]
    for (const run of chain) seen.add(run.job_id)
    // A continuation can share a timestamp with its predecessor, so prefer a chain tip.
    const newestFirst = (a: Job, b: Job) =>
      Number(superseded.has(a.job_id)) - Number(superseded.has(b.job_id)) ||
      (b.started_at ?? 0) - (a.started_at ?? 0) || b.job_id.localeCompare(a.job_id)
    const latest = chain.sort(newestFirst)[0]!
    const section = activeJob(latest) ? running : latest.state === 'stale' ? unknown : finished
    section.push(jobRow(latest, now, chain))
  }
  for (const section of [running, unknown, finished]) section.sort((a, b) => b.sortAt - a.sortAt)
  return { running, unknown, finished }
}

export const workflowActive = (runs: WorkflowRun[]) => runs.reduce((total, run) => total + Object.keys(run.active).length, 0)

// The Usage pane: one compact row per account (or per model group) with the 5-hour
// and weekly windows side by side. Keep the feed's percent left for comparisons.

export type Gauge = { left: number | null; reset: string | null }
export type QuotaRow = {
  kind: 'row'; key: string; name: string; plan: string | null
  note: string | null; noteTone: 'warning' | undefined
  five: Gauge | null; week: Gauge | null; nested: boolean; summaryName?: string
}
export type QuotaSection = { key: string; title: string; muted: boolean; items: (QuotaRow | SpendRow)[] }
export type SpendRow = {
  kind: 'spend'; key: string; label: string; used: number | null; cap: number | null
  isOver: boolean; detail: string; secondary: boolean
}
export type Tightest = { name: string; window: string; left: number; reset: string | null }

const USAGE_PRIORITY = [
  { key: 'claude', title: 'Claude', muted: false },
  { key: 'codex', title: 'Codex', muted: false },
  { key: 'neon', title: 'Antigravity · Neon', muted: false },
  { key: 'agy-claude', title: 'Claude & GPT models', muted: true },
  { key: 'other', title: 'Other accounts', muted: true },
] as const
const PLAN_WORDS: Record<string, string> = { pro: 'Pro', plus: 'Plus', free: 'Free', max: 'Max', team: 'Team', ultra: 'Ultra' }

const planBadge = (plan: string | null | undefined) => {
  if (!plan || /unknown/i.test(plan)) return null
  return plan.split(/[\s_-]+/).map(word => PLAN_WORDS[word.toLowerCase()] ?? word).join(' ')
}

const isPrimary = (account: Account) => account.primary === true || account.account === 'primary'
const accountName = (account: Account) => present(account.label) ?? (isPrimary(account)
  ? account.runtime === 'claude' ? 'CLI seat' : account.runtime === 'codex' ? 'Main' : 'primary'
  : account.account)

const countdown = (atSeconds: number, nowSeconds: number) => ago((atSeconds - nowSeconds) * 1000)

// A window whose reset has passed reads as refreshing until the feed supplies a new figure.
const gauge = (window: QuotaWindow | undefined, now: number): Gauge | null => {
  if (!window) return null
  if (window.reset_passed || (window.resets_at !== null && window.resets_at <= now)) return { left: null, reset: 'refreshing' }
  const left = window.left_percent === null ? null : Math.round(Math.max(0, Math.min(100, window.left_percent)))
  return { left, reset: window.resets_at === null ? null : countdown(window.resets_at, now) }
}

const pick = (windows: QuotaWindow[], label: string) => windows.find(w => windowLabel(w.name) === label)

const accountNote = (account: Account, now: number): { note: string | null; tone: 'warning' | undefined } => {
  if (account.state === 'cooldown' && account.cooldown_until !== null && account.cooldown_until > now) {
    return { note: `limit hit · back in ${countdown(account.cooldown_until, now)}`, tone: 'warning' }
  }
  if (account.state === 'disabled') return { note: 'turned off', tone: undefined }
  if (account.windows.length === 0) return { note: 'no figures yet', tone: undefined }
  if (account.updated_at !== null && now - account.updated_at > STALE_AFTER_SECONDS) {
    return { note: `updated ${ago((now - account.updated_at) * 1000)} ago`, tone: undefined }
  }
  return { note: null, tone: undefined }
}

const spendLabel = (item: Spend) => {
  if (present(item.label)) return item.label!
  const name = item.account
  const days = /^(\d+)d$/.exec(item.period)?.[1]
  const period = item.period === 'week' ? 'this week' : days ? Number(days) >= 3650 ? 'all time' : `${days} days` : item.period
  return `${name} · ${period}`
}

export const appRow = (limits: Limit[], nowMs: number): QuotaRow => {
  const now = nowMs / 1000
  const windows: QuotaWindow[] = limits.map(limit => {
    const reset = limit.resetsAt === null ? NaN : Date.parse(limit.resetsAt) / 1000
    return { name: limit.kind, group: null, left_percent: 100 - limit.percent, resets_at: Number.isFinite(reset) ? reset : null }
  })
  return {
    kind: 'row', key: 'app', name: 'This app', plan: null,
    note: limits.length ? null : 'waiting for the first reply', noteTone: undefined,
    five: gauge(pick(windows, '5-hour'), now), week: gauge(pick(windows, 'Weekly'), now), nested: false,
  }
}

export const usageView = (usage: Usage | null, limits: Limit[], nowMs: number) => {
  const now = nowMs / 1000
  const spend = usage?.spend ?? []
  const spendAccounts = new Set(spend.map(item => item.account))
  // An account's `section` in config gives its OpenRouter key figures a section of their own, after Neon.
  const keySections = [...new Set(spend.map(item => present(item.section)).filter(text))]
  const order = [
    ...USAGE_PRIORITY.slice(0, 3),
    ...keySections.map(title => ({ key: `key:${title}`, title, muted: false })),
    ...USAGE_PRIORITY.slice(3),
  ]
  const sections: QuotaSection[] = order.map(section => ({ ...section, items: [] }))
  const add = (key: string, item: QuotaRow | SpendRow) =>
    sections.find(section => section.key === key)!.items.push(item)
  add('claude', appRow(limits, nowMs))
  for (const account of usage?.accounts ?? []) {
    if (account.state === 'disabled' && !isPrimary(account)) continue
    const provider = account.provider ?? account.runtime
    // A seat csa read with /usage carries checked_at (possibly null); the primary is one even in
    // older feeds that predate the field.
    const planSeat = provider === 'claude' && (isPrimary(account) || account.checked_at !== undefined)
    const spendOnly = (account.kind != null && account.kind !== 'subscription') || account.windows.length === 0
    if (!planSeat && provider === 'claude' && spendOnly && spendAccounts.has(account.account)) continue
    if (provider === 'opencode') continue
    const name = accountName(account)
    const plan = planBadge(account.plan)
    const status = accountNote(account, now)
    const capacity = account.max_jobs == null ? null
      : account.running_jobs == null ? `up to ${account.max_jobs} jobs` : `${account.running_jobs}/${account.max_jobs} jobs`
    const withCapacity = (note: string | null) => [capacity, note].filter(Boolean).join(' · ') || null
    const row = (label: string, windows: QuotaWindow[], options: Partial<QuotaRow> = {}): QuotaRow => ({
      kind: 'row', key: `${account.runtime}-${account.account}-${label}`, name: label, plan,
      note: withCapacity(status.note), noteTone: status.tone, nested: false,
      five: gauge(pick(windows, '5-hour'), now), week: gauge(pick(windows, 'Weekly'), now), ...options,
    })
    if (planSeat) {
      const observed = account.checked_at != null && account.updated_at !== null
      const fresh = observed && now - account.updated_at! <= STALE_AFTER_SECONDS
      const checked = account.checked_at == null ? null : `checked ${ago((now - account.checked_at) * 1000)} ago`
      const lastReading = fresh && account.check_failed ? `figures from ${ago((now - account.updated_at!) * 1000)} ago` : null
      const note = [checked, account.check_failed ? 'refresh failed' : observed && !fresh ? 'figures expired' : status.note, lastReading]
        .filter(Boolean).join(' · ') || null
      add('claude', row(name, fresh ? account.windows.filter(w => w.group === null) : [], { note: withCapacity(note) }))
      const fable = fresh ? account.windows.filter(w => w.group === 'Fable') : []
      if (fable.length) add('claude', row('Fable', fable, { plan: null, nested: true, note: null, noteTone: undefined }))
    } else if (provider === 'codex' && isPrimary(account) && plan !== 'Free') {
      add('codex', row(name, account.windows, { summaryName: `Codex ${name}` }))
    } else if (provider === 'antigravity') {
      const groups = [...new Set(account.windows.map(w => w.group))]
      for (const group of groups.length ? groups : [null]) {
        const windows = account.windows.filter(w => w.group === group)
        const label = group?.toLowerCase()
        const section = label == null || label === 'gemini models' ? 'neon' : label === 'claude and gpt models' ? 'agy-claude' : 'other'
        add(section, row(section === 'other' ? `${name} · ${group}` : name, windows, {
          key: `${provider}-${account.account}-${group}`, summaryName: `Neon · ${name}`,
        }))
      }
    } else {
      add('other', row(name, account.windows))
    }
  }

  for (const item of spend) {
    const section = present(item.section)
    const isOver = item.over_cap ?? (item.used_usd !== null && item.cap_usd !== null && item.used_usd > item.cap_usd)
    const used = item.used_usd === null ? 'unknown' : usd(item.used_usd)
    const detail = item.cap_usd === null ? used
      : isOver && item.used_usd !== null ? `${used} of ${usd(item.cap_usd)} · ${item.used_usd === item.cap_usd ? 'at cap' : `${usd(item.used_usd - item.cap_usd)} over`}`
      : `${used} of ${usd(item.cap_usd)}`
    const label = section ? item.period === 'month' ? 'This month' : 'This week · soft cap' : spendLabel(item)
    add(section ? `key:${section}` : 'other', { kind: 'spend', key: `${item.account}-${item.source ?? 'local'}-${item.period}`,
      label, used: item.used_usd, cap: item.cap_usd, isOver, detail, secondary: Boolean(section) && item.period !== 'month' })
  }
  for (const title of keySections) {
    sections.find(section => section.key === `key:${title}`)!.items.sort(
      (a, b) => Number(a.kind === 'spend' && a.secondary) - Number(b.kind === 'spend' && b.secondary),
    )
  }

  let tightest: Tightest | null = null
  for (const section of sections) {
    if (section.muted) continue
    for (const item of section.items) {
      if (item.kind !== 'row' || item.nested) continue
      for (const [window, value] of [['5-hour', item.five], ['weekly', item.week]] as const) {
        if (value?.left == null || (tightest && tightest.left <= value.left)) continue
        tightest = { name: item.summaryName ?? item.name, window, left: value.left, reset: value.reset }
      }
    }
  }
  return { sections: sections.filter(section => section.items.length > 0), tightest }
}

// What the chat cost: this session's own figure and every csa job it started, by model.

type PricedKind = Exclude<CostKind, 'none'>
type CostAmount = { usd: number; kind: PricedKind }
type ModelCost = { model: string; amounts: CostAmount[]; missingJobs: number; missingAgents: number }
export type CostSummary = { total: number | null; models: ModelCost[] }

const jobCost = (job: Job): CostAmount | null => {
  const cost = job.cost
  return cost && cost.usd !== null && cost.kind !== 'none' ? { usd: cost.usd, kind: cost.kind } : null
}

export const combinedCost = (sessionUsd: number | null, jobs: Job[]) => jobs.reduce((total, job) => {
  const usd = jobCost(job)?.usd
  return usd == null ? total : (total ?? 0) + usd
}, sessionUsd)

export const costSummary = (sessionUsd: number | null, mainModel: string | null, native: AgentInfo[], jobs: Job[]): CostSummary => {
  const groups = new Map<string, { amounts: Map<PricedKind, number>; missingJobs: number; missingAgents: number }>()
  const groupFor = (model: string) => {
    const previous = groups.get(model)
    if (previous) return previous
    const group = { amounts: new Map<PricedKind, number>(), missingJobs: 0, missingAgents: 0 }
    groups.set(model, group)
    return group
  }
  const addAmount = (model: string, cost: CostAmount) => {
    const { amounts } = groupFor(model)
    amounts.set(cost.kind, (amounts.get(cost.kind) ?? 0) + cost.usd)
  }
  // The host's total already includes its native agents. If their live costs are newer than
  // the band snapshot, leave that snapshot together until the next refresh reconciles them.
  const agentsUsd = native.reduce((sum, agent) => sum + (agent.cost?.usd ?? 0), 0)
  const canSplit = sessionUsd !== null && agentsUsd <= sessionUsd
  if (canSplit) {
    addAmount(modelName(mainModel) ?? 'Main conversation', { usd: sessionUsd - agentsUsd, kind: 'api_estimate' })
    for (const agent of native) {
      const model = modelName(agent.model) ?? 'Subagents'
      const value = agent.cost?.usd
      if (value === undefined) groupFor(model).missingAgents++
      else addAmount(model, { usd: value, kind: 'api_estimate' })
    }
  } else if (sessionUsd !== null) {
    addAmount('Claude session', { usd: sessionUsd, kind: 'api_estimate' })
  }
  // One model can have billed calls, estimates and jobs with no figures yet.
  for (const job of jobs) {
    const model = modelName(job.model) ?? runtimeName(job.runtime)
    const cost = jobCost(job)
    if (cost) addAmount(model, cost)
    else groupFor(model).missingJobs++
  }
  const ordered = [...groups].map(([model, { amounts, missingJobs, missingAgents }]) => ({
    model, missingJobs, missingAgents,
    amounts: [...amounts].map(([kind, usd]) => ({ kind, usd })).sort((a, b) => b.usd - a.usd),
    subtotal: amounts.size ? [...amounts.values()].reduce((sum, usd) => sum + usd, 0) : -1,
  })).sort((a, b) => b.subtotal - a.subtotal)
  return { total: combinedCost(sessionUsd, jobs), models: ordered.map(({ subtotal, ...cost }) => cost) }
}

// Bars: SVG in px, shared by the band and panes. Fill grows with usage.

const CALM = '#5b8fd9'
const LOW = '#d99a2b'
const OUT = '#d9534f'

export const percentUsed = (left: number | null) => left === null ? null : 100 - left
export const usedTone = (used: number | null) => used === null ? undefined : used >= 95 ? 'error' : used >= 80 ? 'warning' : undefined

export const bar = (fill: number | null, width: number, muted = false, height = 6) => {
  const value = Math.max(0, Math.min(100, fill ?? 0))
  const warning = usedTone(value)
  const tone = muted ? '#929292' : warning ? { error: OUT, warning: LOW }[warning] : CALM
  const filled = fill === null ? 0 : Math.max(value > 0 ? 3 : 0, Math.round((value / 100) * width))
  const shape = `height="${height}" rx="${height / 2}"`
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">` +
    `<rect width="${width}" ${shape} fill="#808080" fill-opacity="0.28"/>` +
    (filled ? `<rect width="${filled}" ${shape} fill="${tone}"/>` : '') + '</svg>'
  )
}

// Spend against a cap: full and red once over it.
export const spendBar = (used: number | null, cap: number | null, width: number) => {
  if (used === null || cap === null || cap <= 0) return bar(null, width)
  return bar(Math.min(100, (used / cap) * 100), width)
}
