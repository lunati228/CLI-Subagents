// Adapted from desktop-statusline 0.2.1, Copyright (c) 2026 George Liu.
// The upstream MIT license is in this directory.
import { atom, read, update } from 'claude-code'
import type { EngineInterface, ModelUsage, ProcessRunResult, Register, RenderInput } from 'claude-code'

import type { Job, Limit, Snapshot, WorkflowRun } from '../../types'
import {
  activeJob, ago, appQuotaWindows, bar, jobName, jobRow, nativeAgentRow,
  parseJobs, parsePeek, parseUsage, quotaRows, sessionJobs, windowLabel,
} from './data'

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

const ACTIVE = ['pending', 'running', 'waiting']

const REFRESH_MS = 60_000
const WARN_AT = [95, 80]
const LABEL_CELLS = 8
const PERCENT_CELLS = 5
const DETAIL_GAP = 2
const METER_GAP = 3
// Desktop metrics in CSS px, measured from screenshots of the band: a Box `width` cell, one
// column of `bodyColumns`, and an average glyph of the band's proportional font. Bars are SVG
// in px, so the limits row is fitted in px, keeping 5% spare for the estimate.
const CELL_PX = 15
const COL_PX = 12.5
const CHAR_PX = 13
const SPARE = 0.95
const MIN_BAR_PX = 60
const MIN_COMPACT_BAR_PX = 40
const MAX_BAR_PX = 180

const tone = (percent: number) => (percent >= 95 ? 'error' : percent >= 80 ? 'warning' : undefined)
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

  const snap: Snapshot = {
    at: now,
    startedAt: usage.startedAt,
    prompts,
    contextPercent: contextTokens === undefined ? null : Math.round((contextTokens / contextWindow) * 100),
    contextTokens: contextTokens ?? null,
    contextWindow,
    costUsd: usage.cost?.usd ?? null,
    limits,
    nativeActive: agents.filter(a => ACTIVE.includes(a.status)).length,
    runs,
  }

  await update($, snapshot, () => snap)
  await warn($, limits, now)
}

const AGENTS_PANE = 'csa-agents'
const QUOTA_PANE = 'csa-quota'
const BAND_MS = 60_000
const JOBS_PANE_MS = 10_000
const QUOTA_PANE_MS = 30_000
const COMMAND_TIMEOUT_MS = 5_000
const USAGE_TIMEOUT_MS = 10_000 // The CLI can refresh uncached Antigravity accounts first.
const UNAVAILABLE = 'csa not available'

const jobs = atom({ plugin: 'cli-subagents', key: 'jobs' } as const, null)
const quota = atom({ plugin: 'cli-subagents', key: 'quota' } as const, null)
const allJobs = atom({ plugin: 'cli-subagents', key: 'allJobs' } as const, false)
const jobDetail = atom({ plugin: 'cli-subagents', key: 'jobDetail' } as const, null)

const payload = async (command: () => Promise<ProcessRunResult>): Promise<unknown> => {
  try {
    const result = await command()
    return result.exitCode === 0 && !result.isStdoutTruncated ? JSON.parse(result.stdout) : null
  } catch {
    return null
  }
}

const thisSession = async ($: EngineInterface, entries: Job[]) => {
  if (!entries.length) return entries
  const [id, cwd] = await Promise.all([$.session.id(), $.session.cwd()])
  return sessionJobs(entries, id, cwd)
}

const bandJobs = async ($: EngineInterface) => {
  const current = await read($, jobs)
  const entries = await thisSession($, (current?.data ?? []).filter(activeJob))
  return {
    count: entries.length,
    unavailable: current?.data === null,
  }
}

let panelsStarted = false
let pollingJobs = false
let pollingQuota = false
let peekRequest = 0

const loadJob = async ($: EngineInterface, id: string, title: string) => {
  const request = ++peekRequest
  await update($, jobDetail, before => request !== peekRequest ? before : ({
    request, id, title, loading: true, data: before?.id === id ? before.data : null,
  }))
  if (request !== peekRequest) return
  const result = await payload(() => $.process.run(['csa', 'peek', id, '--json'], { timeoutMs: COMMAND_TIMEOUT_MS }))
  const data = parsePeek(result, id)
  await update($, jobDetail, current => current?.request === request ? { ...current, loading: false, data } : current)
}

