// Imports resolve relative to this script, four levels up to the repo root —
// never an absolute worktree path.
const root = new URL('../../../../', import.meta.url)
const { agentRows, costSummary, parseJobs, parseUsage, sessionJobs, usageView } =
  await import(new URL('hooks/csa-status/data.ts', root).href)
const { fullUsage, job, now, usage } =
  await import(new URL('tests/csa-panel-fixtures.ts', root).href)

const mkJobs = (n) => Array.from({ length: n }, (_, i) => ({
  ...job, job_id: `job-${String(i).padStart(4, '0')}`,
  state: i === 0 ? 'running' : i % 3 === 0 ? 'done' : i % 3 === 1 ? 'failed' : 'running',
  outcome: i % 3 === 0 ? 'success' : null, session_id: i % 2 ? 'me' : 'other',
  cost: { usd: 0.25, kind: 'billed' },
}))
const jobs30 = mkJobs(30), jobs200 = mkJobs(200)
const limits = [{ kind: 'five_hour', percent: 42, resetsAt: new Date((now + 3600) * 1000).toISOString() },
  { kind: 'seven_day', percent: 67, resetsAt: new Date((now + 300000) * 1000).toISOString() }]
const parsedUsage = parseUsage(fullUsage)

const time = (label, fn) => {
  fn(); // warm
  const ts = []
  for (let i = 0; i < 9; i++) { const t = performance.now(); fn(); ts.push(performance.now() - t) }
  ts.sort((a, b) => a - b)
  console.log(`${label.padEnd(38)} median ${ts[4].toFixed(3)} ms  worst ${ts[8].toFixed(3)} ms  min ${ts[0].toFixed(3)}`)
}
time('parseJobs 1 job (fixture)', () => parseJobs({ jobs: [job] }))
time('parseJobs 200 jobs', () => parseJobs({ jobs: jobs200 }))
time('sessionJobs 200 jobs', () => sessionJobs(jobs200, 'me', 'C:\\GitHub\\demo-app'))
time('agentRows 30 jobs', () => agentRows([], jobs30, now * 1000))
time('agentRows 200 jobs', () => agentRows([], jobs200, now * 1000))
time('parseUsage fullUsage', () => parseUsage(fullUsage))
time('usageView fullUsage', () => usageView(parsedUsage, limits, now * 1000))
time('usageView small usage', () => usageView(parseUsage(usage), limits, now * 1000))
time('costSummary 200 jobs', () => costSummary(1.5, 'claude-opus-5-5', [], jobs200))
