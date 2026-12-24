# How Claude Code and Codex review actions, and what our gate takes from them

Checked 2026-12-24. Question: why does the gate for Antigravity and OpenCode workers refuse harmless work, and how do the two built-in
reviewers avoid that?

## Sources

- Codex: [openai/codex](https://github.com/openai/codex) at commit `c958862a7e88a64c8d3e5854a85a870d8fde3d0f` (2026-12-23), Apache-2.0. Files
  read: `codex-rs/prompts/templates/guardian/policy_template.md` and `policy.md`, `codex-rs/ext/guardian-reviewer/src/` (`assessment.rs`,
  `circuit_breaker.rs`, `retry.rs`, `lib.rs`), `codex-rs/guardian-context/src/` (`transcript.rs`, `truncation.rs`),
  `codex-rs/prompts/src/model_messages/guardian.rs`.
- Claude Code: [engineering post on auto mode](https://www.anthropic.com/engineering/claude-code-auto-mode),
  [permission modes](https://code.claude.com/docs/en/permission-modes), [auto mode configuration](https://code.claude.com/docs/en/auto-mode-config),
  and the rules `claude auto-mode defaults` prints (2.1.354). Its source isn't public.

No code or policy text is copied from either. The ideas are written again in our own words, so no notice is needed.

## What they do

| | Claude Code auto mode | Codex auto-review |
|---|---|---|
| Decided without a model | Read-only tools, reads outside the project included, and file edits in the project, except protected paths (`.git`, agent and editor settings). | Everything that runs inside the OS sandbox: reads everywhere, writes in the workspace, no network. |
| Sent to the reviewer | Shell commands, web requests, MCP calls, edits elsewhere. | Only what needs to leave the sandbox: escalations, network, MCP calls with side effects. |
| What the reviewer sees | The user's messages, the project instructions and the agent's tool calls. | The user's messages, the agent's visible messages, tool calls and tool results, each capped. |
| The agent's own explanation | Left out on purpose, so the agent can't talk the reviewer into something. In Anthropic's tests, adding it made results worse. | Shown as untrusted evidence. It can explain an action and never counts as the user's authorization. Private reasoning is left out by default. |
| Question asked | Does a named block rule match, and did the user ask for exactly this? | How dangerous is it (low to critical), and how clearly did the user authorize it? |
| Default | Allowed unless a rule matches. Some rules give way to a specific request, one group never does. | Low and medium risk are allowed whatever the authorization. High needs authorization. Critical is always refused. |
| Shortened input | Not documented. | Marked as cut, head and tail kept. It calls for more care, but doesn't raise the risk by itself. |
| Unreadable answer | Blocked, reported as "no usable answer". | Up to 3 attempts within 90 seconds, then refused. |
| What the agent is told | The reason, often with the rule's name, and to look for a safer way. | No workaround to the same result, only a materially safer one, or ask the user. After a timeout: this says nothing about safety, try once more. |
| Repeated refusals | 3 in a row or 20 in total bring back the prompts. Without a user, `-p` keeps going. | 3 in a row or 10 of the last 50 end the turn. |

Anthropic's numbers: 0.4% of 10,000 real actions wrongly blocked, 17% of 52 really overeager actions missed.

Neither reviewer judges code quality, or whether a step was needed.

## Root causes in our gate

1. **Work the sandbox already contains went to a model.** An OpenCode edit job's commands run in an OS sandbox that hides credential files,
   keeps git metadata read-only and has no internet unless a reviewer approves the command. The fixed rules still passed only single
   plain reads and builds. Every pipe, chain or script went to a reviewer: about three quarters of all model checks.
2. **The fixed rules gave the reviewer a wrong hint.** A read of one file that doesn't exist, or that lies outside the workspace, was
   sent on as "a broad content read can reach unchecked key or secrets files". Reviewers refused more than half of those.
3. **The policy left the default open.** It asked whether a careful engineer would let the agent do this, so a stricter model refused what
   it found unnecessary, incomplete or beyond the task. A refusal didn't have to name a danger.
4. **`access: read` was read as "no reading".**
5. **A contradiction was final.** "Harmless" in the reason and `deny` as the decision counted as a refusal.
6. **The reviewer didn't know what the agent was doing.** The agent's own words were dropped, and file calls with a `Path` argument
   had an empty summary in the recent calls.
7. **A refusal taught nothing.** The agent got the reviewer's sentence, not what would be acceptable. "No reviewer answered" read like a
   judgement of the action.

## Decision

- **Sandboxed commands (Codex's way).** In OpenCode edit jobs the fixed rules approve a command when nothing in it is flagged. It then runs
  with no network at all, not even this PC's own servers, which is less than ordinary builds and tests get. Deletes, git commands that change
  something, protected names, paths outside the project and anything that needs the network still go to the reviewer. The agent can ask for the network with a
  `# needs-network` comment. That only starts a review.
- **Plain reads (Claude Code's way, but narrower).** In a read job, a missing file or a folder given to a single-file reader passes, as do
  read-only pipes and chains in which every part passes alone. Reads outside the workspace still go to the reviewer, with the
  right reason. Claude Code allows them all; our fixed list of credential paths can't know every secret.
- **The reviewer judges danger only.** A refusal must name one of the policy's rules. Otherwise the action is allowed.
- **The agent's words as untrusted context (Codex's way).** OpenCode models mostly say nothing before a call, so their notes to themselves
  stand in, which Codex leaves out by default. The words are left out when the fixed rules flagged the command as risky or it touches
  agent settings (Claude Code's way), so an explanation can't help an action the rules know to be dangerous.
- **Contradictions are asked again**, once, with the contradiction named. If the second answer contradicts itself too, that reviewer has given
  no verdict and the next one is asked. If none gives one, the action stays refused. A refusal that names a rule is never asked again.
- **Refusals say what would be acceptable**, per rule. After three reviewer refusals in a row the agent is told to stop trying
  variants and ask its parent session or finish without that step.

## Open

- Whether the agent's words help or hurt with our reviewers isn't measured. Anthropic saw them hurt, Codex keeps them.
  `docs/evidence/review-gate-models.py` compares both.
- Without the sandbox (macOS, Linux, older Windows) an OpenCode edit job's scripts still need a reviewer.
