# Run Codex on a remote Linux host

Use `csa remote` in a manager shell when you want the worker, checkout and shell commands on another machine. `csa codespace` is an alias. Ordinary `csa run` and MCP jobs stay local. For an OpenAI-hosted environment see [Codex Cloud](codex-cloud.md).

## Set up once

Choose a Linux x86-64 host you trust, with Python 3.11+ at `/usr/bin/python3`, Git, Node.js, npm, coreutils and working Linux sandbox support. Use a dedicated, unprivileged user. The host can see the task, selected source and remote session. Anyone with control of the host or that user can access stored credentials.

- **GitHub Codespaces.** Use an existing [Codespace](https://docs.github.com/en/codespaces/developing-in-a-codespace/creating-a-codespace-for-a-repository) on the approved repository. Check who pays and your remaining allowance. Set an idle timeout of 30 minutes or less. CSA checks personal ownership and the billing account. It cannot verify your remaining credit or spending limit. GitHub CLI needs the Codespaces scope and [SSH access](https://cli.github.com/manual/gh_codespace_ssh). Confirm `gh codespace ssh -c NAME` works. It may create a local SSH key. Stop an idle host with `gh codespace stop -c NAME` after confirming no one is using it. Storage continues while stopped.
- **Your own Linux machine.** Use an explicit trusted OpenSSH alias such as `buildbox`. Verify its host key and confirm `ssh buildbox` works without prompts. Keep user SSH settings private. Do not configure forwards, hooks, or secrets in the alias. GitHub CLI on the manager still checks repository identity and visibility.

On the remote host, outside the checkout, install the pinned [Codex CLI](https://www.npmjs.com/package/@openai/codex) and sign in to the same ChatGPT subscription and workspace as the selected local account.

```sh
umask 077
root="$HOME/.local/share/csa-codex"
mkdir -p "$root/profile"
npm install --prefix "$root" --ignore-scripts --no-audit --no-fund @openai/codex@0.180.0
CODEX_HOME="$root/profile" "$root/node_modules/.bin/codex" login --device-auth
```

Complete [device sign-in](https://learn.chatgpt.com/docs/auth) yourself. Leave the login cache in that private profile. Never copy a login directory, personal token, agent configuration or SSH key into a repository. Keep the remote profile dedicated to these jobs. Do not add plugins, shared credentials or MCP servers. On Windows the manager uses the same pinned [local CLI](codex-cloud.md#requirements) as the Cloud command. On other platforms install the matching Codex CLI on PATH. Use a signed-in GitHub CLI with access to the project.

## Delegate

Start with a clean local checkout at a published branch tip. This preview reads GitHub metadata without starting a worker.

```sh
csa remote prepare --ssh-host buildbox --repo OWNER/PROJECT --branch main --cwd CHECKOUT --task "Review the parser against the fixtures"
```

For Codespaces replace `--ssh-host buildbox` with `--codespace NAME`. Omit the selector only when the repository has one unambiguous personal Codespace. Start a stopped host separately. Use `--path src/parser.py` for an edit and repeat for each permitted file. Without paths the worker has read-only access. Review the exact host, task, base and paths. Keep job output and approval records outside the checkout.

- A public branch is cloned on the remote host. For private projects get separate permission and add `--allow-private`. The branch must already exist at the approved tip in the host's checkout with an HTTPS GitHub origin. Codespaces uses `/workspaces/PROJECT`. On an independent host, provision a trusted clone at `~/.local/share/csa-codex/repos/OWNER/PROJECT`. CSA takes a fresh clone from that committed branch. It does not send local files or synchronize unpublished changes.
- The manager verifies the owner's actual approval. The quote must include Codespace, Codespaces or SSH as appropriate and contain at least three words. For private work include the exact owner/repository. The digest binds the local preview. The quote alone does not authenticate consent.
- From Claude or a verified different Codex login run `csa remote start JOB --confirm DIGEST --approval "OWNER'S EXACT APPROVAL"`. Use `--account NAME` at preview time for a different configured subscription.
- From the same primary Codex login run `csa remote reserve JOB --confirm DIGEST --approval "OWNER'S EXACT APPROVAL"`. It verifies capacity and stages the isolated checkout. Execute the returned `native_argv` directly **once** as an argument list. Use an empty local directory, the same authorized OS and GitHub profile, and no credential or provider overrides. Never evaluate shell text returned by a worker.

For example, after checking the successful reservation response in PowerShell, with the parsed JSON in `$reservation`:

```powershell
$executable, $arguments = $reservation.native_argv
& $executable @arguments
```

The native command starts the pinned Codex process through SSH. It should acknowledge the same job. If the connection drops, look up the original job. Never launch it again.

## Results and limits

```sh
csa remote status JOB
csa remote collect JOB --wait 600
csa remote cancel JOB
```

Status reads the local ledger. Collect can wait up to 1,800 seconds. Cancel fences a job before launch or requests termination of a running job. Collect again to reconcile a pending cancellation. A lost connection, interrupted host or missing evidence can leave a slot reserved. Check the original host first. Only use `collect JOB --discard "reason"` to reject a confirmed terminal result. Exit 3 on collect or cancel means inspect the state. Keep unresolved jobs for recovery.

Each job has a private folder under the remote installation's `jobs` directory and a local record under the CSA home's `cloud/jobs`. Keep the job ID and host together. These folders and the remote Codex session history persist until removed. Use separate jobs for independent paths. Existing local runtime, account and global execution slots apply. An optional `remote.json` in the CSA home with `{"max_jobs": 3}` sets a lower shared remote limit.

Only a verified result reaches `review`. Read `result.md` and inspect `review.patch`. Verify the SHA-256 and replay in a separate clean checkout at the approved base as described in [local review](codex-cloud.md#review-here). CSA never applies, merges or publishes a remote patch. This endpoint limits raw patches to 32 MiB and receipts to 64 MiB. Oversized results require manual review on the host.

Workers run Astra High without helpers, with a restricted environment, filesystem and command network policy. Edit access covers a disposable checkout. The file list is enforced at export and local replay. The model service still receives the task and selected content. Use only a trusted project and host. The remote host supplies the evidence and is not independently attested. Local skills, hooks, post-compaction enforcement, hardware and services do not travel. Keep tasks that require them on the manager's machine.
