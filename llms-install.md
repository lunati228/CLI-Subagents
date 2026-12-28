# Install CLI Subagents for a user

Use Python 3.11 or newer. Leave credential files and managed homes under `~/.cli-subagents/homes/` alone. The user completes logins, approves permissions and restarts the hosts. Ask before running a real job or `doctor --live`, which uses quota.

## Install and preview

```bash
pipx install git+https://github.com/lunati228/CLI-Subagents
csa --version
```

Without pipx, use `pip install --user git+https://github.com/lunati228/CLI-Subagents` and check that the scripts directory is on PATH.

Before setup on supported Windows 11 (24H2/25H2 and later), tell the user that the [OpenCode sandbox](docs/sandbox.md) downloads about 540 MB once, verifies it and retains about 37 MB. `--no-sandbox` skips installation. The separate `[sandbox]` setting `enabled = false` disables the sandbox.

Use only the account folders the user named. Omit the account arguments if there are none. Prefix ambiguous folders with `claude:`, `codex:` or `antigravity:`. These examples use existing logins.

```bash
csa setup --dry-run --account max-2=~/.claude-2 --account codex:plus-2=~/.codex-2
csa setup --account max-2=~/.claude-2 --account codex:plus-2=~/.codex-2
```

Setup installs the plugin in detected hosts and registers and syncs the accounts. It can run again. Use `--host claude`, `--host codex` or `--host antigravity` to limit the installation. For manual registration use `csa accounts add NAME --home FOLDER --no-login` with `--runtime` for a non-Claude account. Omit `--no-login` to start a new login.

With a Claude Code folder, setup adds [managed context](docs/hosts.md#your-claude-code-context-in-codex-and-antigravity) to Codex and Antigravity and registers Claude skills in Antigravity. Text outside the block stays intact. Use `--no-context` to skip this or `csa context --remove` to undo it. [Worker context](docs/hosts.md#what-reaches-a-worker) is a separate opt-in.

To install only in Codex, leave instruction files alone and skip the sandbox download, keep the same options on preview and apply. Replace the example folder with the one the user supplied.

```bash
csa setup --dry-run --host codex --account codex:spare=~/.codex-spare --no-context --no-sandbox
csa setup --host codex --account codex:spare=~/.codex-spare --no-context --no-sandbox
csa doctor --runtime codex
```

On supported Windows hosts, doctor still checks MXC after `--no-sandbox`. If MXC is absent, doctor can exit with status 1 even when Codex setup succeeded. Report the missing sandbox separately. Keep the user's download choice.

## Check the installation

Run `csa doctor --runtime RUNTIME` for each configured runtime. Plain `csa doctor` checks Claude only. Show the user the “Still needed from you” list, including any PATH change, browser login, restart or Claude Code `/reload-plugins`. Extra accounts use `csa accounts login NAME`. Use the host's own login for the primary account.

Offer the optional [delegation rules](docs/delegation.md). Ask which host, home model and optional first choice to use per tier, and which work folders to list with `--work-folder`. Work stays with the home vendor. Preview the user's choices with `csa rules --show` and install with `--install` only if they agree.

## Troubleshooting and updates

See the [host commands and verification steps](docs/hosts.md). Claude runs `claude plugin marketplace update cli-subagents` and `claude plugin update cli-subagents@cli-subagents` on update. Codex uses `codex plugin marketplace upgrade cli-subagents` and `codex plugin add cli-subagents@cli-subagents`. If the Claude command is missing or fails, setup can merge the marketplace and plugin entries into settings with a backup. `--claude-route settings` selects that route. Antigravity uses a packaged plugin and global MCP registration.

If plugins are unavailable, use `claude mcp add --scope user cli-subagents -- csa mcp` or `codex mcp add cli-subagents -- csa mcp`. MCP alone omits the skill, `/cli-subagents:delegate` and wake-up hooks. [Other MCP clients](docs/hosts.md#any-other-mcp-client) can copy the skill with its host notes.

Preview with `csa update --dry-run`. `csa update` uses the original package manager (pipx, uv or pip) and refreshes the host plugins. On Windows run the printed package command, then `csa update --no-package` to refresh plugins from the new version. Restart the hosts afterward.
