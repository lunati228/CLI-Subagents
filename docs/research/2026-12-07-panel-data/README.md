# Status panel data

## Antigravity quota refresh

CSA 0.2.62 set a 2.5-second limit per account. A timeout, nonzero exit, parse failure, or empty response became an empty group map. The refresh then overwrote the last good groups and set `checked_at`, so the next calls served the empty result for 180 seconds.

On Windows 11 build 26300 with Python 3.12.10 and agy 1.5.25 on 2026-12-06, the agy version check returned in 0.142–0.157 seconds. With normal Windows keyring access, 11 parallel pairs of direct quota probes succeeded. They took 1.763–2.362 seconds per account and returned four windows in two groups per account. The same primary account failed in roughly 0.4 seconds in the Codex sandbox with `Failed to load stored token from keyring` and `Access is denied`. The extra file-login account returned both groups there. Sequential and parallel reads reproduced the same difference. The direct host probes do not establish which failure occurred in the desktop mod's original process.

The supplied quota fixture with a 2.8-second response delay reproduces empty rows for **both** accounts under 0.2.62, even though each subprocess would return valid quota JSON. In the branch, each probe gets up to five seconds and good observations survive a failed probe. A request can retry a failed account after 60 seconds. Successful observations still use the 180-second interval.

Sanitized `csa usage --json` excerpts from the delayed fixture, with quotas and timestamps omitted.

Before, cold and warm:

```json
[{"account":"primary","windows":[]},{"account":"extra","windows":[]}]
```

After, cold and warm:

```json
[
  {"account":"primary","windows":[
    {"group":"Gemini Models","name":"week"},{"group":"Gemini Models","name":"5h"},
    {"group":"Claude and GPT models","name":"week"},{"group":"Claude and GPT models","name":"5h"}
  ]},
  {"account":"extra","windows":[
    {"group":"Gemini Models","name":"week"},{"group":"Gemini Models","name":"5h"},
    {"group":"Claude and GPT models","name":"week"},{"group":"Claude and GPT models","name":"5h"}
  ]}
]
```

The real feed returned all four windows for both accounts before and after the change when the process had normal keyring access. Cold runs from the restricted sandbox still returned zero for the primary and four for the extra account.

## Prior art and job accounting

