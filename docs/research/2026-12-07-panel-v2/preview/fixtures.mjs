// Real-looking data for the preview: a typical multi-account layout, five running jobs (DeepSeek and
// Neon among them) and six finished ones, in the shapes of the csa feeds the panel reads.
export const NOW = Date.parse('2026-12-07T15:00:00Z')
const s = NOW / 1000
const min = 60
const hour = 3600
const day = 86400

export const SESSION_ID = 'desktop-session-1'
export const CWD = 'C:\\src\\cli-subagents'

const win = (name, left, resetIn, group = null, extra = {}) =>
  ({ name, group, left_percent: left, resets_at: resetIn === null ? null : s + resetIn, ...extra })

export const usage = {
  generated_at: s - 3 * min,
  accounts: [
    { runtime: 'claude', provider: 'claude', account: 'primary', label: 'CLI seat', plan: 'max', state: 'ok',
      cooldown_until: null, running_jobs: 0, max_jobs: 4, source: 'claude rate-limit event', updated_at: s - 3 * hour,
      windows: [win('5h', null, null, null, { reset_passed: true }), win('week', 10, 3 * day + 14 * hour)] },
    { runtime: 'claude', provider: 'claude', account: 'api-key', label: 'api-key', plan: null, state: 'ok',
      cooldown_until: null, running_jobs: 0, max_jobs: 2, source: null, updated_at: null, windows: [] },
    { runtime: 'claude', provider: 'claude', account: 'deepseek', label: 'DeepSeek', plan: null, state: 'ok',
      cooldown_until: null, running_jobs: 1, max_jobs: 4, source: null, updated_at: null, windows: [] },
    { runtime: 'codex', provider: 'codex', account: 'primary', label: 'Main', plan: 'pro', state: 'ok',
      cooldown_until: null, running_jobs: 1, max_jobs: 8, source: 'codex rollout', updated_at: s - 12 * min,
      windows: [win('week', 86, 6 * day + 15 * hour)] },
    { runtime: 'codex', provider: 'codex', account: 'codex-2', label: 'codex-2', plan: 'free', state: 'ok',
      cooldown_until: null, running_jobs: 1, max_jobs: 2, source: 'codex rollout', updated_at: s - 9 * hour,
      windows: [win('5h', 2, 11 * day + 3 * hour)] },
    { runtime: 'antigravity', provider: 'antigravity', account: 'primary', label: 'Google main', plan: 'pro', state: 'ok',
      cooldown_until: null, running_jobs: 0, max_jobs: 3, source: 'agy usage', updated_at: s - 2 * min,
      windows: [
        win('5h', 100, null, 'Gemini Models'), win('week', 62, 4 * day + 2 * hour, 'Gemini Models'),
        win('5h', 80, 2 * hour + 10 * min, 'Claude and GPT models'), win('week', 18, 2 * day, 'Claude and GPT models'),
      ] },
    { runtime: 'antigravity', provider: 'antigravity', account: 'gemini-2', label: 'gemini-2', plan: 'pro', state: 'ok',
      cooldown_until: null, running_jobs: 1, max_jobs: 3, source: 'agy usage', updated_at: s - 2 * min,
      windows: [
        win('5h', 35, 3 * hour + 10 * min, 'Gemini Models'), win('week', 54, 5 * day, 'Gemini Models'),
        win('5h', 100, null, 'Claude and GPT models'), win('week', 0, 6 * day + 4 * hour, 'Claude and GPT models'),
      ] },
    { runtime: 'opencode', provider: 'opencode', account: 'primary', label: 'OpenCode', plan: 'free', state: 'ok',
      cooldown_until: null, running_jobs: 1, max_jobs: 2, source: null, updated_at: null, windows: [] },
  ],
  spend: [
    { account: 'deepseek', period: 'week', label: 'DeepSeek · this week', used_usd: 24.5, cap_usd: 20, over_cap: true },
    { account: 'api-key', period: '7d', label: 'api-key · 7 days', used_usd: 0, cap_usd: 30, over_cap: false },
    { account: 'api-key', period: '36500d', label: 'api-key · all time', used_usd: 12, cap_usd: 100, over_cap: false },
  ],
}

