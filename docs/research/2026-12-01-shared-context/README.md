# Claude Code context for sessions opened in Codex and Antigravity (0.2.60)

Branch `shared-context`, cut from `main` at `a845b81` (0.2.58), with `main` at `3136e27` (0.2.59)
merged in before the runtime files changed. Machine: the owner's Windows 11 PC (Python 3.12,
Codex CLI 0.172.0, agy 1.5.21), 2026-12-01.

## Problem

Before this change, only jobs that csa starts got the user's Claude Code context, through the
per-job note from `hosts.parent_note`. A session opened by hand in the Codex app or CLI, or in the
Antigravity app or `agy`, read only its own files and knew nothing of `~/.claude`.

## Design

The block points to the original files and copies none of them.

- `csa setup` writes a managed block between `<!-- cli-subagents:context:start -->` and
  `<!-- cli-subagents:context:end -->` into `CODEX_HOME/AGENTS.md` and `~/.gemini/GEMINI.md`
  (the paths come from csa's config: `[codex] primary` and `[antigravity] primary`, which default to
  `CODEX_HOME` or `~/.codex`, and `~/.gemini`). It reuses `rules.update_file`, now parameterized with
  markers, label and backup suffix. Bytes outside the markers never change; the file's own line
  endings are kept; the first change to an existing file leaves `AGENTS.md.csa-context-backup`.
- The block is static and the same for every workspace: global `CLAUDE.md` and `rules/` (real paths,
  `CLAUDE_CONFIG_DIR` respected), project files in the working folder and every parent, the skills
  folder, the project-notes folder with the slug rule, a tool-name mapping, and a version line
  `<!-- cli-subagents:context:version 1; Claude Code folder: <path>; ... -->`. Template:
  `src/cli_subagents/templates/shared_context.md`. It holds paths and instructions, no file contents.
- Kept current: every `jobs.create_job` and `csa update` call `context.refresh`, which rewrites a
  block only when its version differs from `CONTEXT_VERSION`, and renders it with the Claude Code
  folder the block already names. A test or another `CLAUDE_CONFIG_DIR` can't repoint it that way;
  only `csa context --install` or `csa setup` does. The refresh never adds a block, so
  `csa context --remove` sticks, and it is skipped inside a worker (`CLI_SUBAGENTS_JOB_ID` or
  `CLI_SUBAGENTS_DEPTH` set), whose environment points at an account folder. Errors never stop a job.
  The refresh runs before the runner syncs the account folder, so the account's hard link to
  `AGENTS.md` is renewed in the same job (`sync._sync_file` relinks a primary saved as a new inode).
- `csa context [--show | --status | --install | --remove] [--target all|codex|antigravity] [--dry-run]`
  gives manual control. `csa setup --no-context` skips it.