const clearJob = async ($: EngineInterface) => {
  peekRequest++
  await update($, jobDetail, () => null)
}

const pollJobs = async ($: EngineInterface, now: number, agentsShown: boolean) => {
  if (pollingJobs) return
  pollingJobs = true
  try {
    const [previous, showAll] = await Promise.all([read($, jobs), read($, allJobs)])
    const all = agentsShown && showAll
    const interval = agentsShown ? JOBS_PANE_MS : BAND_MS
    if (previous && now - previous.at < interval && (!all || previous.all)) return
    const result = await payload(() => all
      ? $.process.run(['csa', 'jobs', '--json', '--all'], { timeoutMs: COMMAND_TIMEOUT_MS })
      : $.process.run(['csa', 'jobs', '--json'], { timeoutMs: COMMAND_TIMEOUT_MS }))
    await update($, jobs, () => ({ at: now, data: parseJobs(result), all }))
  } finally {
    pollingJobs = false
  }
}

const pollQuota = async ($: EngineInterface, now: number) => {
  if (pollingQuota) return
  pollingQuota = true
  try {
    const previous = await read($, quota)
    if (previous && now - previous.at < QUOTA_PANE_MS) return
    const result = await payload(() => $.process.run(['csa', 'usage', '--json'], { timeoutMs: USAGE_TIMEOUT_MS }))
    await update($, quota, () => ({ at: now, data: parseUsage(result) }))
  } finally {
    pollingQuota = false
  }
}

