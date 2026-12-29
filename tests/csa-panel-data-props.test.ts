import { expect, test } from 'claude-code/testing'

import { activeJob, agentRows, canControl, combinedCost, costSummary, endedJobs, parseJobs, parseUsage, sessionJobs, usageView } from '../hooks/csa-status/data'
import { job, now, remoteJob } from './csa-panel-fixtures'

// Properties of the pane's figures over seeded random feeds. A failure names its seed.
const generator = (seed: number) => {
  let state = seed + 1
  const next = () => {
    state = (state * 48271) % 2147483647
    return state / 2147483647
  }
  for (let warm = 0; warm < 5; warm++) next() // neighbouring seeds start out alike
  const integer = (low: number, high: number) => low + Math.floor(next() * (high - low + 1))
  return { integer, chance: (p: number) => next() < p, choice: <T>(options: readonly T[]): T => options[integer(0, options.length - 1)]! }
}

const cents = (usd: number | null) => Math.round((usd ?? 0) * 100)

const each = (cases: number, check: (g: ReturnType<typeof generator>) => void) => {
  for (let seed = 0; seed < cases; seed++) {
    try {
      check(generator(seed))
    } catch (error) {
      throw new Error(`seed ${seed}: ${error instanceof Error ? error.message : error}`)
    }
  }
}

// 22d8a2e, aa9ecb2, 98377ac, 71d4843: a seat's figures were missing, stale, or another seat's, and the
// closest limit named a pool with more room than the fullest one.
test('every account shows its own current figures, and the closest limit is the fullest one shown', () => {
  each(300, g => {
    const expected: { key: string; five: number | null; week: number | null }[] = []
    let closest: number | null = null
    const accounts = Array.from({ length: g.integer(1, 5) }, (_, index) => {
      const runtime = g.choice(['claude', 'codex', 'antigravity'])
      const account = index === 0 ? 'primary' : `seat-${index}`
      const age = g.choice([10, 1700, 2000, 90000])
      const group = runtime === 'antigravity' ? 'Gemini Models' : null
      const windows = (['5h', 'week'] as const).filter(() => g.chance(0.8)).map(name => ({
        name, group, left_percent: g.integer(0, 1000) / 10, resets_at: now + g.choice([-60, 600, 86400]),
      }))
      const left = (name: string) => {
        const window = windows.find(item => item.name === name)
        // A passed reset, or a plan reading past half an hour, is no longer this window's figure.
        if (!window || window.resets_at <= now || (runtime === 'claude' && age > 1800)) return null
        // Other codex accounts sit in the muted section, which the closest limit leaves out.
        if (runtime !== 'codex' || account === 'primary') closest = Math.min(closest ?? 101, window.left_percent)
        return Math.round(window.left_percent)
      }
      expected.push({
        key: group ? `antigravity-${account}-${windows.length ? group : null}` : `${runtime}-${account}`, five: left('5h'), week: left('week'),
      })
      return {
        runtime, account, plan: g.choice([null, 'pro', 'max-5x']), state: 'ok', cooldown_until: null, max_jobs: 2,
        updated_at: now - age, windows, ...(runtime === 'claude' ? { checked_at: now - 5, check_failed: age > 1000 } : {}),
      }
    })
    const view = usageView(parseUsage({ accounts, spend: [] }), [], now * 1000)
    const rows = view.sections.flatMap(section => section.items).flatMap(item => item.kind === 'row' ? [item] : [])
    for (const { key, five, week } of expected) {
      const found = rows.filter(row => row.key === key || row.key.startsWith(`${key}-`))
      expect([key, found.map(row => [row.five?.left ?? null, row.week?.left ?? null])]).toEqual([key, [[five, week]]])
    }
    expect(view.tightest?.left ?? null).toBe(closest === null ? null : Math.round(closest))
  })
})

// 84c12fd, af520f0: a job's cost was left out of the total, counted twice, or shown as nothing.
test('the cost total is the session plus every priced job, and the models add up to it', () => {
  each(300, g => {
    const session = g.chance(0.8) ? g.integer(0, 5000) / 100 : null
    let total = session
    let missing = 0
    const jobs = Array.from({ length: g.integer(0, 6) }, (_, index) => {
      const kind = g.choice(['billed', 'api_estimate', 'none'] as const)
      const usd = kind === 'none' ? null : g.integer(0, 900) / 100
      if (usd === null) missing++
      else total = (total ?? 0) + usd
      return { ...job, job_id: `job-${index}`, model: g.choice(['gpt-6-sol', 'claude-opus-5-5', null]), cost: g.chance(0.5) || usd !== null ? { usd, kind } : null }
    })
    // Helpers are part of the session's own figure; one can be newer than it.
    const helpers = Array.from({ length: g.integer(0, 2) }, (_, index) => ({
      id: `h${index}`, description: 'help', type: 'general-purpose', status: 'running' as const, kind: 'local_agent' as const,
      taskStatus: 'running' as const, label: '', startTime: 0, cwd: '/p', tokenCount: 0, tokenSamples: [], hasRow: true,
      model: 'claude-haiku-5-5', cost: { usd: g.integer(0, 1500) / 100 },
    }))
    const summary = costSummary(session, 'claude-opus-5-5', helpers as never, jobs)
    const amounts = summary.models.flatMap(model => model.amounts)
    const shown = amounts.reduce((sum, amount) => sum + amount.usd, 0)
    expect(amounts.filter(amount => amount.usd < 0)).toEqual([])
    expect(combinedCost(session, jobs) === null).toBe(total === null)
    expect(cents(summary.total)).toBe(cents(total))
    expect(cents(shown)).toBe(cents(total))
    expect(summary.models.reduce((sum, model) => sum + model.missingJobs, 0)).toBe(missing)
  })
})

test('mixed worker locations never grant remote controls, cross sessions or count stale records as endings', () => {
  each(300, g => {
    const jobs = Array.from({ length: g.integer(1, 16) }, (_, i) => {
      const backend = g.choice(['local', 'bridge', 'ssh', 'codespace', 'cloud'] as const)
      const session_id = g.choice(['here', 'there', null])
      const state = g.choice(['queued', 'running', 'waiting', 'stale', 'done', 'failed', 'cancelled'])
      return {
        ...remoteJob, job_id: `${backend}-${i}`, backend, session_id, state, read_only: g.chance(0.5),
        started_at: now - g.integer(0, 1000),
      }
    })
    const parsed = parseJobs({ jobs })!
    const own = sessionJobs(parsed, 'here', job.cwd)
    const expected = jobs.filter(j => j.session_id === 'here' || (j.session_id === null && j.backend === 'local' && !j.read_only))
    expect(own).toEqual(expected)
    const { running, unknown, finished } = agentRows([], own, now * 1000)
    expect(running.length).toBe(own.filter(activeJob).length)
    expect(unknown.length).toBe(own.filter(j => j.state === 'stale').length)
    expect(finished.length).toBe(own.filter(j => ['failed', 'done', 'cancelled'].includes(j.state)).length)
    expect(endedJobs(own.map(j => ({ ...j, state: 'running' })), own).length).toBe(finished.length)
    for (const j of own) expect(canControl(j)).toBe(j.backend === 'local' && !j.read_only)
  })
})
