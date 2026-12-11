# CLI Subagents install fixes

Measured on 2026-12-08 on `the test PC`, Windows 11 build 26300, Python 3.12.10, Git for Windows 2.56.0.windows.2 and Antigravity CLI 1.5.26. The baseline is `68bf5b0`. The fixes are `17640a3` (instruction files) and `b90ff67` (Antigravity). All config writes and host fixtures used temporary homes. The Antigravity CLI probes ran plugin and MCP management commands without a model session.

## Hard-linked instructions

`rules.update_file` wrote a sibling and renamed it over the primary file. Account homes still pointed at the original file. Context install, refresh, and remove share this writer. Setup calls install, update calls refresh, and delegation rules use the same writer for Claude's `CLAUDE.md`, Codex's `AGENTS.md`, and Antigravity's `GEMINI.md`.

The writer now serializes csa updates to the primary path. A file with multiple hard links gets a fresh backup flushed to disk before an in-place write. The writer flushes the update and attempts to restore the previous bytes if the write raises an I/O error. Readers can observe the write in progress. Files with a single link keep the atomic rename. Claude settings and the Antigravity skills manifest are outside the hard-linked sync plans. Codex's installed viewer files live in its primary `agents/` folder, also outside the sync plan.

The regression test uses real NTFS hard links and checks the file identity and contents across setup, context install, update, and removal. With that test added to `68bf5b0`, the shared-context module returned:

```text
FAIL: test_setup_context_install_and_update_keep_linked_account_instructions_current (host='codex')
AssertionError: False is not true
FAIL: test_setup_context_install_and_update_keep_linked_account_instructions_current (host='antigravity')
AssertionError: False is not true
Ran 17 tests in 0.987s
FAILED (failures=2)
```

## Antigravity clone and detection

The old route ran `agy plugin install https://github.com/lunati228/CLI-Subagents`. On this machine inside the Windows sandbox, Git completed the clone and Antigravity then ran `git submodule update --init --recursive`. That command returned 66 with empty output, even though `git ls-files --stage` on `68bf5b0` shows no gitlinks and there is no `.gitmodules`. Running Git's submodule command directly reproduced exit 66, and Git for Windows' `sh.exe --version` exited with Windows status `0xc0000142` in the same sandbox. A throwaway repository outside the sandbox returned 0 for both the submodule and shell commands. The local reproduction identifies the Git shell dependency. The December 6 desktop report did not include enough output to tell whether its shell failed in the same way.

The old update path also required `agy plugin list` to report the main plugin installed before doing any work. A desktop-only installation or a failed clone could never reach the repair. With the new desktop regression running against `68bf5b0`:

```text
FAIL: test_auto_update_detects_desktop_without_agy_and_repairs_its_registration
AssertionError: 'would register the MCP server' not found
Ran 1 test in 1.172s
FAILED (failures=1)
```

### Prior art and decision

