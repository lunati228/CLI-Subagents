---
name: use-agents
description: Read before starting any subagent, at any depth, and before web research. Which tier a delegated piece gets, which pool (model and account) runs it, the traits of each model, limits, nesting, override rules and web research. Not needed for work you do yourself, except web research.
---

# Use agents

This is an example skill, not a working setup. Copy it and replace the placeholders with your own models, accounts and numbers. Change sections 2, 3 and 5 first: they hold the tier list, which pool runs each tier, and how you start each pool. Then set your depth and job limits in section 7 and your accounts in section 10.

What the user says in chat overrides this skill. A tier, model, account or key the user names ("use worker-high", "the cheap reviewer", "use the shared key for this") is used exactly as named.

**Work** means anything under `<your-work-folder>` or anything else for an employer. Everything else is a personal project. Write your own definition of work here; the rules below use it to decide which accounts may see the code.

Keep Codex workers on the local PC by default. Never fall back to Cloud. Prepare [one batch](../../../docs/codex-cloud.md) of independent tasks with disjoint edits. Get explicit permission for that scope, environment and repository (or none). On the same Codex account use the official `codex exec --cloud` directly, with the same approval and quota limits. Claude or a different verified subscription can use `csa cloud start`. The manager checks the desktop record and returned patch, runs the required local tests and handles integration. Keep unverified work unresolved.

## 1. When to delegate

- Use subagents where they clearly help: parallel independent work, keeping your context small, or a focused investigation. Do small things yourself.
- Pick a subagent's tier for the piece you hand it, not for the whole project. A High feature often has Medium pieces.
- Split big work yourself into several subagents rather than handing one agent a task that would need ten.

## 2. Tiers

