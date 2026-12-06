import type { AgentInfo } from 'claude-code'

import type { Account, Job, Limit, Peek, QuotaWindow, Spend, Usage } from '../../types'

const STALE_AFTER_SECONDS = 1800 // Matches usage_view.py.
const WINDOW_LABELS: Record<string, string> = { '5h': '5-hour', five_hour: '5-hour', week: 'Weekly', seven_day: 'Weekly' }

export const windowLabel = (name: string) => WINDOW_LABELS[name] ?? name.replace(/_/g, ' ')

const record = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
const text = (value: unknown): value is string => typeof value === 'string'
const number = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
const nullableText = (value: unknown): value is string | null => value === null || text(value)
const nullableNumber = (value: unknown): value is number | null => value === null || number(value)
const arrayOf = <T>(value: unknown, check: (row: unknown) => row is T): value is T[] =>
  Array.isArray(value) && value.every(check)

const isJob = (row: unknown): row is Job =>
  record(row) && text(row.job_id) && /^[a-z0-9][a-z0-9-]{0,63}$/.test(row.job_id) &&
  text(row.runtime) && nullableText(row.model) &&
  text(row.state) && text(row.title) && text(row.cwd) && nullableText(row.session_id) &&
  nullableNumber(row.started_at) && nullableText(row.heartbeat)

const isWindow = (row: unknown): row is QuotaWindow =>
  record(row) && text(row.name) && nullableText(row.group) &&
  nullableNumber(row.left_percent) && nullableNumber(row.resets_at)

const isAccount = (row: unknown): row is Account =>
  record(row) && text(row.runtime) && text(row.account) && nullableText(row.plan) &&
  text(row.state) && nullableNumber(row.cooldown_until) && nullableNumber(row.updated_at) &&
  arrayOf(row.windows, isWindow)

const isSpend = (row: unknown): row is Spend =>
  record(row) && text(row.account) && text(row.period) && nullableNumber(row.used_usd) && nullableNumber(row.cap_usd)

export const parseJobs = (payload: unknown): Job[] | null =>
  record(payload) && arrayOf(payload.jobs, isJob) ? payload.jobs : null

export const parseUsage = (payload: unknown): Usage | null =>
  record(payload) && arrayOf(payload.accounts, isAccount) && arrayOf(payload.spend, isSpend)
    ? { accounts: payload.accounts, spend: payload.spend }
    : null

const present = (value: unknown) => text(value) && value.trim() ? value : null

export const parsePeek = (payload: unknown, id: string): Peek | null => {
  if (!record(payload) || payload.job_id !== id || !text(payload.state) || !Array.isArray(payload.tool_calls)) return null
  return {
    state: payload.state,
    model: present(payload.worker_model) ?? present(payload.model),
    now: present(payload.now),
    message: present(payload.message),
    tools: payload.tool_calls.filter(record).map(call => {
      const status = present(call.status)
      return [
        present(call.tool) ?? 'Tool', present(call.summary), status && `(${status})`,
        present(call.error) ?? present(call.result),
      ].filter(Boolean).join(' · ')
    }),
    lastNote: present(payload.last_note),
    lastMessage: present(payload.last_message),
  }
}

const isWindowsPath = (path: string) => /^(?:[a-z]:[\\/]|[\\/]{2}[^\\/])/i.test(path)
const comparablePath = (path: string) => isWindowsPath(path)
  ? path.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase()
  : path.replace(/\/+$/, '') || '/'

export const sessionJobs = (jobs: Job[], sessionId: string, cwd: string) => {
  const dir = comparablePath(cwd)
  return jobs.filter(job => job.session_id === null ? comparablePath(job.cwd) === dir : job.session_id === sessionId)
}

export const activeJob = (job: Job) => job.state === 'queued' || job.state === 'running' || job.state === 'waiting'

export const heartbeatLine = (job: Job) => job.heartbeat?.replace(/\s+/g, ' ').trim() || null
export const jobName = (job: Job) => job.title || job.model || job.runtime