- Per-job note: `parent_note(parent, runtime, global_file)` gets the worker's own global file
  (`account.home/AGENTS.md` for Codex; the worker home's `.gemini/GEMINI.md` for agy). When that
  file holds a block of the current version that names every global path of the parent
  (`context.block_covers`), the note leaves out the global instruction files and skill folders and
  keeps the project lines. If the block names another Claude folder or has another version, the
  note keeps everything.
- Gap fixed: `host_context` now collects project instruction files from parent folders too. For
  Claude Code: from the working folder up to the home folder when it is inside it, else up to the
  drive root (Claude Code itself reads every parent), at most 64 levels. For Codex and Antigravity:
  up to the git checkout root, as their docs say. Each parent file must resolve inside its own
  folder. A `.claude` folder that has `projects/` (a Claude config folder such as the home folder's)
  never counts as a project's. The note also names the job folder's Claude project-notes folder
  (`memory` key), and the agy review gate may read it. OpenCode workers accept parent files under
  the same one-folder rule (`PARENT_INSTRUCTION_NAMES` in `runtimes/opencode.py`) instead of warning.
- Antigravity skills: `~/.gemini/config/skills.json` gets one entry `{"path": "<claude>/skills",
  "exclude": [...]}`; other entries stay. `exclude` lists folders without a `SKILL.md` (such as
  `synced`) and names that `~/.gemini/config/skills`, `~/.gemini/antigravity-cli/skills` or
  `~/.gemini/skills` already have, so the portable `code-review` and `simplify` keep winning. A file
  that isn't a JSON object is left alone. Removing the entry deletes the file only when nothing else
  was in it.
- MCP is out of scope: neither app can point at another tool's MCP list. Follow-up below.

## The block (as rendered for `C:\Users\me\.claude`)

```text
<!-- cli-subagents:context:start -->
<!-- cli-subagents:context:version 1; Claude Code folder: C:\Users\me\.claude; managed by `csa context`, edits inside are replaced -->
## Shared context from Claude Code

The user also works in Claude Code. Start each session with the same context a Claude Code session has:

1. Global instructions: read `C:\Users\me\.claude\CLAUDE.md` and the `.md` files under `C:\Users\me\.claude\rules`, where they exist.
2. Project instructions: in your working folder and in each parent folder up to the drive root, read `CLAUDE.md`, `.claude/CLAUDE.md`, `CLAUDE.local.md` and the `.md` files under `.claude/rules/`, where they exist. Nearer folders take precedence over farther ones, and project files over global ones.
3. Skills: `C:\Users\me\.claude\skills` and `.claude/skills` in your working folder hold skills, one folder each with a `SKILL.md`. List their names and descriptions at the start. Before a task, read the `SKILL.md` whose description fits and follow it. A skill of your own with the same name wins.
4. Project notes: your notes for a working folder live in `C:\Users\me\.claude\projects\<slug>\memory\`. `<slug>` is the absolute path of the folder's git repository (its main checkout, also for a linked worktree), or of the folder itself outside git, with every character that isn't a letter or digit replaced by `-`; for example `C:\Projects\app` becomes `C--Projects-app`. Read `MEMORY.md` there first. Save a new note as its own file with frontmatter like the existing notes (`name`, `description` and a `type`), and add a one-line pointer to it in `MEMORY.md`.
5. Those files name Claude Code tools. Use yours instead: Agent or Task (start a subagent) is CLI Subagents' `subagent_start`, then `subagent_wait` and `subagent_result`, or `csa run --watch` in a shell; SendMessage is `subagent_message` or `csa message`; Skill means reading that skill's `SKILL.md`; Read, Write, Edit, Bash and PowerShell are your file and shell tools; WebFetch and WebSearch are your web tools; TodoWrite is your plan tool. Skip Claude Code features you don't have, such as hooks, slash commands and app panes.

Where the rest of this file disagrees with those files, the rest of this file wins.
<!-- cli-subagents:context:end -->
```

About 2.4 KB, well under Antigravity's 24,000-byte per-file cut and Codex's 32 KiB project-doc limit.

## Findings with sources (fetched 2026-12-01)

### Which global file each app reads

| App | Global file | Source |
|---|---|---|
| Codex CLI (`codex`, `codex exec`) | `CODEX_HOME/AGENTS.override.md`, else `CODEX_HOME/AGENTS.md` (default `~/.codex`); "Codex uses only the first non-empty file at this level" | https://learn.chatgpt.com/docs/agent-configuration/agents-md (redirect from developers.openai.com/codex/guides/agents-md) |
| Codex app | The app's settings page: "Edit your personal instructions in `AGENTS.md` for the selected machine" | https://learn.chatgpt.com/docs/reference/settings.md |
| Antigravity app and CLI | `~/.gemini/GEMINI.md`, `~/.gemini/AGENTS.md`, `~/.gemini/config/GEMINI.md`, `~/.gemini/config/AGENTS.md`, and `~/.gemini/config/rules/*.md` (those need frontmatter). Standalone files are always active. Files over 24,000 bytes are truncated; global and always-on rules share a 20,000-token budget | https://antigravity.google/docs/rules.md |
| Claude Code | `CLAUDE.md` and `CLAUDE.local.md` in the working folder and every folder above it; notes in `~/.claude/projects/<project>/memory/`, "derived from the git repository, so all worktrees and subdirectories within the same repo share one auto memory directory"; first 200 lines or 25 KB of `MEMORY.md` load | https://code.claude.com/docs/en/memory |

The Codex docs page covers the CLI and doesn't name the app. The app's settings page shows it edits
the same `AGENTS.md`, and the app shares `~/.codex` with the CLI. The live check below shows Codex
0.172.0 putting `CODEX_HOME/AGENTS.md` into the model's input.

Note for the owner: the Codex app's instruction editor writes the same file, so the block shows up
there. Editing outside the markers is safe. Edits inside are replaced on the next install.

### Can each app read another skills folder?

- Codex: no setting. The docs list user skills in `$HOME/.agents/skills`, admin skills in
  `/etc/codex/skills` and system skills; `[[skills.config]]` only enables or disables skills
  (https://learn.chatgpt.com/docs/build-skills). The source agrees: `codex-rs/ext/skills/src/host_roots.rs`
  (openai/codex, read 2026-12-01) builds user roots from `$CODEX_HOME/skills` ("Deprecated user skills
  location ... kept for backward compatibility"), `$HOME/.agents/skills` and the system cache. Extra
  roots come only from the app server's runtime request `skills/extraRoots/set`
  (`app-server/tests/suite/v2/skills_list.rs`), not from `config.toml`. Codex follows symlinked skill
  folders, and two skills with one name both show up in its selectors. So the block's pointer covers
  Codex. An owner option, not done: link `~/.agents/skills` to `~/.claude/skills`. OpenCode also
  scans `~/.agents/skills` and `~/.claude/skills`, so it might then list each skill twice. That is an
  assumption from csa's OpenCode notes and wasn't tested.
- Antigravity: yes, through discovery manifests (https://antigravity.google/docs/customization-discovery?tab=cli):
  a personal `~/.gemini/config/skills.json` with `entries` (absolute paths; `~` is not expanded; a
  folder is scanned one level deep), `include_only`, `exclude` and `inherits`. For name clashes,
  personal `~/.gemini/config/` and its manifests rank below the workspace. The CLI-only folders
  `~/.gemini/antigravity-cli/skills/` and `~/.gemini/skills/` outrank everything, and the App doesn't
  read them. The installed agy 1.5.21 binary contains the strings `skills.json` (18 times),
  `include_only` (6) and `personal_customization_dir` (1) (`grep -c -a -F` on `agy.EXE`, 248,598,808
  bytes). Not checked live: no Antigravity job was run, to save Neon quota.

### Slug rule

Checked against the owner's `~/.claude/projects` (753 folders, 2026-12-01): every name matches
`[A-Za-z0-9-]*`, and `C:\GitHub\CegTec\.worktrees\pool-ingest-db-load` became
`C--GitHub-CegTec--worktrees-pool-ingest-db-load`. The dot also turns into `-`, so the rule is
"every character other than a letter or digit", not only `:`, `\` and `/`. Worktree folders of this
repository have empty `memory/` folders of their own, while the notes sit under the main checkout's
`C--GitHub-Personal-CLI-Subagents`, as the docs say. csa maps a linked worktree to its main checkout
by reading git's metadata files (`worktrees.main_checkout`, never running `git`). The longest name
is 185 characters, so Claude Code's handling of long paths wasn't observed. For a slug over 200
characters csa takes the one folder that starts with its first 200 characters and an extra `-`,
or names no folder.

## Tests

New: `tests/test_shared_context.py` (16 tests, temp homes only through `helpers.TempHome`):
CODEX_HOME and CLAUDE_CONFIG_DIR targets, install keeps the user's bytes and CRLF endings and is
idempotent, removal keeps own text and other manifest entries, manifest excludes and a non-object
manifest, refresh only on another version and keeping the named Claude folder, no refresh inside a
worker, setup only for given hosts and dry run, slug rule, worktree to main checkout, parent-folder
collection (order, home `.claude` and config folders skipped, memory), Codex stopping at the
checkout root, note dedupe (current block, old version, other Claude folder, everything covered),
and OpenCode accepting a parent `CLAUDE.md` while refusing another parent file.

The owner's real files were hashed before and after the full suite and were unchanged:
`~/.codex/AGENTS.md` `2a2ec7f7...26ad`, and `~/.gemini/GEMINI.md`, `~/.gemini/AGENTS.md` and
`~/.gemini/config/skills.json` absent both times.

Full suite, run once on the finished code before three small edits (dry-run wording, a
docstring, a comment), `PYTHONPATH=src python -m unittest discover -s tests -t tests`, last lines:

```text
Ran 1319 tests in 1019.775s

OK (skipped=6)
```

The modules touched by the later edits ran again afterwards
(`test_shared_context test_setup test_rules test_hosts test_opencode test_opencode_docs`):
`Ran 132 tests in 38.064s`, `OK (skipped=1)`.

Antigravity adapter, `cd adapters/antigravity && python -m unittest discover -s tests`:

```text
Ran 58 tests in 0.829s

OK (skipped=1)
```

Only Windows with Python 3.12 ran locally. CI also covers Python 3.11 and 3.13 on Linux and macOS;
the new files parse with the 3.11 grammar (`ast.parse(..., feature_version=(3, 11))`).

## Live check

Planned: a Luna job on `codex-2` that reads a test block. Both Codex accounts were at their usage
limits (`codex-2` until 21:11, primary until 01:13), so `csa run` refused the start and no model
was called:

```text
csa: Codex account 'codex-2' is at its usage limit until 21:11. Try again after 21:11.
```

For that attempt, the `codex-2` account folder's `AGENTS.md` (a hard link to `~/.codex/AGENTS.md`)
was unlinked and replaced with the test file for about a minute, then linked again with `ln`. Same
inode as `~/.codex/AGENTS.md`, 2 links, as before. `~/.codex/AGENTS.md` was never written.

Instead, a check that needs no model call: `codex debug prompt-input` prints the input list Codex
would send to the model. Command, from an empty folder, with a temporary `CODEX_HOME` holding only
the test file:

```bash
CODEX_HOME=<scratch>/live-codex-home codex debug prompt-input "ping" > live-prompt-input.json
```

Input: `AGENTS.md` = a first line "When the task asks for the shared-context marker, answer with
BLUE-HERON-7." followed by the block rendered for `C:\Users\JOBS\.claude` (2,385 bytes, sha256
`ad438d58f3d5e014a98f6678c112e22cff140d1c2ee9114e1330a0c9c3849029`). Codex 0.172.0 exited 0 with 7
input items (73,660 bytes of JSON). Item 5, a user message, starts:

```text
# AGENTS.md instructions

<INSTRUCTIONS>
# Live check (temporary test file)

When the task asks for the shared-context marker, answer with BLUE-HERON-7.

<!-- cli-subagents:context:start -->
<!-- cli-...
```

and contains `1. Global instructions: read `C:\Users\JOBS\.claude\CLAUDE.md``. The marker, both
markers and the block heading are all in the model's input. The only other output was Codex's
warning that it won't create helper binaries under a temporary folder. Still open: a model run
that answers with the marker. It needs Codex quota (Luna on `codex-2` after 21:11).

## Follow-ups

- MCP: each app keeps its own server list; csa still passes the parent's servers to its own workers.
  Pointing a hand-opened Codex or Antigravity session at Claude Code's MCP servers would need a
  translated copy in each app's config, which this design avoids.
- Live model checks: Luna on `codex-2` with the block, and one Antigravity session that lists a
  Claude skill through `skills.json`.
- csa's own agy workers run in a temporary home without `config/skills.json`. They get the skill
  folder from the block in their `GEMINI.md` or from the per-job note.