The tier says how hard and how important the delegated piece is. The agents are in your agents folder (`~/.claude/agents/` or the host's equivalent); each one sets its effort.

| Tier (agent) | Use for | Effort | Model (example) |
|---|---|---|---|
| `worker-low` | lookups, finding files or symbols, collecting info, mechanical edits, checks | high | the cheapest model, for example Haiku 5.5, as an emergency fallback only (section 3) |
| `worker-medium` | well-specified implementation where the approach is already clear, tests, contained fixes | medium | your default model, for example Sonnet 5.5; Opus 5.5 for normal-size work that needs more judgment |
| `worker-high` | hard debugging, implementation that needs design decisions or spans several parts, code review, ambiguous problems | high | your strongest model, for example Opus 5.5 |
| `worker-xhigh` | exceptionally hard or high-impact work, deep planning, high wasn't enough | xhigh | your strongest model, for example Opus 5.5 |
| max | features, hard or global jobs, only on the user's word (section 13) | high or xhigh on a top model, or max on your strongest | a top model if your plan has one (for example Fable 5.2), else your strongest; ask first |

- Native `worker-*` files set effort but may inherit the caller's model. Pass the tier's model explicitly on the Agent call, including `haiku` for the low emergency fallback.
- No tier is the default. Judge each piece by how hard and how important it is. When it sits between two tiers, take the higher one.
- Subagents started by a subagent use `worker-low` to `worker-xhigh`.
- A mid model at high effort can cost about as much per task as the strong model, so use the strong one there. Write down any model you restrict this way.

## 3. Which pool runs it

Each tier can run on several pools. Take the first one in the order below that suits the task (section 4) and has room (section 7). How to start each pool is in section 5.

The table is an example. Order the pools so your paid quota goes last on work, and change it to match the accounts you actually have.

| Tier | Work | Personal projects |
|---|---|---|
| low | the cheap builder or a small model on `<your-second-codex-account>`; a fast search model after asking (section 9) | quick lookups and checks: the fast search model (for example Gemini 4 Hydrogen medium), then a small model on `<your-second-codex-account>`; code edits: a free cheap builder, then the small model |
| medium | the cheap builder loop (section 6), then a strong model from another vendor (for example Astra 6.3 medium), then the main vendor | the same as on work |
| high | a feature to build: the cheap builder loop with a strong orchestrator (section 6). Everything else: your strongest model at high (for example Opus 5.5), or the other vendor's at high if it is as strong (for example Astra 6.3) | the same as on work; the cheap builder loop only when the user asks for it |
| xhigh | your strongest model at xhigh (for example Opus 5.5), or the other vendor's at xhigh if it is as strong (for example Astra 6.3 high, which is about Opus 5.5 xhigh) | the same as on work |
| max | your top model, after asking (section 13) | your top model, after asking (section 13) |

- On work, the cheap builder pool comes before the main vendor at medium and high so your main accounts keep their quota. Drop this rule if you have no cheap pool.
- **The main vendor** at medium means its default model (for example Sonnet 5.5), or its strong model where the work needs more judgment. The other vendor's strong model at high covers the harder end of medium.
- **The weakest model** is only an emergency fallback when nothing else has room, apart from loop-building's ship gate if you use it there.
- UI work and an explicit request for speed go to the main vendor whatever the table says (section 4).

## 4. Traits

- **UI and visual work:** your strongest model, and the one with the best visual judgment. Never a cheap builder or a second vendor.
- **Security work** (hardening, finding and closing vulnerabilities): your strongest everyday model; for a very hard and important case, a read-only pass by your top model first (section 13).
- **Animation:** 2D pixel-art sprites and sprite animation for games, and coded animation (CSS, JavaScript, three.js): your top model if it's stronger there (for example Fable 5.2), section 13.
- **Web research, Reddit, forums:** a CLI whose search reaches those sites, for example Codex or Antigravity, never the main vendor's own search (section 8).
- **The user asked for speed:** the main vendor. Record the other vendor's speed here, for example: Codex measured at about 4x slower. A cheap builder loop also takes longer than one strong worker.
- **Two strong models of about equal strength** (for example Opus 5.5 xhigh and Astra 6.3 high): take whichever has more room, unless you prefer one for UI and for code review outside the loop. Write that preference here, as an example setting: "prefer Opus 5.5 for UI and for code review outside the loop".
- **A frontier model from a third vendor** (for example Gemini 4 Neon on Google AI Pro): about as strong as your strongest model at the same effort, and a good first pick for code review, debugging and security reviews. A different model catches bugs yours missed, and its guardrails may refuse fewer security jobs. It has its own quota: cap it, for example at 2 jobs at once.
- **Your main vendor's model through another CLI** (for example Opus 5.5 through Antigravity on Google AI Pro) runs on that plan's own, smaller quota. Use it as a plain worker for narrow, short pieces: no manager or orchestrator jobs, no helpers of its own, and not at its top effort.
- **Context size:** free models in an OpenCode or Antigravity pool may have 200K, so give them short jobs. A paid model with 1M gets long build sessions, repo-wide read-only sweeps, big diffs and log analysis.
- **Fast small models** differ a lot in how often they hallucinate. Some guess and make up sites; Gemini 4 Hydrogen mostly says when it doesn't know. Check the sources of any fact or link from one before relying on it.
- **Small quotas:** on a plan whose quota refreshes only weekly (for example Google AI Plus), give that model quick jobs only: a quick check on GitHub, a quick web lookup, a quick lookup in code, or one small fix the brief spells out. No big documents or investigations.
- **Reports are claims.** Before relying on a subagent's result, check the key facts it rests on yourself. That's reading, not another agent.

## 5. Pools and how to start them

In Claude Code, the main session starts every CLI Subagents job itself, in the background, with `csa run --watch ... --prompt-file <file>` as a `run_in_background` Bash call, as the `cli-subagents` skill describes; it checks on a job with `csa peek` and talks to it with `csa message ... --watch`. Start no viewer agent: the user watches every job, its thinking included, in the Agents pane. A Codex worker starts helpers with `subagent_start` and collects them with `subagent_wait` and `subagent_result` (section 11). So does a cheap model running inside Claude Code, whose `csa run` would run on that cheap model, a Claude subagent orchestrating workers, whose Agent calls block until each worker finishes, and a child session running a loop (section 12), whose steps track workers by job id. These are the exceptions to the `csa run` rule.

Give each job a description of the form `<model> · <access> · <task in a few words>`, e.g. `DeepSeek V4.1 Flash max · edit · fix the date parser`. Use `access=read` for reviews and research that only read, `edit` for changes, `full` only when the user asks.

A review or investigation that needs to run tests or try things out shouldn't be stuck with `access=read`, which restricts the commands it can run. Give it a scratch copy instead: `git worktree add --detach <scratch folder> HEAD`, copy the current changes into it, start the worker there with `access=edit`, and remove the worktree afterwards (`git worktree remove --force <scratch folder>`). Tell it to keep all edits in the scratch copy; a worktree shares Git metadata and does not prevent access to the real checkout.

| Pool | Start with | Notes |
|---|---|---|
| Main vendor, primary account | native `worker-*` agents | Reset weekly on `<your reset day and time>` |
| Main vendor, second account | `csa run --watch` with `--runtime claude`, `--account <your-second-account>`, `--model <the tier's model>`, `--effort <the tier's effort>`, `--access ...` | A separate 5-hour and weekly limit. No desktop-app tools (browser pane, terminal panel) |
| Cheap reviewer, API account | `csa run --watch` with `--runtime claude`, `--account <your-api-account>`, `--model haiku` | Billed per token to your own key. Set your own caps, and read section 10 first |
| Second vendor, strong model | `csa run --watch` with `--runtime codex`, `--model gpt-6.3-astra`, `--effort medium` or `high` | `<your second vendor's account>`; for example Astra 6.3 |
| Second vendor, small model on a second account | `csa run --watch` with `--runtime codex`, `--account <your-second-codex-account>`, `--model gpt-6-luna` | A second, free account of the same vendor, offering only the small model. A GPT model, so its search reaches Reddit and forums like the strong one's |
| Fast search model | `csa run --watch` with `--runtime antigravity`, `--model gemini-4-hydrogen-medium` | See section 4; for example Gemini 4 Hydrogen. Mind the plan's quota |
| Third-vendor frontier model | `csa run --watch` with `--runtime antigravity`, `--model gemini-4-neon-medium` (`-high`, `-xhigh`) | On a plan that includes it (for example Google AI Pro). Its own quota; cap it |
| Main model through another CLI | `csa run --watch` with `--runtime antigravity`, `--model claude-opus-5-5-medium` (`-high`) | Its own, smaller quota. Plain worker only (section 4) |
| Cheap builder, free | `csa run --watch` with `--runtime opencode`, `--model opencode/deepseek-v4.1-flash-free`, `--effort max` | 200K context. A small daily limit per IP address, shared by parallel jobs, reset at UTC midnight. Use only this free model. CLI Subagents' docs call free models personal-only: check the terms before using one for work |
| Cheap builder, a pool you pay for | examples: an OpenCode plan (`csa run --watch` with `--runtime opencode`, `--model <your-plan-model>`); a second account of a CLI you pay for; or a pay-per-token key run inside Claude Code (`csa run --watch` with `--runtime claude`, `--account <your-cheap-model-account>`, `--model <provider/model>`, `--effort max`), for example through OpenRouter | Context and limits are the plan's or the model's. With a key inside Claude Code, always name the model, never `opus`: without the account line the job then fails instead of running real Opus |

- The cheap model always runs at `effort=max`. Workers in `loop-building` get timeouts and two check-ins.
- **Free or paid cheap model:** the same model at the same tier. Use free first. Use a pool you pay for when the free limit is used up or the job needs more context than the free tier gives, and only where that pool is allowed (section 10).
- OpenCode jobs' shell commands pass CLI Subagents' review gate, which may ask a cheap main-vendor model and then a fast search model whether to allow a command. That's the tool's own check, not a job you start.

**Models in one line each (example notes, replace with yours):**
- **Fable 5.2:** stronger than Opus and better at security work; used only on request (section 13).
- **Opus 5.5** (1M context): the strongest model used without asking. Preferred for hard design, UI and code-review tasks.
- **GPT-6.3 Astra** (`gpt-6.3-astra`, 1M): about one effort step stronger than Opus 5.5 (Astra high is about Opus xhigh on Artificial Analysis, 61 vs 58). Its xhigh adds nothing on coding benchmarks over high, so it runs at medium or high.
- **GPT-6 Luna** (`gpt-6-luna`): a small, fast GPT model with the same Reddit and forum reach as Astra. Quick lookups and low work.
- **Sonnet 5.5:** near-Opus results on well-scoped work at a lower cost per task, at medium only.
- **Haiku 5.5:** cheap and fast, the weakest model of the main vendor.
- **DeepSeek V4.1 Flash:** working alone, about Sonnet's level on routine coding, above Haiku. Nearly free.
- **Gemini 4 Hydrogen** (`gemini-4-hydrogen-medium`, `-high`): Google's fast model, replacing Gemini 3.8 Flash. Low hallucination rate, not a frontier model.
- **Gemini 4 Neon** (`gemini-4-neon-medium`, `-high`, `-xhigh`, 512K): Google's frontier model, on Google AI Pro and above. In csa, `primary_models` and an account's `models` list keep each model on the account that should run it.

## 6. A cheap model building code

When a cheap model builds or changes code, the work runs as described in the `loop-building` skill. Read that skill if, and only if, you will start and manage the loop's workers yourself.

- The main session is the manager: it hands out features and doesn't run loops itself; its orchestrators do, and a child session can be one (section 12). A depth-2 agent can't orchestrate.
- **High feature:** the orchestrator is a `worker-high` on your strongest model, or a strong model from another vendor at `high` (for example Astra 6.3) to keep your own quota free.
- **Medium feature:** the orchestrator is a cheap model in a runtime that can start helpers: Claude Code with a pay-per-token key (`csa run --watch` with `--runtime claude`, `--account <your-cheap-model-account>`, `--model <provider/model>`, `--effort max`, `--access edit`), or a second account of that vendor. An OpenCode worker can't start helpers. Without such a pool, the manager starts the Builder and then the Reviewer itself, as `loop-building` describes. Don't make the main vendor's models a medium orchestrator just because they have room; only when the cheap pool and the second vendor have none.
- Give one orchestrator one to three features: one if it is design-heavy or touches many parts of the app; two if they are related and don't edit the same files; three only if they are small and closely related. Related features share what the orchestrator learns about the code; unrelated ones only fill its context.
- Start the orchestrator with the depth line `[depth 1 of 2: ...]` (section 11) and tell it to use `loop-building`. Tell the orchestrator to start its workers with `subagent_start`, not the Agent tool: inside a subagent an Agent call blocks until the worker reports.
- If the task includes a PR, say in the brief whether the orchestrator may merge, and ask it to report each PR as soon as it's ready or merged. `loop-building` ("Shipping") covers waiting for CI.
- Loop work clears loop-building's ship gate before its PR: check its verdicts in the report and don't add a strong-model review on top, unless a concrete risk is still open or the user asks.

## 7. Room, refusals and limits

- CLI Subagents decides whether there's room: it checks usage, caps parallel jobs per pool (`max_jobs`) and refuses a start when there's no room. Don't check usage yourself beyond two things: the account check (section 10), and one look at the numbers CLI Subagents already has when proposing pools (section 9). Treat missing or stale numbers as unknown and let CLI Subagents decide.
- If a start is refused, its last `[csa]` line says FAILED, or there's no result, take the next pool in the tier's order. With no pool left, use the main vendor's model for that tier.
- The main session runs at most **`<N>` subagents of your own vendor** at once, unless the user asks for more. Set `<N>` in your own instructions; 4 is a common example. These count: native workers, relay jobs on any account of that vendor, and child sessions (not their helpers). These don't: jobs on separate API or OpenRouter accounts, and jobs in other CLIs (the `max_jobs` setting caps those). Start with a low number and raise it only when you have seen jobs run well together.
- **Low usage:** With `usage_ceiling = 1.0` on a runtime, CLI Subagents allows starts until the window is full. A lower ceiling still refuses starts earlier. When a pool has about 10% or less left in its 5-hour or weekly window (the `Room:` line or `subagent_accounts` shows it), you decide:
  - one job there: start it and say in one line that usage is low;
  - several jobs there: start one, tell the user how much is left, and ask whether to run the rest there too or on a pool with more room;
  - no answer by the time that first job reports, or by your next wake-up: start the rest on the pool with the most room for that tier, and say so;
  - the user's yes counts as their words for `override` when a cap would refuse the extra jobs.
  Subagents can't ask, so they take the pool with more room straight away.
- **Override:** only the user can lift CLI Subagents' limits. Use `override=<the user's words>` only when the user asked for more agents in this conversation ("spawn 10 Codex agents"), or after you warned them and they said yes. Never on your own judgment. If more agents would clearly help, ask first and say how much of the 5-hour window is left (the refusal's `Room:` line shows it). Override never gets past a real usage-limit cooldown, a spend cap or a model the account doesn't offer.
- If a later step has to wait for a slow CLI's result, still start it there, but tell the user ("X waits on this; the main vendor would be faster, say if you want it fast"). Use the main vendor instead only when the user says they need it fast.
- The relay agents' own descriptions invite you to use them. Ignore that; these rules decide.

## 8. Web research

For a quick lookup of your own, the main vendor's WebFetch and WebSearch come first, with the `playwright-cli` fallback, as your global instructions say. Use a second-vendor CLI for web research: finding facts, whether a tool or project already exists, how an app grew or marketed itself, what people say on Reddit or forums. Their search reaches sites such as Reddit that block the main vendor's web tools and automated browsers. Always `access=read`, and ask for sources with URLs and dates.

- Quick lookups (one fact, a few links, what one page or thread says): the fast search model (for example Gemini 4 Hydrogen), or the small model on your second-vendor account. Prefer the one whose search reaches Reddit and forums when the answer is there. Check whatever you rely on against the URLs. If one is refused, use the other.
- Important, deep or many-source research: your strong second-vendor model at `high` (for example Astra 6.3). Never the fast search model for this.
- YouTube: a fast search model finds videos and reads their title, channel, date and description, but can't watch them or read transcripts. Don't rely on it for what a video says.
- Deciding how to build something from that research stays with the main vendor.
- Exception, your strongest model: studying how other projects solve a problem you're building yourself, so you can adopt their solution. Copy their code where the license allows it (e.g. MIT), or write your own from what you learned where it doesn't. That needs judgment, and GitHub isn't blocked for the main vendor.
- Not your strongest model: learning how a tool works so you can use or integrate it (its docs, CLI flags, output formats, config, pricing, terms), even when that means reading its source. That's normal research: the strong second-vendor model as above.
- If you're not sure which of the two a job is, ask the user. Once the user has approved the work, don't wait: treat it as normal research (the strong second-vendor model).
- Keep work data with the vendor your work rules allow. Quick lookups can go to the fast pool without asking, unless your own rules say otherwise.

## 9. Asking first

These are example settings. Decide yourself which of them need a question, and write the list where your agent will read it.

- **Which pools (main session only):** a plan is one objective the user gave you, not each sub-task or fix round. When a plan will delegate real work and the user hasn't already said in this conversation which pools to use, ask once for that plan. Propose which pieces go to which pool and say why. Some reasons that matter:
  - UI work wants the main vendor;
  - research that needs Reddit or forums wants the second vendor;
  - an account's 5-hour window will run out before it resets, so the cheap pool should take the builds;
  - a pool is nearly out of quota.

  Take the numbers from the `Room:` line or the `subagent_accounts` tool, once. Ask this together with the account check (section 10), as one question, with your proposal written out before it.
  - **When you show the user a plan, put the pool proposal in it.** Their go-ahead on the plan then covers the pools too. Nothing starts before the user approves a plan that needs approval.
  - **After the user has approved the work**, a pool question must not stall it. If the user doesn't answer, go ahead with your proposal, or with whatever pool fits and has room, and say what you picked and why. A question has no timer and ending your turn on it waits indefinitely, so start the pieces whose pool is obvious first, then ask in your message. When a notification from those agents wakes you and there's still no answer, go ahead.
  - Subagents never ask about pools. They follow the pools they were given, or the tier order.
- **The max tier and your top model, at any effort:** the top tier is costly, so use it only on the user's word (section 13).
- **A second vendor on work** (other than quick web lookups, section 8): ask first if your company or plan rules are unclear. If the user says no, use the main vendor's model for that tier. A subagent can't ask the user, so it uses the main vendor's model for that tier straight away.
- Pools on your own accounts or a key you already allowed need no OK for work.

## 10. Accounts and keys

**More than one account of the same vendor.** Each has its own 5-hour and weekly limits (`max_jobs_per_account` decides how many jobs run on each). Main session only: when you plan work that needs subagents from the main vendor, check each account once:
- the first account: the `get_usage` tool;
- a second account: `claude.cmd -p /usage | Select-Object -First 4` in PowerShell, or `MSYS_NO_PATHCONV=1 claude -p /usage | head -4` in Bash. It runs locally, with no model call. Without `MSYS_NO_PATHCONV=1`, Git Bash turns `/usage` into a path and it goes to the model as a prompt.

Then tell the user in a line or two which account makes more sense and ask which one they want, in the same question as the pool choice (section 9). Once the user has approved the work, don't wait for this answer either: take the account you recommended. Quota left at a reset is lost, so usually pick the one that resets next, unless it's nearly used up. Use the answer for the rest of that plan; check again only for a new plan, when the user asks, or when a subagent hits a limit. Subagents never check usage or pick an account; their own helpers run on whichever account they're on.

**An API account** (`account=<your-api-account>`), billed per token to your own key:
- Your own work only, unless the user says otherwise in chat.
- Use it for one cheap model only unless the user names another: bigger models cost too much on a metered key.
- Use it only when the user asks for it directly in this conversation, or as the Reviewer in `loop-building` if you set that up as a standing use. For a direct request, confirm once before starting: the task, number of jobs and rough cost. That yes covers only those jobs. A small-model job costs cents.
- When your plan quota is low (an agent hit its limit, or usage is at 90% or more), you may ask the user once whether to use it. Never switch to it on your own.
- It's explicit-only: only a job started with `account=<your-api-account>` runs on it. Set `max_jobs` and `job_budget_usd` on the account so several jobs fit under its caps; without `job_budget_usd` one job reserves everything left.
- Set the caps yourself in the account's config (a rolling window and a total, for example). The `Room:` line shows what's left. A refusal at a cap is on purpose: tell the user, don't work around it, and never edit the caps. Only the user turns the account on or off.

**A pay-per-token key for the cheap model** (`account=<your-cheap-model-account>`, for example through OpenRouter), if you use one:
- Keep it to work, or to whatever the key owner allows. Write that rule down; a shared or company key stays inside its boundary.
- Set a weekly cap to the amount the key owner allows; for OpenRouter that's `openrouter_weekly_cap_usd`. Never change it on your own. CLI Subagents enforces it as a soft cap: at the cap it refuses new starts on that account, and running jobs keep going. Use `override` past it only on the user's words.
- Never give this account spend caps in CLI Subagents beyond that weekly figure: the main vendor's CLI prices foreign tokens far too high, so a per-token cap fires on a fraction of the real spend.

## 11. Nesting

- Know your depth. A subagent's prompt starts with a line like `[depth 1 of 2: you may start up to <helper limit> helpers; jobs on your cheap pools don't count]` or `[depth 2 of 2: you can't start subagents]`. A delegated CLI Subagents worker with no such line is depth 1. Otherwise you're the main session.
- When you start a subagent, begin its task with that line. For a relay, the option lines (`model=`, `account=`, ...) and the blank line after them come first: anything after the task starts is task text, so an option placed below the depth line is ignored and the job runs with defaults. With `subagent_start`, pass model, account and other options as tool arguments; option lines inside `prompt` have no effect. Give the subagent a task it can finish itself, plus at most the helpers it may start.
- A depth-1 subagent may start up to `<helper limit>` helpers at once. Jobs that count are the ones on your own accounts; cheap pools that CLI Subagents caps itself can be left out of the count, as the depth line says. Depth 2 starts none, so it can't use the bigger pools either; do that one level higher. `max_depth = 2` is the usual setting, and CLI Subagents enforces it for its own jobs.
- A CLI Subagents worker started straight from a session (the second vendor, the main vendor on a second account, or a cheap model inside the main vendor's CLI) may start helpers of its own, with `subagent_start`; its note from CLI Subagents says so. Its helpers can't, and they never get more access than it has.
- **Such a worker never starts your most expensive models** unless the user said so in chat. It may start the cheaper CLIs and accounts within the rules above.
- A subagent can't talk to the user. If a later step waits on a result it started, it says so in its report, and the main session tells the user.
- The same rules apply at every depth.

## 12. Child sessions

Some apps let the main session start a separate session instead of a subagent (for example `start_session` in the Claude desktop app). The user can talk to it, approve its prompts and steer it, and it runs on the main account. Default to subagents: the sidebar should stay short.

- **When:** only to build and test a new feature or subsystem at high tier or above that also runs past today (several PRs, or a service or timer left running) or needs the user along the way (design talks, root steps, live calls on someone's account). Bug fixes, reviews, and research-, report- or docs-only work stay subagents however big, and so do medium features (a cheap model orchestrates those). The exception is a session the user asks for or works in directly.
- **Propose first:** each gets a one-line reason in your plan, and approving the plan approves it. Told to start at once without a plan, start only clear cases and still give the reason.
- Only the manager starts them, at most 2 at once (an example number). When one's work is done, offer to archive it.
- **It is the orchestrator,** the one exception to "the manager doesn't run loops" (section 6): your strongest model at high or xhigh runs loop-building itself, with no orchestrator subagent inside and fewer helpers than section 11 allows (2, for example). For nesting it counts as depth 1: its helpers get the depth-2 line.
- **Its brief** also names a progress file to keep, which steps wait for the user, and when to report to the manager (SendMessage in the Claude desktop app): blockers, each PR, and the end.

## 13. A top model, only on request

Some plans offer a model above your strongest everyday one. Without one, apply this section to `worker-max` on your strongest model.

For example, Fable 5.2 is stronger than Opus, also at security work, but its safeguards refuse most security requests (see Security work below). It is very good at animation: 2D pixel-art sprites and sprite animation for games, and coded animation such as CSS, JavaScript or three.js clips. Going by public benchmarks, Fable high does slightly better than Opus xhigh for about 30% more per task, and about as well as Opus max for less; on big open-ended builds it has cost several times as much as Opus. Fable xhigh costs about what Opus max does and does a bit better on the hardest tasks. It runs out of context more often than Opus, so managers, orchestrators and child sessions never run on it.

- **Only on the user's word,** at any effort, even where it fits the table; the user may not want it now. When it would make sense, ask. Say what the task is and why your strongest model at xhigh isn't enough: what makes it the exception, or the trait that calls for it (security, animation), and why that gain is worth the extra cost. Add the effort you want and how much of its usage window is left. A subagent that needs it asks whoever started it with the same justification, and the ask goes up to the manager; the manager asks the user and passes the yes back in the user's words. Until the yes comes, carry on with your strongest model at the task's tier (xhigh for max-tier work).
- **Max tier** (features, hard or global jobs): the top model at high (`worker-high` with that model) for hard work xhigh may not crack, and at xhigh (`worker-xhigh`) for the hardest. A contained feature can go to it whole; for a global job, or anything long enough to fill its context, give it the hard parts and keep the rest on your strongest model. Its max effort (`worker-max`) only when the user names it, and the manager starts it.
- **Security work:** if the top model's safeguards reject security requests as hacking (Fable 5.2's do, even on your own app), phrase it as an authorized, read-only audit of your own code. Routine security work stays on your strongest everyday model. For something very hard and important, the top model does the read-only pass (one effort below the model you'd otherwise use) and your strongest everyday model makes the fixes.
