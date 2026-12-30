export type CostKind = 'billed' | 'api_estimate' | 'none'
export type JobCost = {
  usd: number | null
  kind: CostKind
  tokens?: { input: number | null; output: number | null; cache_read: number | null; cache_write: number | null } | null
}

export type JobBackend = 'local' | 'bridge' | 'ssh' | 'codespace' | 'cloud'

// The fields after `heartbeat` come from newer csa releases; an older feed leaves them out.
export type Job = {
  job_id: string
  runtime: string
  model: string | null
  state: string
  title: string
  cwd: string
  session_id: string | null
  started_at: number | null
  heartbeat: string | null
  backend?: JobBackend
  read_only?: boolean
  account?: string | null
  account_plan?: string | null
  effort?: string | null
  parent_job?: string | null
  continues?: string | null
  continued_by?: string | null
  chain_context?: boolean
  outcome?: string | null
  duration_seconds?: number | null
  cost?: JobCost | null
}

export type QuotaWindow = {
  name: string
  group: string | null
  left_percent: number | null
  resets_at: number | null
  reset_passed?: boolean
}

export type Account = {
  runtime: string
  account: string
  // The runtime's main login, whatever it is called; older feeds leave it out and call it "primary".
  primary?: boolean
  plan: string | null
  state: string
  cooldown_until: number | null
  updated_at: number | null
  checked_at?: number | null
  check_failed?: boolean
  running_jobs?: number | null
  max_jobs?: number | null
  windows: QuotaWindow[]
  label?: string | null
  provider?: string | null
  kind?: string | null
}

export type Spend = {
  account: string
  period: string
  used_usd: number | null
  cap_usd: number | null
  label?: string | null
  over_cap?: boolean
  source?: string
  section?: string | null
}
export type Usage = { accounts: Account[]; spend: Spend[] }
// `failed`: the last read failed and `data` is the one before it.
export type Reading<T> = { at: number; data: T | null; failed?: true }
// `at`: the last read or refresh attempt; `generatedAt`: when csa made the figures (epoch seconds).
export type QuotaReading = Reading<Usage> & { generatedAt: number | null; refreshing: boolean; refreshFailed?: boolean }

export type Peek = {
  threadId?: string
  state: string
  // The ending as csa reports it (`success`, `paused`, `usage_limit`, ...); null while it runs.
  outcome: string | null
  model: string | null
  now: string | null
  message: string | null
  tools: string[]
  lastNote: string | null
  lastMessage: string | null
}

// One item of the live feed (`csa peek <job> --json --since <cursor>`, docs/live-feed.md).
export type LiveKind = 'thinking' | 'message' | 'step' | 'notice' | 'note' | 'question'
export type LiveItem = { kind: LiveKind; text: string }
// One read of the live feed, as parsed.
export type LiveRead = {
  cursor: string
  reset: boolean
  running: boolean
  state: string
  outcome: string | null
  heartbeat: string | null
  items: LiveItem[]
  skipped: number
}
// What the detail view keeps of a job's live feed: its items oldest first, each with a number for
// its key. `failed`: the last read failed and the items are from before it.
export type Live = {
  cursor: string
  running: boolean
  state: string
  outcome: string | null
  heartbeat: string | null
  items: (LiveItem & { n: number })[]
  next: number
  failed?: true
}

// `model`: the row's model and effort, shown before the peek arrives. `failed`: the last read
// failed and `data`, if any, is from before it. `live`: the job's live feed, read while it runs.
export type JobDetail = {
  remote?: boolean
  request: number; id: string; title: string; model?: string | null; loading: boolean; data: Peek | null; failed?: true
  live?: Live | null
}

export type JobControlVerb = 'pause' | 'resume' | 'cancel'
// What the open job's detail is doing with a control (`csa pause|resume|cancel`), if anything:
// which command is running, whether a cancel waits for its Yes, or the last attempt's failure.
export type JobControl = { id: string; pending: JobControlVerb | null; confirmCancel: boolean; error: string | null }

export type Limit = { kind: string; percent: number; resetsAt: string | null }

export type WorkflowAgent = { at: number; name: string; model: string }
export type WorkflowRun = {
  runId: string
  total: number
  active: Record<string, WorkflowAgent>
  done: number
  failed: number
}

export type Snapshot = {
  at: number
  startedAt: number
  prompts: number
  contextPercent: number | null
  contextTokens: number | null
  contextWindow: number
  costUsd: number | null
  limits: Limit[]
  nativeActive: number
  runs: WorkflowRun[]
}

export type GitState = { at: number; branch: string | null; isWorktree: boolean; ahead: number; behind: number; changed: number }

export type TurnStat = {
  at: number
  durationMs: number
  model: string | null
  // The only observed main model, null after a model switch.
  costModel?: string | null
  cacheHit: number | null
  serverTools: Record<string, number>
}

export type Compactions = { since: number; count: number; before: number | null; after: number | null }

declare module 'claude-code' {
  interface PluginState {
    'cli-subagents': {
      snap: Snapshot | null
      warned: string[]
      lastTurn: TurnStat | null
      compactions: Compactions | null
      // The newest jobs of every session (`--all`), read only while the pane shows them.
      jobs: Reading<Job[]> | null
      quota: QuotaReading | null
      allJobs: boolean
      jobDetail: JobDetail | null
      // The session's jobs, read for the band even while the pane shows every job.
      sessionJobs: Reading<Job[]> | null
      // Finished rows the Agents pane shows: 0 folds them into one line.
      finishedShown: number
      // Why the last press on a row could not show its agent's transcript.
      viewDenied: { id: string; reason: string } | null
      // The open job's pause/resume/cancel, while it runs or waits for a cancel's Yes.
      jobControl: JobControl | null
      git: GitState | null
      // Workflow runs by run id, from `agent.spawn` and each agent's own `turn.complete`
      // (`$.agent.list()` leaves workflow agents out): when last touched, finished counts, and the
      // agents still out, each with its spawn time.
      runTally: Record<string, { at: number; done: number; failed: number; active: Record<string, number | WorkflowAgent> }>
    }
  }
}
