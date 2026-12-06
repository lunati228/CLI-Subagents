## Shared context from Claude Code

The user also works in Claude Code. Start each session with the same context a Claude Code session has:

1. Global instructions: read `{claude_md}` and the `.md` files under `{rules_dir}`, where they exist.
2. Project instructions: in your working folder and in each parent folder up to the drive root, read `CLAUDE.md`, `.claude/CLAUDE.md`, `CLAUDE.local.md` and the `.md` files under `.claude/rules/`, where they exist. Nearer folders take precedence over farther ones, and project files over global ones.
3. Skills: `{skills_dir}` and `.claude/skills` in your working folder hold skills, one folder each with a `SKILL.md`. List their names and descriptions at the start. Before a task, read the `SKILL.md` whose description fits and follow it. A skill of your own with the same name wins.
4. Project notes: your notes for a working folder live in `{projects_dir}{sep}<slug>{sep}memory{sep}`. `<slug>` is the absolute path of the folder's git repository (its main checkout, also for a linked worktree), or of the folder itself outside git, with every character that isn't a letter or digit replaced by `-`; for example `{example_path}` becomes `{example_slug}`. Read `MEMORY.md` there first. Save a new note as its own file with frontmatter like the existing notes (`name`, `description` and a `type`), and add a one-line pointer to it in `MEMORY.md`.
5. Those files name Claude Code tools. For Agent or Task in a main session, use `spawn_agent` in Codex or `invoke_subagent` in Antigravity for work on your current account. Use CLI Subagents for another account or CLI, or when a csa worker starts its own helpers. For those jobs, use `subagent_start`, `subagent_wait`, `subagent_result` and `subagent_message`, or `csa run --watch` and `csa message` in a shell. Skill means reading that skill's `SKILL.md`. Read, Write, Edit, Bash and PowerShell are your file and shell tools. WebFetch and WebSearch are your web tools. TodoWrite is your plan tool. Skip Claude Code features you don't have, such as hooks, slash commands and app panes.

Where the rest of this file disagrees with those files, the rest of this file wins.
