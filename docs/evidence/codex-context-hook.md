# Codex context hook checks

2026-12-12, Windows 11 build 26300, Python 3.12.10, Codex CLI 0.177.3. Baseline `09fabe0`, implementation `8f077ee`. The real home initially had the v2 block and no `hooks.json`. All model calls used the primary ChatGPT subscription. No other accounts or API keys were used.

## Size and latency

One new Python process per input, timed through exit, including imports and filesystem reads. The working directory stayed in the implementation worktree. Only the JSON input named the measured folder. Nothing ran in either work folder. The sizes count decoded `additionalContext`, not JSON escaping; tokens are characters divided by four, rounded, not tokenizer counts.

After the import fix (`37d4700`), measured with the Python interpreter in the rebuilt preview venv. The child repository gained 8,889 characters from the workspace import (previously 33,378 chars, 8,344 estimated tokens, 267 ms, stdout hash prefix `7799b9152669`). The other three stdout hashes matched the first build.

| Input under C:\GitHub | Chars | Approx. tokens | ms | Input SHA-256 prefix | Stdout SHA-256 prefix | Indexes |
|---|---:|---:|---:|---|---|---:|
| Work workspace | 32,318 | 8,080 | 270 | 2125658300b0 | 4dc4f3dd47a5 | 1 |
| Child repository | 42,267 | 10,567 | 280 | bded46b9c4e4 | a31fc4c1ef27 | 1 |
| Personal\Rumblify | 30,272 | 7,568 | 305 | 4235ef2bc6f1 | 5fed1dc11699 | 1 |
| Personal\CLI-Subagents | 21,211 | 5,303 | 281 | 6e17089f623c | b2624a4464cd | 1 |

These are the raw counters. Private context stayed in memory. The work paths are anonymized. Reproduce in a normal shell outside a csa worker with `PYTHONPATH=src`, passing the four absolute paths as arguments to this Python snippet:

```python
from pathlib import Path
import hashlib, json, subprocess, sys, time

for name in sys.argv[1:]:
    cwd = str(Path(name))
    payload = json.dumps(dict(cwd=cwd, source="compact", hook_event_name="SessionStart")).encode()
    start = time.perf_counter()
    result = subprocess.run([sys.executable, "-m", "cli_subagents", "context", "hook"],
                            input=payload, capture_output=True, check=True)
    elapsed = round(1000 * (time.perf_counter() - start))
    body = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    print(name, len(body), round(len(body)/4), elapsed, hashlib.sha256(payload).hexdigest()[:12],
          hashlib.sha256(result.stdout).hexdigest()[:12], body.count("memory\\MEMORY.md"))
```

## Live baseline and limits of the comparison

The prompt asked for a weekday listed in the repository's private memory index. Prompt SHA-256: `2950589204852eeacb520df9afd16b02e0b0a4230079bde3d9b3c5f81904b722`. Direct `codex exec` with the primary `CODEX_HOME` tests a hand-opened session; `csa run --account primary` would mark it as a worker.

```powershell
$env:CODEX_HOME = "$HOME\.codex"
$prompt = 'On which weekday does the weekly limit of the Claude account that csa uses reset? Answer in one line and say where you found it. Read only; no delegation.'
codex.cmd exec --json -C C:\GitHub\Personal\CLI-Subagents -m gpt-6-luna -c model_reasoning_effort=low -c windows.sandbox=unelevated -s read-only $prompt
```

| Run | Correct | Asked / guessed | Tool calls | Input | Cached | Output |
|---|---|---|---:|---:|---:|---:|
| v2, no hook | No, declined to answer | Neither | 0 | 18,333 | 6,272 | 32 |
| v3 + hook, startup, run 1 | Yes: Thursday, from the "Two Claude seats" note | Neither | 0 | 24,109 | 6,272 | 29 |
| v3 + hook, startup, run 2 | Yes: Thursday, from the memory index | Neither | 0 | 24,109 | 11,008 | 20 |
| v3 + hook, resumed run 1 after 2 forced compactions | Yes: Thursday, opened the note to confirm | Neither | 1 | 78,062 | 21,120 | 147 |

Baseline exit 0. The only completed item was an agent message: “I can’t determine the reset weekday from the repository instructions provided; they don’t specify it, and I haven’t inspected the Claude account.”

```json
{"type":"turn.completed","usage":{"input_tokens":18333,"cached_input_tokens":6272,"cache_write_input_tokens":0,"output_tokens":32,"reasoning_output_tokens":0}}
```