const tokens = (input, output, cacheRead) => ({ input, output, cache_read: cacheRead, cache_write: 0 })
const job = (id, fields) => ({
  job_id: id, cwd: CWD, session_id: SESSION_ID, parent_job: null, effort: null, account: 'primary',
  outcome: null, duration_seconds: null, cost: { usd: null, kind: 'none', tokens: null }, heartbeat: null, ...fields,
})

export const RELAYED_JOB = '20261207-143210-sol001'

export const jobs = [
  // Running.
  job(RELAYED_JOB, { runtime: 'codex', model: 'gpt-6.2-sol', effort: 'high', state: 'running',
    title: 'Fill Antigravity quota windows and add jobs --session', started_at: s - 28 * min,
    heartbeat: 'Sol 6.2: running the usage_view tests' }),
  job('20261207-144501-ds0001', { runtime: 'claude', account: 'deepseek', model: 'deepseek/deepseek-v4.1-flash-1017', state: 'running',
    title: 'Write the usage feeds section of the README', started_at: s - 15 * min,
    heartbeat: 'DeepSeek V4.1 Flash is editing docs/usage.md' }),
  job('20261207-144833-neon01', { runtime: 'antigravity', account: 'gemini-2', model: 'gemini-4-neon-medium', effort: 'medium', state: 'running',
    title: 'Review the sandbox policy for path escapes', started_at: s - 12 * min,
    heartbeat: 'Neon: reading src/cli_subagents/sandbox/policy.py' }),
  job('20261207-145120-luna01', { runtime: 'codex', account: 'codex-2', model: 'gpt-6-luna', effort: 'medium', state: 'running',
    title: '[depth 2 of 2: do not start subagents] Find prior art for quota menus', started_at: s - 9 * min,
    heartbeat: 'Codex: running "C:\\\\WINDOWS\\\\System32\\\\WindowsPowerShell\\\\v1.0\\\\powershell.exe" -Command \'gh search repos quota\'' }),
  job('20261207-145530-oc0001', { runtime: 'opencode', model: 'opencode/deepseek-v4.1-flash-free', state: 'waiting',
    title: 'Fix the date parser in reset_text', started_at: s - 5 * min,
    heartbeat: 'DeepSeek V4.1 Flash asked: keep the local time zone?' }),
  // Finished.
  job('20261207-120102-opus01', { runtime: 'claude', model: 'claude-opus-5-5', effort: 'high', state: 'done', outcome: 'success',
    title: 'Draft the panel data contract', started_at: s - 3 * hour, duration_seconds: 41 * min,
    cost: { usd: 4.35, kind: 'api_estimate', tokens: tokens(80, 62562, 6218789) } }),
  job('20261207-123015-ds0000', { runtime: 'claude', account: 'deepseek', model: 'deepseek/deepseek-v4.1-flash-1017', state: 'done', outcome: 'success',
    title: 'Port the cost table to JSON', started_at: s - 2.5 * hour, duration_seconds: 18 * min,
    cost: { usd: 1.12, kind: 'billed', tokens: tokens(190687, 123641, 5077120) } }),
  job('20261207-125544-sol000', { runtime: 'codex', model: 'gpt-6.2-sol', effort: 'high', state: 'failed', outcome: 'failed',
    title: 'Measure agy usage timings under load', started_at: s - 2 * hour, duration_seconds: 52 * min,
    cost: { usd: 6.2, kind: 'api_estimate', tokens: tokens(12428200, 60016, 12197504) } }),
  job('20261207-131010-neon00', { runtime: 'antigravity', model: 'gemini-4-neon-high', effort: 'high', state: 'done', outcome: 'success',
    title: 'Security review of relay matching', started_at: s - 100 * min, duration_seconds: 22 * min,
    cost: { usd: null, kind: 'none', tokens: null } }),
  job('20261207-133301-haiku0', { runtime: 'claude', account: 'api-key', model: 'claude-haiku-5-5', state: 'cancelled', outcome: 'cancelled',
    title: 'List the band items upstream had', started_at: s - 80 * min, duration_seconds: 3 * min,
    cost: { usd: 0.41, kind: 'billed', tokens: tokens(41022, 3120, 0) } }),
  job('20261207-134500-luna00', { runtime: 'codex', account: 'codex-2', model: 'gpt-6-luna', state: 'failed', outcome: 'usage_limit',
    title: 'Quick lookup: CodexBar menu layout', started_at: s - 70 * min, duration_seconds: 4 * min,
    cost: { usd: 0.38, kind: 'api_estimate', tokens: tokens(520000, 4100, 480000) } }),
]

