export const now = 1765000000
export const job = {
  job_id: '20261206-101500-abc123',
  runtime: 'opencode',
  account: 'free',
  model: 'opencode/deepseek-v4.1-flash-free',
  effort: 'max',
  access: 'edit',
  state: 'running',
  title: 'fix the date parser',
  cwd: 'C:\\GitHub\\Demo app',
  parent_job: null,
  session_id: null,
  started_at: 1764999000,
  updated_at: 1764999900,
  heartbeat: 'DeepSeek V4.1 Flash is running the unit tests',
  heartbeat_at: 1764999890,
}

export const usage = {
  generated_at: now,
  accounts: [
    {
      runtime: 'codex', account: 'primary', plan: 'pro', state: 'ok', cooldown_until: null,
      running_jobs: 1, max_jobs: 8, source: 'codex rollout', updated_at: now - 10000,
      windows: [{ name: 'week', group: null, left_percent: 10, resets_at: now + 300000 }],
    },
    {
      runtime: 'antigravity', account: 'secondary', plan: null, state: 'cooldown', cooldown_until: now + 300,
      running_jobs: 0, max_jobs: null, source: null, updated_at: now - 60,
      windows: [{ name: '5h', group: 'Gemini Models', left_percent: null, resets_at: null }],
    },
  ],
  spend: [{ account: 'deepseek', period: 'week', used_usd: 3.2, cap_usd: 20 }],
}