Google documents global local-plugin discovery under `~/.gemini/config/plugins/` and stdio registration under `~/.gemini/config/mcp_config.json`. The MIT-licensed Superpowers port shows a self-contained Antigravity manifest for local discovery. Git for Windows ships the submodule command as a shell script. csa already installed the native viewers through the documented local plugin directory and already had a locked, backed-up JSON merge for Claude. Reusing those paths lets setup and update install the skill and viewers from the csa package and register the absolute csa launcher without depending on Git, the Antigravity CLI, or a duplicate copy of the skill source. No third-party code was copied. [Google plugin docs](https://antigravity.google/docs/plugins/#manual-plugin-installation), [Google MCP docs](https://antigravity.google/docs/mcp/#global-and-workspace-server-configs), [Superpowers manifest](https://github.com/roundpilot/superpowers-antigravity/blob/main/plugin.json), [license](https://github.com/roundpilot/superpowers-antigravity/blob/main/LICENSE), [Git for Windows submodule script](https://github.com/git-for-windows/git/blob/main/git-submodule.sh).

### Reproduction commands

Run the following in a disposable process from an empty temporary directory `$reproRoot`, with `HOME`, `USERPROFILE`, `APPDATA`, `LOCALAPPDATA`, `TEMP`, `TMP`, and the XDG directories pointed there. Put Git for Windows and the Windows system directory on the child process's `PATH`. Set `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=NUL`, `GIT_TERMINAL_PROMPT=0`, `GCM_INTERACTIVE=never`, and `GIT_TRACE2_EVENT` to a file in that directory. Set `$agyBinary` to the absolute path to `agy.exe`.

```powershell
$clonePath = Join-Path $reproRoot direct
& $agyBinary --version
& $agyBinary plugin install https://github.com/lunati228/CLI-Subagents
& $agyBinary plugin list --json
git clone --depth 1 https://github.com/lunati228/CLI-Subagents $clonePath
git -C $clonePath submodule update --init --recursive
& 'C:/Program Files/Git/usr/bin/sh.exe' --version
```

Input was the public repository at `68bf5b04db7962af7b21de495a3f4694bbfc7a85` (`git ls-remote <url> HEAD` returned that commit). The selected command and trace output was:

```text
agy.EXE --version exit 0
1.5.26
agy.EXE plugin install https://github.com/lunati228/CLI-Subagents exit 1
Cloning plugin from https://github.com/lunati228/CLI-Subagents.git...
Error: failed to clone plugin: git submodule update failed: exit status 66, output:
agy.EXE plugin list --json exit 0
[]
start ['git', 'submodule', 'update', '--init', '--recursive']
child_exit 66
exit 66
git.exe clone --depth 1 https://github.com/lunati228/CLI-Subagents <temp>\direct exit 0
git.exe -C <temp>\direct submodule update --init --recursive exit 66
shell exit -1073741502
```

## Verification commands

From the repository root, using temporary homes and fake host CLIs:

```powershell
$env:PYTHONPATH = 'src'
foreach ($pattern in 'test_shared_context.py','test_rules.py','test_setup.py','test_antigravity_agents.py') {
    python -m unittest discover -s tests -t tests -p $pattern
}
python -m unittest discover -s tests -t tests -p 'test_antigravity.py' -k SharedSetupTests
git diff 68bf5b0..HEAD --check
```

For the wheel smoke check, put a scratch copy of the tested commit in `$reproRoot\source`, install it in a temporary venv, and point the user-profile variables and `CLI_SUBAGENTS_HOME` at temporary directories. Leave the venv off the shell's PATH when invoking its `csa.exe` by absolute path so the test catches a fallback to an unrelated installed launcher.

```powershell
python -m pip --isolated wheel --no-cache-dir --no-deps -w $reproRoot "$reproRoot\source"
python -m venv "$reproRoot\venv"
& "$reproRoot\venv\Scripts\python.exe" -m pip --isolated install --no-index --no-deps "$reproRoot\cli_subagents-0.2.66-py3-none-any.whl"
& "$reproRoot\venv\Scripts\csa.exe" setup --host antigravity --no-context --no-sandbox
& $agyBinary plugin list --json
& $agyBinary mcp list
```

The check compares each installed skill file byte for byte with the checkout, counts the four viewer files, and checks that the MCP entry contains the venv's `csa.exe` and the three expected arguments.

### Focused test output

```text
test_shared_context.py
.................
----------------------------------------------------------------------
Ran 17 tests in 0.783s

OK
test_rules.py
......................s..
----------------------------------------------------------------------
Ran 25 tests in 1.531s

OK (skipped=1)
test_setup.py
.............................$ codex plugin marketplace upgrade cli-subagents
$ codex plugin add cli-subagents@cli-subagents
................
----------------------------------------------------------------------
Ran 45 tests in 28.348s

OK
test_antigravity_agents.py
................
----------------------------------------------------------------------
Ran 16 tests in 2.197s

OK
test_antigravity.py -k SharedSetupTests
...
----------------------------------------------------------------------
Ran 3 tests in 0.294s

OK
```

106 tests ran, with one Windows symlink permission skip in `test_rules.py`. The real NTFS hard-link test ran for both hosts. The worker test verified that the other MCP server was carried into the worker and the absolute-path `cli-subagents` server was dropped. Git's diff check passed. The full CI suite is reserved for the manager.

### Wheel smoke output

The wheel built from `b90ff67` had SHA-256 `594d47aea45eaac8eacede270b44908b3b625580b4dca2299bc87a9b118207ce`.

```text
Successfully built cli-subagents
Successfully installed cli-subagents-0.2.66
  - Antigravity: registered the MCP server in <temp>\user\.gemini\config\mcp_config.json.
Wheel install verified: exact csa.exe path, 4 skill files, 4 viewers.
agy plugin list: cli-subagents-relays, 4 agents, cli-subagents skill.
NAME           TYPE   STATUS   COMMAND/URL
cli-subagents  stdio  enabled  <temp>\venv\Scripts\csa.exe mcp --host antigravity --neutral
```

## Decisions to confirm

- Normal account sync is the repair for links severed by an older csa build. New changes preserve existing links.
- The setup path writes the local plugin and the configured server. It leaves any older, separately installed Antigravity plugin directory in place.
- The Antigravity desktop UI still needs its first check after installation. CLI discovery was checked in a temporary profile.

## Codex hook parsing

Measured on the same machine on 2026-12-08 with Codex CLI 0.172.0 and Claude Code 2.1.332. Baseline `bb14943`, fix `d8ad0fa`.

Claude Code discovers `hooks/hooks.json` by default, reads its `modules` paths relative to that file, and merges any additional settings-hook files named in `.claude-plugin/plugin.json`. Codex prefers a recognized portable manifest or `.codex-plugin/plugin.json` and falls back to our `.claude-plugin/plugin.json`. Its default is also `hooks/hooks.json`, but an explicit path replaces default discovery. Codex deserializes the selected file as a strict `HooksFile`, which rejected Claude's `modules` field. [Claude manifest reference](https://code.claude.com/docs/en/plugins/manifest-reference#hooks), [Claude mod entry point](https://code.claude.com/docs/en/plugins/mods/create), [Codex manifest discovery](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/utils/plugins/src/plugin_namespace.rs#L43-L80), [Codex hook loader](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/core-plugins/src/loader.rs#L1181-L1269).

The shared manifest points to `./hooks/codex.json`, which declares an empty hook map. The plugin's lifecycle handlers are written for Claude. Claude merges the empty map with its existing default, including the status module. This uses the documented override without adding a separate plugin identity or version. [Codex plugin packaging](https://developers.openai.com/plugins/build/plugins).

### Real CLI checks

In a disposable Windows process with a scratch profile, copy `plugin.json`, `.claude-plugin/plugin.json`, and the hook JSON files from each revision to `$CODEX_HOME/plugins/cache/cli-subagents/cli-subagents/0.2.66/`. Use this scratch `config.toml`:

```toml
[features]
plugins = true
hooks = true

[plugins."cli-subagents@cli-subagents"]
enabled = true
```

Run `codex.cmd app-server --listen stdio://` from the scratch working directory. Send these JSON lines, reading the initialize result before sending the remaining lines:

```jsonl
{"id":0,"method":"initialize","params":{"clientInfo":{"name":"local-hook-smoke","version":"0"},"capabilities":{"experimentalApi":true}}}
{"method":"initialized"}
{"id":1,"method":"hooks/list","params":{"cwds":["<absolute-scratch-path>"]}}
```

`hooks/list` before and after, with the temporary path removed and the output wrapped for readability:

```text
Before: {"hooks":[],"warnings":["failed to parse plugin hooks config
  <temp>\\home\\.codex\\plugins\\cache\\cli-subagents\\cli-subagents\\0.2.66\\hooks\\hooks.json:
  unknown field `modules`, expected `description` or `hooks` at line 2 column 11"],"errors":[]}
After: {"hooks":[],"warnings":[],"errors":[]}
```

As a control, adding `"modules":[]` to the scratch copy of `hooks/codex.json` produced the same unknown-field warning for `hooks/codex.json` at line 1 column 10. That confirms Codex reads and parses the replacement file.

Run each Claude command from the repo root with a fresh empty scratch `CLAUDE_CONFIG_DIR` and redirected profile directories:

```powershell
claude.cmd plugin validate .
claude.cmd plugin test .
```

```text
claude.cmd plugin validate . exit 0
  > modules: hooks/csa-status/register.tsx
  > hooks: PreToolUse Write command "csa hook relay-write; exit 0"
  > hooks: SessionStart resume|compact command "csa hook pending"
Validation passed

claude.cmd plugin test . exit 0
 39 pass
 0 fail
Ran 39 tests across 2 files. [4.31s]
```

Validation also enumerated both async `PostToolUse` hooks and reported the existing catalog warning `ICON_MISSING`.

### Python regression checks

```powershell
$env:PYTHONPATH = 'src'
foreach ($pattern in 'test_plugin_hooks.py','test_claude_command_sandbox.py','test_relay_shells.py') {
    python -m unittest discover -s tests -t tests -p $pattern
}
```

On the baseline, the new test resolved `hooks/hooks.json` and found `modules` instead of the expected empty Codex hook config:

```text
.F
Ran 2 tests in 0.002s
FAILED (failures=1)
```

With the fix, all 35 targeted Python tests passed. The hook and relay suites ran outside the sandbox so their Git Bash fixtures could start.

```text
test_plugin_hooks.py
Ran 2 tests in 0.001s
OK
test_claude_command_sandbox.py
Ran 21 tests in 2.239s
OK
test_relay_shells.py
Ran 12 tests in 4.644s
OK
```
