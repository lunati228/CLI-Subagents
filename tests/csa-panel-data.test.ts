import { expect, test } from 'claude-code/testing'

import { activeJob, appQuotaWindows, jobRow, parseJobs, parsePeek, parseUsage, quotaRows, sessionJobs } from '../hooks/csa-status/data'
import { job, now, peek, usage } from './csa-panel-fixtures'

test('job scoping checks the session first and normalizes Windows cwd only for missing IDs', () => {
  const local = { ...job, job_id: 'local', session_id: 'me', cwd: '/elsewhere' }
  const foreign = { ...job, job_id: 'foreign', session_id: 'other' }
  const finished = { ...job, job_id: 'finished', state: 'done' }
  const matched = sessionJobs([job, local, foreign, finished], 'me', 'c:/GitHub/demo-app/')
  expect(matched.filter(activeJob).map(row => row.job_id)).toEqual([job.job_id, 'local'])
  expect(sessionJobs([{ ...job, cwd: '/Repo' }], 'me', '/repo')).toEqual([])
})

test('job rows use epoch seconds and keep the latest heartbeat on one line', () => {
  expect(jobRow({ ...job, heartbeat: 'Running\r\n the tests' }, now * 1000)).toEqual({
    name: job.title,
    detail: `${job.model} · running · 16m`,
    heartbeat: 'Running the tests',
  })
  expect(jobRow({ ...job, started_at: null }, now * 1000).detail).toContain('age unavailable')
})

test('quota rows keep unknown figures, mark expired figures and format the reset countdown', () => {
  const rows = quotaRows(usage, now * 1000)
  expect(rows.accounts[0]?.detail).toBe('pro · ok · stale')
  expect(rows.accounts[0]?.windows[0]?.detail).toBe('10% left · resets in 3d 11h')
  expect(rows.accounts[1]?.windows[0]?.detail).toBe('quota unknown · reset time unknown')
  expect(quotaRows(usage, (now + 300001) * 1000).accounts[0]?.windows[0]?.detail).toBe('10% left · reset passed · stale')
  expect(rows.spend).toEqual(['deepseek · week · $3.20 / $20.00'])
})

test('data readers reject malformed JSON shapes and accept empty CLI lists', () => {
  expect(parseJobs({ generated_at: now, jobs: [job] })).toEqual([job])
  expect(parseJobs({ jobs: [{ ...job, started_at: 'yesterday' }] })).toBe(null)
  expect(parseJobs({ jobs: [{ ...job, job_id: '--help' }] })).toBe(null)
  expect(parseJobs({ jobs: [] })).toEqual([])
  expect(parseUsage(usage)).toEqual({ accounts: usage.accounts, spend: usage.spend })
  expect(parseUsage({ ...usage, accounts: [{ ...usage.accounts[0], windows: null }] })).toBe(null)
  expect(parseUsage({ accounts: [], spend: [] })).toEqual({ accounts: [], spend: [] })
})

test('app windows convert percent used and ISO resets to the quota display', () => {
  expect(appQuotaWindows([
    { kind: 'five_hour', percent: 40, resetsAt: new Date((now + 7200) * 1000).toISOString() },
    { kind: 'seven_day', percent: 100, resetsAt: null },
  ], now * 1000)).toEqual([
    { name: '5-hour', left: 60, detail: '60% left · resets in 2h 0m' },
    { name: 'Weekly', left: 0, detail: '0% left · reset time unknown' },
  ])
})

test('peek projects the selected job details and rejects unrelated or malformed reports', () => {
  expect(parsePeek(peek, job.job_id)).toEqual({
    state: 'running', model: peek.worker_model, now: peek.now, message: null,
    tools: ['Bash · Run the unit tests · (done) · 4 tests passed'],
    lastNote: peek.last_note, lastMessage: peek.last_message,
  })
  expect(parsePeek(peek, 'wrong-job')).toBe(null)
  expect(parsePeek({ ...peek, tool_calls: null }, job.job_id)).toBe(null)
})