- ccusage uses recorded Claude USD totals when available and prices Codex tokens with an embedded model table. The MIT-licensed cc-usage parsers handle Claude cache reads and writes separately and compute Codex increments from cumulative records. This feed applies the same accounting to CSA's smaller per-job event stream, with a standard-library price table. [ccusage cost modes](https://github.com/ccusage/ccusage/blob/main/docs/guide/cost-modes.md) · [ccusage source](https://github.com/ccusage/ccusage/blob/main/rust/crates/ccusage/src/main.rs) · [ccusage license](https://github.com/ccusage/ccusage/blob/main/LICENSE) · [cc-usage Claude parser](https://github.com/playmaker/cc-usage/blob/main/src/sync_claude.rs) · [cc-usage Codex parser](https://github.com/playmaker/cc-usage/blob/main/src/sync_codex.rs) · [cc-usage license](https://github.com/playmaker/cc-usage/blob/main/LICENSE)
- Claude Code emits per-launch `result.usage`, `modelUsage`, and `total_cost_usd`. Claude subscription costs use the recorded total for known Claude models when available. `api-key` uses that total as billed usage. DeepSeek on OpenRouter uses token counts and the published model rate for the configured first-choice route, DeepInfra. The existing `openrouter.py` figures cover the entire key's UTC week. DeepSeek records showed an unknown cost basis in Claude Code, so the feed derives its billable dollars from tokens.
- Codex `turn.completed` reports cumulative totals for the current exec process. The feed retains the final total per launch and prices regular input, cache reads and cache writes separately. `output_tokens` already includes reasoning. Rate-limit records are used for account windows and plan, separate from job cost. [Codex JSONL processor](https://github.com/openai/codex/blob/main/codex-rs/exec/src/event_processor_with_jsonl_output.rs) · [Codex event schema](https://github.com/openai/codex/blob/main/sdk/typescript/src/events.ts)
- Antigravity result usage may be missing. It is cumulative across resumes when present. Existing records for one conversation had 268,064, 1,075,879 and 1,307,142 input tokens after three separate CSA jobs. The feed uses the increase for each continuation. Antigravity's output already includes thinking, and the reported input excludes cache reads. [Untether token ledger](https://littlebearapps.com/help/untether/antigravity-untether-events/) · [Antigravity CLI token telemetry issue](https://github.com/google-antigravity/antigravity-cli/issues/366)
- OpenCode reports tokens on each `step_finish` event. The free account exposes those counts with `kind: "none"`.

The [price table](../../../src/cli_subagents/job_cost.py) records USD per million tokens, checked 2026-12-06. It uses standard text rates and the shorter context tier for vendors that price per prompt length. Cached writes use the vendor's standard short retention tier where listed. [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing) · [OpenAI pricing](https://developers.openai.com/api/docs/pricing) · [GPT-5.3-Codex rates](https://developers.openai.com/api/docs/models/gpt-5.3-codex) · [Google Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing) · [OpenRouter DeepSeek rates](https://openrouter.ai/deepseek/deepseek-v4.1-flash-1017)

## Session-filtered jobs

`csa jobs --json --all --session panel-session` from the generated fixture, with timestamps and secondary fields omitted.

```json
{
  "jobs": [
    {
      "job_id": "demo-119",
      "session_id": "panel-session",
      "title": "Inspect the panel",
      "state": "running",
      "heartbeat": "Codex: running git status",
      "outcome": null,
      "cost": {"usd": null, "kind": "none", "tokens": {
        "input": null, "output": null, "cache_read": null, "cache_write": null
      }}
    },
    {
      "job_id": "demo-118",
      "parent_job": "demo-119",
      "session_id": null,
      "state": "done",
      "heartbeat": null,
      "outcome": "success",
      "duration_seconds": 10.0,
      "cost": {"usd": 0.00191, "kind": "api_estimate", "tokens": {
        "input": 300, "output": 100, "cache_read": 600, "cache_write": 100
      }}
    }
  ]
}
```

## Measurements

Run from the repository root on Windows. The [probe](probe.py) uses a temporary CSA home. `--live` also runs read-only quota probes with the local Antigravity configuration and a separate temporary cache. The delayed quota fixture's SHA-256 is `25ef7b264bed3256af63f9541e90764d55c9c5399cc9a66d97e926c65e9e12f2`. The script generates 120 job records. Its SHA-256 is `84bdd396b0244b865a4999ab2580707f361c5ba1634f953a4a9824148337296f`. Baseline `0014d128ea41f3be0072d7de97f64044911f694b` supplies the old Python modules from git.

```powershell
$env:PYTHONPATH = 'src'
python docs/research/2026-12-07-panel-data/probe.py --live
```

Times include Python startup and stdout capture. The branch implementation is `7787705`. The live rows below were measured with normal Windows keyring access. The old jobs feed returned 20 recent jobs. The new session query returned the matching job and its helper.

| Command | Baseline | Branch |
|---|---:|---:|
| `usage --json`, cold delayed fixture | 3.109 s | 3.246 s |
| `usage --json`, warm delayed fixture | 0.286 s | 0.238 s |
| `usage --json`, cold live | 2.670 s | 2.560 s |
| `usage --json`, warm live | 0.279 s | 0.271 s |
| `usage --json --cached`, three warm runs | unavailable | 0.230, 0.226, 0.214 s |
| `jobs --json --all`, plus `--session panel-session` on the branch | 0.327, 0.266, 0.297 s | 0.310, 0.230, 0.235 s |

`--cached` reads `state/usage-snapshot.json` with its original `generated_at`. Each plain JSON report atomically replaces the shared file. A missing or unreadable cache triggers a refresh.

## Targeted tests

Ran the fake-CLI tests with Windows junction support. The sandboxed attempt failed while creating junctions and launching test fixtures. The rerun in a regular Windows process passed.

```powershell
$env:PYTHONPATH = 'src;tests'
python -m unittest test_json_feeds test_antigravity_usage test_codex_usage test_limits test_quota_pools test_openrouter_cap test_watch_peek test_damaged_records test_antigravity test_antigravity_transfer test_override
```

```text
Ran 215 tests in 154.671s

OK
```

## Decisions to confirm

- A desktop process denied access to the primary Windows keyring can show a previously saved snapshot. A cold refresh for that account needs a process with normal keyring access. The live checks ran from the host shell. The desktop launch path still needs its own check.
- `--session` keeps the existing active-only default. Pass `--all` for finished jobs and optionally `--limit` to change the history size.
- DeepSeek's `billed` amount is the published route price times observed tokens. Provider fallback and historical prices can change the invoice amount.
