---
description: Hand a task to a subagent and bring back the result
argument-hint: <task description>
---

For work on the account this session already uses, delegate through Claude Code's native Agent tool.
For another account or CLI, use CLI Subagents as described below.

$ARGUMENTS

1. Turn the request into a self-contained task: the goal, which files or folders matter, what must not be touched, and how to check the result. The subagent can't see this conversation. Write it to a file in your scratchpad.
2. Start it with one Bash call in the background (`run_in_background: true`): `csa run --watch --cwd <absolute path of the current project> --access read --prompt-file <task file>` for analysis or review, or `--access edit` when files should change. Add `--runtime codex`, `antigravity` or `opencode` (and `--model`, `--effort`) when the user asked for Codex, Gemini or OpenCode. The first output line names the job.
3. Keep working. You are told when the command exits: its last lines give the result, or a question with the command to answer it (`csa message <JOB> --reply-to <ID> --watch "<answer>"`, again in the background). `csa peek <JOB>` shows what it is doing meanwhile.
4. Check the work (read changed files, run the relevant tests) and report what the subagent did.

If `csa` can't run in the background here, use the MCP tools instead: `subagent_start` with the task, `cwd` and `access`, then `subagent_wait` with the job ID, answering any `open_questions` with `subagent_message`.