export const ago = (ms: number) => {
  const minutes = Math.floor(ms / 60_000)
  if (minutes < 1) return '<1m'
  if (minutes < 60) return `${minutes}m`
  if (minutes < 1440) return `${Math.floor(minutes / 60)}h ${minutes % 60}m`
  return `${Math.floor(minutes / 1440)}d ${Math.floor((minutes % 1440) / 60)}h`
}

const age = (startedAt: number | undefined | null, now: number) =>
  startedAt == null ? 'age unavailable' : ago(now - startedAt)

export const nativeAgentRow = (agent: AgentInfo, now: number) => ({
  name: agent.description || agent.type,
  detail: `${agent.model || 'model unavailable'} · ${agent.status} · ${age(agent.startTime, now)}`,
})

export const jobRow = (job: Job, now: number) => ({
  name: jobName(job),
  detail: `${job.model || 'model unavailable'} · ${job.state} · ${age(job.started_at === null ? null : job.started_at * 1000, now)}`,
  heartbeat: heartbeatLine(job),
})

const countdown = (at: number, now: number) => ago((at - now) * 1000)
const usd = (value: number | null) => value === null ? 'unknown' : `$${value.toFixed(2)}`

const quotaWindowRow = (window: QuotaWindow, now: number) => {
  const label = windowLabel(window.name)
  const expired = window.resets_at !== null && window.resets_at <= now
  const reset = window.resets_at === null ? 'reset time unknown'
    : expired ? 'reset passed · stale' : `resets in ${countdown(window.resets_at, now)}`
  const left = window.left_percent === null ? null : Math.max(0, Math.min(100, window.left_percent))
  return {
    name: window.group ? `${label} · ${window.group}` : label,
    left,
    detail: `${left === null ? 'quota unknown' : `${Number(left.toFixed(1))}% left`} · ${reset}`,
  }
}

export const appQuotaWindows = (limits: Limit[], nowMs: number) =>
  limits.map(limit => {
    const resetMs = limit.resetsAt === null ? NaN : Date.parse(limit.resetsAt)
    return quotaWindowRow({
      name: limit.kind, group: null, left_percent: 100 - limit.percent,
      resets_at: Number.isFinite(resetMs) ? resetMs / 1000 : null,
    }, nowMs / 1000)
  })

export const quotaRows = (usage: Usage, nowMs: number) => {
  const now = nowMs / 1000
  const accounts = usage.accounts.map(account => {
    const cooled = account.state === 'cooldown' && account.cooldown_until !== null && account.cooldown_until > now
      ? ` · ${countdown(account.cooldown_until, now)} left`
      : ''
    const stale = account.updated_at !== null && now - account.updated_at > STALE_AFTER_SECONDS
    return {
      name: `${account.runtime} / ${account.account}`,
      detail: `${account.plan || 'plan unknown'} · ${account.state}${cooled}${stale ? ' · stale' : ''}`,
      stale,
      windows: account.windows.map(window => quotaWindowRow(window, now)),
    }
  })
  const spend = usage.spend.map(item => `${item.account} · ${item.period} · ${usd(item.used_usd)} / ${usd(item.cap_usd)}`)
  return { accounts, spend }
}

// SVG bars are shared by the band and the quota pane. Color follows usage in both.
export const bar = (percent: number | null, width: number, remaining = false) => {
  const measured = percent ?? 0
  const used = remaining ? 100 - measured : measured
  const fill = used >= 95 ? '#e5484d' : used >= 80 ? '#e0a030' : '#2f7de1'
  const filled = Math.round((Math.min(measured, 100) / 100) * width)
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="8" viewBox="0 0 ${width} 8">` +
    `<rect width="${width}" height="8" rx="4" fill="#808080" fill-opacity="0.3"/>` +
    `<rect width="${filled}" height="8" rx="4" fill="${fill}"/></svg>`
  )
}
