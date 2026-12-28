# Project context hook

Run `python scripts/cleanup.py open SESSION` from the repository root with a distinct session name per worker. Read both documents and keep the last line's receipt. Repeat after any context reset. This checkout keeps only the current nonce and document digest for each session in its own Git directory.

For hosts that support SessionStart, route the event JSON on stdin to `python scripts/cleanup.py hook SESSION` with the actual session ID. It returns additional context and rotates the receipt on startup, resume or compact. No host configuration or trust setting is installed by this repository.

For a managed Claude, Codex or Antigravity worker supply both `--read-first plans/cleanup/PLAN.md` and `--read-first .agents/skills/verify-csa/SKILL.md`. [Worker context](../../docs/hosts.md#what-reaches-a-worker) lists host limits and compact support. For an approved remote task, pipe the scoped task into `python scripts/cleanup.py brief SESSION RECEIPT` and review the outgoing text. Never send local setup or private notes. Without compact events, reissue the brief on the next turn. Confirm delivery in the host record before using the result.

Run the project check alongside normal Git hooks for each cleanup commit. Replace SESSION and RECEIPT with the current values.

```bash
git -c hook.csa-context.event=pre-commit -c "hook.csa-context.command=python scripts/cleanup.py check SESSION RECEIPT" commit
```

This opt-in hook checks the current packet and staged whitespace. It cannot certify comprehension or observe edits made outside this command. Run `python -m unittest discover -s scripts` to exercise stale packets and missing input. The quality checks run separately in CI.
