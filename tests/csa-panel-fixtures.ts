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
  cwd: 'C:\\GitHub\\demo-app',
  parent_job: null,
  session_id: null,
  started_at: 1764999000,
  updated_at: 1764999900,
  heartbeat: 'DeepSeek V4.1 Flash is running the unit tests',
  heartbeat_at: 1764999890,
}

export const remoteJob = {
  ...job, job_id: `bridge-${job.job_id}`, backend: 'bridge' as const, read_only: true, session_id: 'desktop-session',
  runtime: 'codex', model: 'gpt-6.3-astra', effort: 'high', account: 'primary', account_plan: null,
  title: 'Review the parser', heartbeat: 'Worker running',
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
  spend: [{ account: 'deepseek', period: 'week', used_usd: 3.2, cap_usd: 20, source: 'openrouter', section: 'DeepSeek (OpenRouter)' }],
}

export const fullUsage = {
  ...usage,
  accounts: [
    { ...usage.accounts[0]!, runtime: 'claude', account: 'primary', plan: 'max', updated_at: now, checked_at: now,
      windows: [{ name: 'week', group: null, left_percent: 36, resets_at: now + 300000 },
        { name: 'week', group: 'Fable', left_percent: 66, resets_at: now + 300000 }] },
    usage.accounts[0]!,
    ...['secondary', 'agy-2'].map(account => ({
      ...usage.accounts[1]!, account, windows: [...usage.accounts[1]!.windows,
        { name: 'week', group: 'Claude and GPT models', left_percent: 0, resets_at: now + 1000 }],
    })),
    { ...usage.accounts[0]!, account: 'spare', label: 'spare · Luna', plan: 'free', windows: [
      { name: 'week', group: null, left_percent: 0, resets_at: now + 300000 },
    ] },
  ],
  spend: [
    ...usage.spend,
    { account: 'deepseek', period: 'month', used_usd: 12, cap_usd: 100, source: 'openrouter', section: 'DeepSeek (OpenRouter)' },
    { account: 'api-key', period: '7d', used_usd: 2, cap_usd: 25 },
    { account: 'api-key', period: '36500d', used_usd: 72, cap_usd: 300 },
  ],
}

export const peek = {
  job_id: job.job_id,
  state: 'running',
  model: job.model,
  worker_model: 'DeepSeek V4.1 Flash',
  now: 'Running the checks',
  tool_calls: [{ tool: 'Bash', summary: 'Run the unit tests', status: 'done', result: '4 tests passed' }],
  last_note: 'The date parser is ready for review.',
  last_message: 'All checks passed.\nNo further edits needed.',
}
