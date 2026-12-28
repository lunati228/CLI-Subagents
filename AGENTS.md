# CLI Subagents

## Installing for someone

Follow the [installer](llms-install.md). Warn before the Windows [sandbox](docs/sandbox.md) download of about 540 MB. Use `--no-sandbox` to skip it. The implementation and policy live in [src/cli_subagents/sandbox/](src/cli_subagents/sandbox/). Let the user handle logins, permission prompts and restarts. Offer delegation rules only as an option. Never read, copy or print credentials or edit managed homes under `~/.cli-subagents/homes/`. Get consent before `doctor --live` or any real job that uses quota.

## Working on the repository

Python 3.11+, standard library at runtime. Start with the [repository map](README.md#repository-layout) and [verification skill](.agents/skills/verify-csa/SKILL.md). Run from the root with `PYTHONPATH=src:tests` on POSIX or `$env:PYTHONPATH="src;tests"` in PowerShell.

| Rule | Check |
| --- | --- |
| Use temporary homes and fake providers. Never invoke a real provider or use real profiles in tests. | `tests/helpers.py` supplies TempHome and fake launchers. Review new subprocesses separately. |
| Preserve provider-specific access, effort, account, resume and context behavior. | `python -m unittest discover -s tests -t tests` and the [feature checks](.agents/skills/verify-csa/SKILL.md) |
| Keep Cloud separate from local launch. Collect native turns without dispatching again. | `test_local_execution`, `test_cloud_backend` and `test_cloud_checkout` |
| Raise the package and plugin versions together for shipped changes, including commands, hooks and skills. | `python scripts/check.py` checks agreement. Add `--base COMMIT` for the bump and type comparison. |
| Verify that existing MCP servers can still discover tools and run jobs after an upgrade. | `python scripts/verify_upgrade.py -v` with full Git history |
| Keep comments that explain a constraint. Omit decorative dividers. | `python scripts/check.py` checks dividers. Review the reasons manually. |
| Keep linked documents in Git. | `python scripts/check.py` checks local Markdown destinations. |

For the [cleanup branch](plans/cleanup/PLAN.md), use the [project hook](plans/cleanup/hooks.md) at startup, resume and after compaction. Host trust and permission decisions stay with the user.