const tick = async ($: EngineInterface) => {
  if (!(await isOnDesktop($))) return
  const [panes, now] = await Promise.all([$.ui.panes(), $.clock.now()])
  const shown = panes.find(pane => pane.isShown)?.id
  const agentsShown = shown === AGENTS_PANE && await read($, jobDetail) === null
  await Promise.all([
    pollJobs($, now, agentsShown),
    shown === QUOTA_PANE ? pollQuota($, now) : undefined,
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

const openPanel = async ($: EngineInterface, id: typeof AGENTS_PANE | typeof QUOTA_PANE) => {
  if (id === AGENTS_PANE) await clearJob($)
  const pane = await $.ui.open({ id, title: id === AGENTS_PANE ? 'Agents' : 'Usage', closeOnEscape: true })
  if (pane.isPlaced) await startPanelPolling($)
}

const renderPane = async ($: EngineInterface, e: RenderInput<'Pane', 'desktop'>) => {
  const { Box, Button, Svg, Text } = $.ui.resolve(e)
  const now = await $.clock.now()

  if (e.requestId === AGENTS_PANE) {
    const detail = await read($, jobDetail)
    if (detail !== null) {
      const { id, title, loading, data } = detail
      return (
        <Box flexDirection="column" rowGap={1}>
          <Box columnGap={2} alignItems="center">
            <Button key="csa-back" label="Back to agents" onPress={() => clearJob($)} />
            {loading ? <Text dimColor>{'Reading job details…'}</Text>
              : <Button key="csa-refresh-job" label="Refresh" onPress={() => loadJob($, id, title)} />}
          </Box>
          <Text bold wrap="wrap">{title}</Text>
          {!loading && data === null && <Text dimColor>{'Job details unavailable'}</Text>}
          {data && (
            <Box flexDirection="column" rowGap={1}>
              <Box flexDirection="column">
                <Text dimColor>{[data.model, data.state].filter(Boolean).join(' · ')}</Text>
                {data.now && <Text wrap="wrap">{data.now}</Text>}
                {data.message && data.message !== data.now && <Text wrap="wrap">{data.message}</Text>}
              </Box>
              <Box flexDirection="column">
                <Text bold>{'Recent tool calls'}</Text>
                {data.tools.length === 0 && <Text dimColor>{'No tool calls yet'}</Text>}
                {data.tools.map((line, i) => <Text key={`tool-${i}`} wrap="wrap">{line}</Text>)}
              </Box>
              {data.lastNote && (
                <Box flexDirection="column">
                  <Text bold>{'Latest note'}</Text>
                  <Text wrap="wrap">{data.lastNote}</Text>
                </Box>
              )}
              {data.lastMessage && (
                <Box flexDirection="column">
                  <Text bold>{'Latest output'}</Text>
                  <Text wrap="wrap">{data.lastMessage}</Text>
                </Box>
              )}
            </Box>
          )}
        </Box>
      )
    }

    const [native, current, showAll, snap] = await Promise.all([
      $.agent.list().catch(() => []), read($, jobs), read($, allJobs), read($, snapshot),
    ])
    const runs = snap?.runs ?? []
    const entries = showAll
      ? current?.all ? current.data ?? [] : []
      : await thisSession($, (current?.data ?? []).filter(activeJob))
    return (
      <Box flexDirection="column" rowGap={1}>
        <Box columnGap={2} alignItems="center">
          <Text bold>{'Agents'}</Text>
          <Button key="csa-all-jobs" label={showAll ? 'Show this session' : 'Show all jobs'} plain
            onPress={async () => {
              await update($, allJobs, value => !value)
              await tick($)
            }} />
        </Box>
        {native.map(agent => {
          const row = nativeAgentRow(agent, now)
          return (
            <Box key={`native-${agent.id}`} flexDirection="column">
              <Text>{row.name}</Text>
              <Text dimColor>{row.detail}</Text>
            </Box>
          )
        })}
        {entries.map(job => {
          const row = jobRow(job, now)
          return (
            <Box key={`job-${job.job_id}`} flexDirection="column" alignItems="flex-start">
              <Button key={`csa-${job.job_id}`} label={row.name} onPress={() => loadJob($, job.job_id, row.name)} />
              <Text dimColor>{`csa · ${job.runtime} · ${row.detail}`}</Text>
              {row.heartbeat && <Text wrap="wrap">{row.heartbeat}</Text>}
            </Box>
          )
        })}
        {runs.map(run => (
          <Box key={run.runId} flexDirection="column" rowGap={1}>
            <Box flexDirection="column">
              <Text bold>{`Workflow ${run.runId} · ${Object.keys(run.active).length} active`}</Text>
              <Text dimColor>{`${run.done}/${run.total} done${run.failed > 0 ? ` · ${run.failed} failed` : ''}`}</Text>
            </Box>
            {Object.entries(run.active).map(([id, agent]) => (
              <Box key={`workflow-${id}`} flexDirection="column" marginLeft={1}>
                <Text>{agent.name}</Text>
                <Text dimColor>{`${agent.model} · running · ${ago(now - agent.at)}`}</Text>
              </Box>
            ))}
          </Box>
        ))}
        {current?.data === null ? <Text dimColor>{UNAVAILABLE}</Text>
          : current === null || (showAll && !current.all) ? <Text dimColor>{'Reading csa jobs…'}</Text>
          : entries.length + native.length + runs.length === 0 ? <Text dimColor>{'No agents or jobs'}</Text> : null}
      </Box>
    )
  }

  const [current, snap, turn, compact] = await Promise.all([
    read($, quota), read($, snapshot), read($, lastTurn), read($, compactions),
  ])
  const appWindows = appQuotaWindows(snap?.limits ?? [], now)
  const rows = current?.data ? quotaRows(current.data, now) : null
  const windowRows = (windows: typeof appWindows) => windows.map((window, i) => (
    <Box key={`${window.name}-${i}`} flexDirection="column">
      <Text>{window.name}</Text>
      <Box columnGap={1} alignItems="center" flexWrap="wrap">
        <Svg source={bar(window.left, 80, true)} alt={window.detail} width={80} height={8} />
        <Text dimColor>{window.detail}</Text>
      </Box>
    </Box>
  ))
  return (
    <Box flexDirection="column" rowGap={1}>
      <Box flexDirection="column">
        <Text bold>{'Claude · this app'}</Text>
        {appWindows.length ? windowRows(appWindows) : <Text dimColor>{'Limits pending a response from Claude'}</Text>}
      </Box>
      {rows === null ? <Text dimColor>{current ? UNAVAILABLE : 'Reading csa usage…'}</Text> : (
        <Box flexDirection="column" rowGap={1}>
          {rows.accounts.length === 0 && <Text dimColor>{'No csa accounts'}</Text>}
          {rows.accounts.map(account => (
            <Box key={account.name} flexDirection="column">
              <Text bold>{account.name}</Text>
              <Text dimColor={!account.stale} color={account.stale ? 'warning' : undefined}>{account.detail}</Text>
              {account.windows.length === 0 && <Text dimColor>{'No quota figures'}</Text>}
              {windowRows(account.windows)}
            </Box>
          ))}
          {rows.spend.length > 0 && (
            <Box flexDirection="column">
              <Text bold>{'Spend caps'}</Text>
              {rows.spend.map(line => <Text key={line}>{line}</Text>)}
            </Box>
          )}
        </Box>
      )}
      {snap && (
        <Box flexDirection="column">
          <Text bold>{'Session'}</Text>
          <Text dimColor>{`${ago(now - snap.startedAt)} · ${snap.prompts} prompt${snap.prompts === 1 ? '' : 's'}${snap.costUsd === null ? '' : ` · $${snap.costUsd.toFixed(2)}`}`}</Text>
          {snap.contextTokens !== null && <Text dimColor>{`Context ${tokens(snap.contextTokens)} / ${tokens(snap.contextWindow)} tokens`}</Text>}
          {turn && turn.at >= snap.startedAt && (
            <Box flexDirection="column">
              <Text dimColor>{`Last turn ${elapsed(turn.durationMs)}${turn.model ? ` on ${turn.model}` : ''}${turn.cacheHit === null ? '' : ` · ${turn.cacheHit}% cache hit`}`}</Text>
              {Object.entries(turn.serverTools ?? {}).map(([name, count]) => (
                <Text key={name} dimColor>{`${name.replace(/_/g, ' ')} ×${count}`}</Text>
              ))}
            </Box>
          )}
          {compact && compact.since === snap.startedAt && (
            <Text dimColor>{`Compacted ${compact.count}×${compact.before === null || compact.after === null
              ? '' : ` · last ${tokens(compact.before)} → ${tokens(compact.after)}`}`}</Text>
          )}
        </Box>
      )}
    </Box>
  )
}

export const register: Register = (on, options) => {
  if (options.desktop_status === false) return
  // The main conversation's prompt-cache TTL (the `cache_ttl` option): 1 hour on a Claude
  // subscription within plan usage, 5 minutes with pay-as-you-go API billing, a cloud provider or usage credits.
  const cacheTtlMs = options.cache_ttl === '5m' ? 5 * 60_000 : 60 * 60_000
  on('session.start', async ($, e, next) => {
    const started = await next(e)
    await Promise.all([refresh($), startPanelPolling($)])
    $.clock.every(REFRESH_MS, () => void refresh($))

    return started
  })

  on('session.attach', { surface: 'desktop' }, async ($, e, next) => {
    const attached = await next(e)
    await Promise.all([refresh($), startPanelPolling($)])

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
      await update($, lastTurn, () => ({
        at,
        durationMs: e.durationMs,
        model: e.usage?.model ?? null,
        cacheHit: e.usage ? cacheHit(e.usage) : null,
        serverTools: serverTurnId === e.turnId ? serverTools : {},
      }))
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

  // A spawned agent shows as running only once it has started; look again shortly after.
  on('tool.call', { tool: 'Agent' }, ($, e, next) => {
    $.clock.after(2000, () => void refresh($))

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

  on('ui.render', { component: 'Pane' }, ($, e, next) => {
    if (e.surface !== 'desktop' || (e.requestId !== AGENTS_PANE && e.requestId !== QUOTA_PANE)) return next(e)
    return renderPane($, e)
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (e.surface !== 'desktop' || e.props.hasSurvey) return next(e)

    const snap = await read($, snapshot)
    if (snap === null) return next(e)

    const { Box, Button, Svg, Text } = $.ui.resolve(e)

    const meter = (name: string, percent: number | null, detail: string, barPx: number) => (
      <Box flexDirection="row" alignItems="center">
        <Box width={LABEL_CELLS} flexShrink={0}>
          <Text>{name}</Text>
        </Box>
        {percent === null ? (
          <Text dimColor>{'waiting for first response'}</Text>
        ) : (
          <Box flexDirection="row" alignItems="center" flexShrink={0}>
            <Svg source={bar(percent, barPx)} alt={`${name} ${percent}% used`} width={barPx} height={8} />
            <Box width={PERCENT_CELLS} justifyContent="flex-end">
              <Text color={tone(percent)}>{`${percent}%`}</Text>
            </Box>
          </Box>
        )}
        {detail && (
          <Box marginLeft={DETAIL_GAP} flexShrink={1}>
            <Text dimColor wrap="truncate-end">{detail}</Text>
          </Box>
        )}
      </Box>
    )

    // Fit the limit meters on one row: try "resets in 2h 8m", then "↻ 2h 8m", and stack them
    // (the one case of 5 lines) only when even the short form leaves a bar under MIN_BAR_PX.
    const availPx = e.props.bodyColumns * COL_PX * SPARE
    const fixedPx = (LABEL_CELLS + PERCENT_CELLS + DETAIL_GAP) * CELL_PX
    const n = Math.max(1, snap.limits.length)
    const fit = (isLong: boolean) => {
      const details = snap.limits.map(l => (l.resetsAt ? `${isLong ? 'resets in ' : '↻ '}${until(l.resetsAt, snap.at)}` : ''))
      const textPx = details.reduce((sum, d) => sum + d.length * CHAR_PX, 0)
      const barPx = Math.floor((availPx - n * fixedPx - (n - 1) * METER_GAP * CELL_PX - textPx) / n)
      return { details, barPx: Math.min(MAX_BAR_PX, barPx) }
    }
    const long = fit(true)
    const { details: resetDetails, barPx: sharedBar } = long.barPx >= MIN_BAR_PX ? long : fit(false)
    const isStacked = sharedBar < MIN_BAR_PX
    const longestPx = Math.max(0, ...resetDetails.map(detail => detail.length * CHAR_PX))
    const roomForReset = availPx >= fixedPx + longestPx + MIN_COMPACT_BAR_PX
    const details = roomForReset ? resetDetails : []
    const limitBar = isStacked
      ? Math.max(MIN_COMPACT_BAR_PX, Math.min(MAX_BAR_PX, Math.floor(availPx - fixedPx - (roomForReset ? longestPx : 0))))
      : sharedBar
    const used = snap.contextTokens === null ? '' : `${tokens(snap.contextTokens)} / ${tokens(snap.contextWindow)}`
    const contextRoomPx = Math.floor(availPx - fixedPx - used.length * CHAR_PX)
    const roomForTokens = contextRoomPx >= MIN_COMPACT_BAR_PX
    const contextBar = Math.max(MIN_COMPACT_BAR_PX, Math.min(isStacked ? limitBar : 2 * limitBar, roomForTokens ? contextRoomPx : availPx - fixedPx))

    const turn = await read($, lastTurn)
    const idleMs = turn && !e.props.isWorking && turn.at >= snap.startedAt ? Math.max(0, snap.at - turn.at) : null
    const isCold = idleMs !== null && idleMs >= cacheTtlMs
    const csa = await bandJobs($)
    const workflowActive = (snap.runs ?? []).reduce((total, run) => total + Object.keys(run.active).length, 0)
    const active = (snap.nativeActive ?? 0) + csa.count + workflowActive
    const agentsLabel = active === 0 ? 'No active subagents' : `${active} active subagent${active === 1 ? '' : 's'}`
    // The band is one site for every plugin: what the plugins beneath draw stays, under this one.
    const below = await next(e)

    return (
      <Box flexDirection="column" rowGap={1}>
        <Box flexDirection="column">
          {meter('Context', snap.contextPercent, roomForTokens ? used : '', contextBar)}
          {snap.limits.length > 0 && (
            <Box flexDirection={isStacked ? 'column' : 'row'} columnGap={METER_GAP}>
              {snap.limits.map((l, i) => meter(windowLabel(l.kind), l.percent, details[i] ?? '', limitBar))}
            </Box>
          )}
        </Box>
        <Box flexDirection="row" flexWrap="wrap" columnGap={2} alignItems="center">
          <Button key={AGENTS_PANE} label={agentsLabel} onPress={() => openPanel($, AGENTS_PANE)} />
          <Button key={QUOTA_PANE} label="Usage" onPress={() => openPanel($, QUOTA_PANE)} />
          {idleMs !== null && (
            <Text dimColor={!isCold} color={isCold ? 'warning' : undefined}>
              {`Cache · ${ago(idleMs)} idle${isCold ? ' · cold' : ''}`}
            </Text>
          )}
          {csa.unavailable && <Text dimColor>{'csa not available'}</Text>}
        </Box>
        {below}
      </Box>
    )
  })
}