export const otherJobs = [
  job('20261206-230514-449f03', { runtime: 'claude', model: 'claude-opus-5-5', state: 'done', outcome: 'success', session_id: 'other',
    title: 'Record the trailer capture', started_at: s - 16 * hour, duration_seconds: 74 * min,
    cost: { usd: 4.35, kind: 'api_estimate', tokens: null } }),
  job('20261206-152447-5bf709', { runtime: 'codex', model: 'gpt-6.2-sol', state: 'running', session_id: 'other',
    title: 'Upgrade the sandbox launcher', started_at: s - 40 * min, heartbeat: 'Sol 6.2: editing launcher.py' }),
]

const agent = (id, fields) => ({
  id, kind: 'local_agent', status: 'running', taskStatus: 'running', startTime: NOW - 10 * 60_000, cwd: CWD,
  tokenCount: 0, tokenSamples: [], hasRow: true, type: 'general-purpose', label: '', ...fields,
})

export const RELAY_ID = 'a-relay-sol'
export const native = [
  agent('a-opus-panel', { description: 'Opus high · edit · redesign csa panel', model: 'claude-opus-5-5', startTime: NOW - 47 * 60_000,
    label: 'Rendering the Usage pane at 480 px', cost: { usd: 22.4 } }),
  agent(RELAY_ID, { description: 'Sol 6.2 high · edit · csa panel data logic', model: 'claude-haiku-5-5', type: 'cli-subagents:cli-subagents-codex',
    startTime: NOW - 27 * 60_000, label: 'Sol 6.2: running the usage_view tests', cost: { usd: 0.31 } }),
  agent('a-explore', { description: 'Find every band test', model: 'claude-haiku-5-5', type: 'Explore', status: 'completed',
    taskStatus: 'completed', startTime: NOW - 90 * 60_000, cost: { usd: 0.12 } }),
]

export const appLimits = [
  { kind: 'five_hour', percentUsed: 6, resetsAt: new Date(NOW + (4 * 60 + 50) * 60_000).toISOString() },
  { kind: 'seven_day', percentUsed: 23, resetsAt: new Date(NOW + (4 * 1440 + 15 * 60) * 60_000).toISOString() },
]

export const peek = {
  job_id: '20261207-144501-ds0001',
  state: 'running',
  model: 'deepseek/deepseek-v4.1-flash-1017',
  worker_model: 'deepseek/deepseek-v4.1-flash-1017',
  now: 'Editing docs/usage.md',
  tool_calls: [
    { tool: 'Read', summary: 'src/cli_subagents/usage_view.py', status: 'done' },
    { tool: 'Edit', summary: 'docs/usage.md', status: 'done', result: 'added the usage feeds section' },
    { tool: 'Bash', summary: '"C:\\\\WINDOWS\\\\System32\\\\WindowsPowerShell\\\\v1.0\\\\powershell.exe" -Command \'git diff --stat\'', status: 'running' },
  ],
  last_note: 'The section covers csa usage --json and the spend caps.',
  last_message: 'Drafted the usage feeds section.\nNext: link it from the README.',
}