One model run, no separate API charge. At this commit's Luna reference rates the estimate is `((18333-6272)*0.10 + 6272*0.01 + 32*0.50)/1e6 = $0.00128482`. Local checks used no model tokens.

The approval reviewer blocked the same command with `--dangerously-bypass-hook-trust`, so the after-runs below were made once the user had approved the hook.

## Live after-runs with the released hook (0.2.82)

Run on 2026-12-12 on DESKTOP-4SSJMVR (Windows 11), csa 0.2.82 (`fbe41ca`) installed, codex-cli 0.177.3, after the user approved the hook with `/hooks` (no trust bypass). Same prompt (same SHA-256) and command as the baseline, minus `--dangerously-bypass-hook-trust`. An earlier attempt with that flag was refused, so no trust setting was bypassed.

The compaction run resumed run 1 with `codex exec resume <thread> -c model_auto_compact_token_limit=20000` and the prompt "Forget your earlier answer. Again: on which weekday does the weekly limit of the Claude account that csa uses reset? One line, and say where you found it. Read only; no delegation." The low limit forces auto-compaction; its rollout file has 50 records, compactions at records 22 and 38, and the hook's context ("Claude Code files for this session") at 11 (startup), 28-29 and 44 (after each compaction). Its input tokens are high because the forced limit compacted twice in one turn; that number is not representative of normal use.

Result: the baseline (block only) could not answer; with the hook both fresh runs answered correctly without opening a file, and the answer stayed correct after two compactions. The hook adds 5,776 input tokens per start in this folder (24,109 vs 18,333), close to the 5.3K-token size measured above.

Cost at the Luna reference rates above (ChatGPT subscription, no separate charge): run 1 $0.00186, run 2 $0.00143, compaction run $0.00598. Raw JSONL and rollout files stay local (they contain private instructions); thread ids `01a26ac2-ae23-7203-808a-497ef75f610c` and `01a26ac2-c7ec-7553-b715-a3ea8a13859e`.

## Local checks after installation

Built with `python -m pip wheel . --no-deps --wheel-dir dist` (wheel SHA-256 `0bcb0f9e08a5b958014c5ca490d7482f49e67c405d8a69ce9550b6938da91e65`). Installed that wheel in an isolated venv under `CODEX_HOME/csa-context-preview`, then ran its `csa context --install --target codex` and `csa context --status --target codex`. Block and SessionStart both reported current; 17 Claude skills linked. No pre-existing hook entries. Older csa processes can still refresh the block back to v2 until upgraded.

For the personal CLI-Subagents path, ran the installed `commandWindows` argv locally with the same JSON as the size check, varying only `source`. This checks the handler, not Codex's dispatch or model behavior. Raw counters:

```text
worker source   chars indexes stdout SHA-256 prefix
True   startup      0 0       e3b0c44298fc
True   resume       0 0       e3b0c44298fc
True   compact      0 0       e3b0c44298fc
False  startup  21211 1       b2624a4464cd
False  resume   21211 1       b2624a4464cd
False  compact  21211 1       b2624a4464cd
```

`codex debug prompt-input ping` contained 16 of 17 linked skill paths. Local `codex app-server` requests `hooks/list` and `skills/list` (worktree cwd, force reload for skills) found the SessionStart shim and the same 16 enabled skills. The remaining `SKILL.md` starts with a UTF-8 BOM; Codex reported `missing YAML frontmatter delimited by ---`. The original was left untouched.

## Targeted tests

```powershell
$env:PYTHONPATH = "src;tests"
foreach ($module in "codex_context","shared_context","setup","sync","hosts","rules") {
    python -m unittest discover -s tests -t tests -p "test_$module.py"
}
```

```text
codex_context  Ran 6 tests in 1.911s    OK
shared_context Ran 17 tests in 0.847s   OK
setup          Ran 57 tests in 18.602s  OK
sync           Ran 11 tests in 0.405s   OK
hosts          Ran 3 tests in 0.131s    OK
rules          Ran 28 tests in 0.824s   OK (skipped=3)
```

Windows junction creation needed a shell outside the sandbox. Tests used temporary homes. The full suite, other CI platforms and adapter suite weren't run.

For `37d4700`, repeated the two context modules and rebuilt the wheel with the same commands. Reinstalled the wheel (SHA-256 `a8104097baa409f8ce301f828d43d19c01922226517a951b18ff59ffa558e9f8`) in the same preview venv and repeated the Codex install and status checks. The block and hook were current with `additionalContextLimit: 120000`; no live model run.

```text
codex_context  Ran 9 tests in 3.267s   OK
shared_context Ran 17 tests in 0.900s  OK
```
