// The jobs from the owner's 0.2.66 screenshots (11.png, 12.png, 10.png), in the csa feed's shape:
// four running (three Sol 6.2 on Codex, Opus 5.5 on Antigravity's gemini-2) and five finished,
// one of them a continued job that the feed lists twice.
export const NOW = Date.parse('2026-12-08T15:40:00Z')
const s = NOW / 1000
const min = 60

export const SESSION_ID = 'desktop-session'
export const CWD = 'C:\\GitHub\\CLI-Subagents'

const job = (id, fields) => ({
  job_id: id, cwd: CWD, session_id: SESSION_ID, parent_job: null, effort: 'high', account: 'primary', access: 'edit',
  outcome: null, duration_seconds: null, cost: { usd: null, kind: 'none', tokens: null }, heartbeat: null,
  runtime: 'codex', model: 'gpt-6.2-sol', updated_at: s, heartbeat_at: null, ...fields,
})

export const OPUS_JOB = '20261208-153135-opus01'

export const jobs = [
  job('20261208-153900-sol001', { effort: 'medium', state: 'running', started_at: s - 70,
    title: "Workers see only their own helpers in csa's job tools", heartbeat: 'Codex: running a PowerShell command' }),
  job('20261208-153905-sol002', { state: 'running', started_at: s - 75,
    title: "Fix csa's flaky tests at the root", heartbeat: 'Codex: running a PowerShell command' }),
  job('20261208-153910-sol003', { state: 'running', started_at: s - 80,
    title: 'Two csa install/setup bugs', heartbeat: 'Codex: searching the web' }),
  job(OPUS_JOB, { runtime: 'antigravity', account: 'gemini-2', model: 'claude-opus-5-5-medium', effort: null, state: 'running',
    started_at: s - 9 * min, title: 'Final visual pass on the csa status band (spacing, scale, alignment only)',
    heartbeat: 'Opus: running a shell command' }),
  job('20261208-151500-sol010', { state: 'done', outcome: 'success', started_at: s - 40 * min, duration_seconds: 12 * min,
    title: 'Make the csa status band use the full width, and move the cost breakdown into a side pane' }),
  job('20261208-145000-sol011', { state: 'done', outcome: 'success', started_at: s - 52 * min, duration_seconds: 19 * min,
    title: 'Usage pane: fresh CLI-seat figures, a monthly DeepSeek key line, and accounts ordered by importance' }),
  job('20261208-143000-sol012', { state: 'done', outcome: 'success', started_at: s - 70 * min, duration_seconds: 21 * min,
    title: 'Make the csa status band use the full width, and move the cost breakdown into a side pane' }),
  job('20261208-140000-agy013', { runtime: 'antigravity', account: 'primary', model: 'claude-opus-5-5-medium', effort: null,
    state: 'failed', outcome: 'usage_limit', started_at: s - 100 * min, duration_seconds: 6 * min,
    title: 'Redesign the Agents pane of the csa status mod' }),
  job('20261208-133000-sol014', { state: 'failed', outcome: 'failed', started_at: s - 130 * min, duration_seconds: 4 * min,
    title: 'Research how often a small developer account can post' }),
]

export const otherJobs = [
  job('20261208-120000-oth001', { session_id: 'other', state: 'done', outcome: 'success', started_at: s - 4 * 3600, duration_seconds: 33 * min,
    title: 'Demo app: tune the round timer', runtime: 'claude', model: 'claude-opus-5-5', effort: 'high' }),
]

// The detail of the Opus job, as 10.png shows it.
export const peek = {
  job_id: OPUS_JOB,
  state: 'running',
  model: 'claude-opus-5-5-medium',
  worker_model: 'claude-opus-5-5',
  now: "Opus: running python -c \"from PIL import Image; im=Image.open('live-0.2.66.png').convert('RGB'); w,h=im.size\"",
  tool_calls: [
    { tool: 'run_command', summary: 'Select-String -Path hooks/csa-status/register.tsx -Pattern "band|bodyColumns|columns" | ForEach-Object { "$($_.LineNumber): $($_.Line)" }' },
    { tool: 'read_file' },
    { tool: 'read_file' },
    { tool: 'run_command', summary: "Select-String -Path 'index.d.ts' -Pattern 'bodyColumns'" },
    { tool: 'run_command', summary: "python -c \"from PIL import Image; im=Image.open('live-0.2.66.png').convert('RGB'); w,h=im.size; print(w,h)\"" },
    { tool: 'run_command', summary: "python -c \"from PIL import Image; im=Image.open('live-0.2.66.png').convert('RGB'); print([ (y,im.getpixel((500,y))) for y in range(6,40)])\"" },
  ],
  last_message: 'Now the code and the live screenshot.',
}
