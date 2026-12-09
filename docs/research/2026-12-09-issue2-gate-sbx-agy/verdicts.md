# Verdicts: issue-2 GATE / SBX / AGY findings (against 0.2.72, a9af6aa, 2026-12-09)

Verified by five Investigator batches (Ember free, max) in scratch worktrees; spot-checked by the orchestrator (GATE-22 `reviewer.py:175`, X-1 `_write_gitconfig`, SBX-14 `launcher.py:387-389`, SBX-16 `command.py:49-51`, GATE-25 `context.py:104`, AGY-35 test) — all held.

Counts: **48 real** (31 medium, 17 low after re-grade; no highs), **1 already fixed** (AGY-35), **0 not real**, **0 unclear**.

| id | original severity | verdict | new grade | evidence | fix size |
|---|---|---|---|---|---|
| SBX-14 | medium | real | medium | `sandbox/launcher.py:387` record written before `adapter.prepare()` :389; outer finally :417-418 deletes only policy file, so prepare failure leaves stale baseline for `recover()` | S |
| SBX-15 | medium | real | low (downgraded: needs concurrent different csa versions) | `sandbox/install.py:569` verified branch runs `_cleanup()`+probe unlocked; lock only :589; `_cleanup` :442-457 deletes other versions' marked dirs | M |
| SBX-16 | medium | real | medium | `sandbox/integrations/command.py:49-51` `$LASTEXITCODE=0` before block then exit on retained code before `!$csaOk`; repro: `Write-Error ... -ErrorAction SilentlyContinue` wrapper=0 vs direct=1; handled `exit 3` then success wrapper=3 | M |
| SBX-17 | medium | real | medium | `sandbox/integrations/claude.py:148` text `sys.stdin.read()`; `cli.py:1005` reconfigures only stdout/stderr UTF-8 | S |
| SBX-18 | medium | real | medium | `sandbox/mxc.py:194` signature script never sets `[Console]::OutputEncoding`; :232 decodes UTF-8, :245 mismatch defaults `Unknown` | S |
| SBX-20 | medium | real | medium | `sandbox/policy.py:330` `enclosing_git_dir` iterates `start.parents` (excludes cwd); :572 calls it only for `roots[0]` | M |
| SBX-21 | medium | real | medium | `sandbox/integrations/claude.py:82` resume validates stored policy + `recover()`, never re-readies backend; :137 reuses stale `state["backend"]` | S |
| SBX-22 | medium | real | medium | `claude.py:127` env filtered (`command.py:13` lacks APPDATA/LOCALAPPDATA), :131 rebuilds grants losing `policy.py:366` Programs discovery; `NUGET_PACKAGES` (`command.py:16`) absent from `TOOL_VARIABLES` (`policy.py:37`) | M |
| SBX-23 | medium | real | low (downgraded: contrived preconditions) | `sandbox/install.py:167` `check_install` never compares `marker["arch"]` (written :610) | S |
| SBX-24 | low | real | low | `sandbox/install.py:573` verified branch `_report_probe` even on dry-run; `mxc.py:150` runs side-effecting `--probe` | S |
| SBX-25 | low | real | low | `sandbox/integrations/opencode.py:96` POSIX wrapper `exec`s launcher with `--parent-pid $$` = launcher's own PID | S |
| SBX-26 | low | real | low | `sandbox/taskkill.py:115` unmatched `/IM` → empty targets → `return 0`; descendant failure under `/T` ignored unless root (:135) | S |
| SBX-27 | low | real | low (Windows half already fixed :293; POSIX residual) | `sandbox/launcher.py:302` POSIX branch mkdirs quarantine dir, no cleanup on failed rename | S |
| SBX-28 | low | real | low | `sandbox/policy.py:507` `resolve_program(argv, env)` no cwd param; `fsutil.py:505` `shutil.which` uses host cwd; caller `backends/mxc.py:93` doesn't pass cwd | S |
| GATE-20 | medium | real | medium | `agy_review/paths.py:51` `REVIEW_WRITE_NAMES` lacks `agents.override.md` (host `hosts.py:139` recognizes it); `rules.py:276` checks only resolved form. Linked-doc half has no cheap exact fix | S |
| GATE-21 | medium | real | medium | `agy_review/rules.py:386` `summarize()` raw CommandLine/Url, no redaction; `hook.py:159` logs before deciding; `follow.py:909` prints | M |
| GATE-22 | medium | real | medium | `agy_review/reviewer.py:175` plain `json.loads`; duplicate keys collapse (repro: deny-then-allow `decision` → allow) | S |
| GATE-23 | medium | real | medium | `opencode_review/build.py:136` splits only on `[=:]`; attached `-pfoo` never equals `-p` in `RISKY_OPTIONS` :54 (repro ran) | M |
| GATE-24 | medium | real | medium | `agy_review/reviewer.py:224` unbounded `communicate()` after `_kill`; Windows kill `check=False` :203; POSIX `start_new_session` :196 outside plugin kill group (`opencode_review/__init__.py:334`) | M |
| GATE-25 | medium | real | medium | `agy_review/context.py:104` `write_context` never checks serialized size; reader caps `MAX_BYTES` :38/:95; OpenCode embeds deny policy (`runtimes/opencode.py:577`) | M |
| GATE-26 | medium | real | medium | `agy_review/hook.py:184-185,214,225-228` unlocked `cache_get`, reviewer runs, lock only in `cache_put` (`store.py:84-85`) | M |
| GATE-27 | medium | real | medium | `opencode_review/__init__.py:224-242` deny returns bypass record/log :247-250; `docs/opencode.md:66` promises every decision logged | S |
| GATE-28 | medium | real | medium | `agy_review/rules.py:314-315` glob expansion before broad-read check :342-345; `commands.py:497-498` caps matches, not visited dirs/time | M |
| GATE-29 | medium | real | medium | `agy_review/rules.py:309-312,324` short-name scan before Git exception `commands.py:732-733`; `paths.py:131,153-154` matches `HEAD~1` (repro: `git diff HEAD~1` → review) | M |
| GATE-30 | low | real | low | `agy_review/commands.py:134-136,240-243` `\bshutdown\b` matched anywhere unquoted, no command-position check; repro `rg shutdown README.md` → review. Note: denial only when no reviewer available (`hook.py:175-177`) | M |
| GATE-31 | low | real | low | `agy_review/install.py:44-47` rejects only space/`"`; `list2cmdline` leaves `&` bare | S |
| AGY-14 | medium | real | medium | `adapters/antigravity/launch_mcp.py:12-15` persistent secret every launch; `broker_security.py:277,321-324` hash identical across processes/restarts | M |
| AGY-15 | medium | real | medium | `broker_security.py:284-288` `os.replace` overwrites slot; :297 reads, :335 unlinks by path, no lock/identity (repro: read A → issue B → unlink deletes B) | M |
| AGY-16 | medium | real | medium | `broker_security.py:180-185` `is_symlink`+`stat`+unbounded `read_bytes` on separate opens; callers `review_gate.py:345`, `approved_exec.py:128` `resolve()` first; `approved_exec.py:139` unlinks resolved path | M |
| AGY-17 | medium | real | medium | `capabilities.py:22-23` returns `AGY_CMD` verbatim; `review_gate.py:424` `Path.resolve(strict=True)` fails for bare name → deny-all :482-483 | S |
| AGY-18 | medium | real | medium | `approved_exec.py:86,93` `shell=True` → cmd.exe on Windows; sample is PowerShell `Write-Output OK` (repro: rc=1) | M |
| AGY-19 | medium | real | medium | `agy_pty.py:131-136` any `run_conpty` exception re-runs via pipes, incl. post-launch (repro: fallback ran 2nd time) | S |
| AGY-20 | medium | real | medium | `agy_pty.py:95-97` unbounded `proc.wait()` after reader exit/failed termination | S |
| AGY-21 | medium | real | medium | `agy_pty.py:120-126`/`capabilities.py:40-45` concat before bytes-check, OSError→`(None,text)`; `model_catalog.py:86-92`, `mcp_server.py:392-393` accept `exitstatus=None` as ok (repros ran) | M |
| AGY-22 | medium | real | low (downgraded) | `agy_pty.py:23-25` greedy OSC eats across ST terminators; repro two OSC-ST around `RESULT` → `''` | S |
| AGY-23 | medium | real | medium | `review_gate.py:167-187` secret scan over all serialized args (`.key` :185) before write-target branch :215 (repro: `sorted(config.keys())` → deny) | M |
| AGY-24 | medium | real | low (downgraded) | `mcp_server.py:231-242` substring failure markers over whole answer; :597 async `failed` | S |
| AGY-25 | medium | real | low (downgraded) | `mcp_server.py:304` `enforce_bridge_settings` before `add_dirs` :307-310, mode :312-315, prompt-size :317-347 validation | S |
| AGY-26 | medium | real | low (downgraded: needs concurrent bootstrap) | `scripts/bootstrap_local.py:102,163` stale snapshot → unlocked `write_json`; `settings_guard` lock (:47,76) never imported | M |
| AGY-27 | medium | real | low (downgraded) | `settings_guard.py:120-124` temp via `write_text` default mode + `os.replace`, no mode/DACL preservation | M |
| AGY-28 | medium | real | medium | `mcp_server.py:252-267` ranks all run dirs by mtime, `rmtree` past 50, no finished check; unchecked `stat()` :264 (repro: active dir deleted) | S |
| AGY-29 | medium | real | medium | `broker_security.py:137-144` token popped, reinserted only on `None` return; `_token_lock_path` mkdir :35 / open :42 outside try → token lost (repro ran) | S |
| AGY-30 | medium | real | medium | `hook_command.py:28-37` rejects only whitespace/`"`; `bootstrap_local.py:65` only space/`"`/`()`; `agy_adapter.py:33,42` broker path unquoted (repro ran) | S |
| AGY-31 | medium | real | medium | `mcp_server.py:212-228` `upper()` indices applied to original (ß→SS); fallback caps lines not chars; :438 `output_truncated` from mode alone (repros ran) | S |
| AGY-32 | low | real | low | `scripts/bootstrap_local.py:157-161` `json.dumps` ASCII escapes = invalid TOML for non-BMP (repro ran, `tomllib` rejects) | S |
| AGY-33 | low | real | low | `mcp_server.py:312-318` checks pre-contract prompt; `agy_adapter.py:103-109` appends contract after, no recheck (12,000 → 12,850 repro) | S |
| AGY-34 | low | real | low | `mcp_server.py:722-743` smoke asks `MCP_OK` but `file_summary` mode; success = exit 0 + nonempty, no sentinel check (repro ran) | S |
| AGY-35 | low | already fixed | - | `tests/test_executor_workspace.py:19-22` patches `LOCALAPPDATA`+pool; `broker_security.py:70-72` derives lease dir from it. 2 tests OK | - |
| X-1 | extra | real | medium | `runtimes/antigravity.py:1271,1297-98` native jobs `agy --sandbox` (workspace+temp writes only, no home reads/network per `docs/gemini.md:141`); HOME=temp :580-581; `_write_git_config` :311-326 `include.path`→real `~/.gitconfig` outside sandbox roots → no identity in-sandbox. npm/playwright-cli likewise under profile, no narrow grant exists for `agy --sandbox`; csa MXC grants (`sandbox/policy.py:571`) don't apply to agy's sandbox. **Narrow fix:** copy only `[user]` name/email (maybe signing key) into temp `.gitconfig` instead of including whole file. Newly allows: in-sandbox git sees identity only — not credential helpers/URL tokens. Signing-agent use still needs bypass | M |

## Security notes: what each fix newly allows (written before fixes)

- SBX-14: nothing new; removes stale record earlier. SBX-15: nothing new; serializes installers. SBX-16: nothing new; exit codes become truthful (may fail some commands that silently "passed"). SBX-17/18: nothing new; non-ASCII names decode correctly (a previously-polarity-flipped signature result now reads signed — that is the bug fix, verified by signature itself). SBX-20: **newly allows** read grant on each workspace's own enclosing `.git` (roots[1:]); stops granting the outer repo's `.git` to nested independent checkouts (narrows). SBX-21: nothing new; refreshes backend path on resume, roots unchanged. SBX-22: **newly allows** read grants on `%LOCALAPPDATA%\Programs` tool dirs and the configured NuGet cache dir — same class as existing PATH-dir grants, discovered from host env before filtering. SBX-23: nothing new; rejects wrong-arch installs. SBX-24: nothing new; dry-run stops probing. SBX-25: nothing new; correct PID watched. SBX-26: nothing new. SBX-27: nothing new. SBX-28: nothing new.
- GATE-20: nothing new *allowed to run unsandboxed*; more writes route to reviewer. GATE-21: nothing new; logs show less. GATE-22: nothing new; duplicate-key answers become unusable verdicts (fail-closed). GATE-23: **newly sends** attached short options to review (narrows auto-approval). GATE-24: nothing new; bounded cleanup, failures become reviewer failures (fail-closed). GATE-25: **newly allows** oversized-context projects to run by moving deny-list to a separate protected file / enforcing size at launch — the deny list still applies; what changes is where it lives, not whether. GATE-26: nothing new; one reviewer decision per key. GATE-27: nothing new; denials logged. GATE-28: **newly allows** broad recursive reads to reach the reviewer decision instead of timing out (the review itself still decides). GATE-29: **newly allows** ordinary Git ancestry revisions (`HEAD~1`) past the DOS-name scan — revision operands only, filename checks preserved. GATE-30: **newly allows** search terms like `shutdown` as arguments to be approved as reads (command-position matching only). GATE-31: nothing new; rejects shell-metachar install paths at setup.
- AGY-14: **newly allows** nothing; approvals bound to per-launch identity (narrows stale-approval reuse). AGY-15: nothing new. AGY-16: nothing new; rejects symlinked/oversized requests. AGY-17: **newly allows** PATH-resolved `AGY_CMD=agy` to work in hook (same executable the launcher already runs). AGY-18: **newly allows** PowerShell text to execute as PowerShell (the shell AGY actually proposed it for); execution contract must name the shell. AGY-19/20: nothing new; no double-run, bounded waits. AGY-21: nothing new; failures become failures. AGY-22: nothing new. AGY-23: **newly allows** ordinary source writes whose *contents* contain `.key`-like text (path rules apply to target fields; secret scan stays for paths/commands — reviewer must confirm no weakening for command args). AGY-24: **newly allows** successful answers discussing errors to be reported as success (transport status decides). AGY-25: nothing new; validation before side effects. AGY-26/27: nothing new; settings writes serialized, keeps stricter permissions. AGY-28: nothing new. AGY-29: nothing new. AGY-30: nothing new; rejects/escapes metachar paths. AGY-31: nothing new. AGY-32: nothing new. AGY-33: nothing new; contract-inclusive length enforced. AGY-34: nothing new; smoke test stricter.
- X-1: **newly allows** in-sandbox git to read only the `[user]` identity copied into the temp home `.gitconfig`. Explicitly does NOT copy credential helpers, URL rewrite tokens, or other sections; does not grant home reads generally. npm/playwright-cli: no narrow fix proposed (would need workspace-local installs or reviewer-approved bypass — a bigger decision, listed under Decisions to confirm, not implemented silently).

## Decisions to confirm

1. X-1 npm/playwright-cli half: no narrow sandbox grant exists for `agy --sandbox`. Options: (a) git-identity copy only (implemented), leave npm/playwright to reviewer bypass; (b) also seed workspace-local npm/playwright installs. Recommendation: (a) now.
2. GATE-20 linked-doc half and GATE-30/GATE-29 command-position parsing are the fiddliest gate changes; if a fix attempt weakens any denial, it stops and is reported instead.
3. All 48 real findings get fixes in this loop (no highs; mediums first). AGY-14 per-launch identity propagation to AGY-spawned hook/broker is the least certain fix — if it cannot be done without redesign, it will be left with this verdict row as the record and listed open.

---

# Round 1 review (2026-12-10, two independent reviewers)

Regression found by the manager by probe and confirmed: GATE-30's positioned matching flagged none of `timeout 5 shutdown`, `if ($true) { shutdown }`, `powershell -Command shutdown`, `Start-Process shutdown` — all flagged on main. Fixed first (7dd10c9), then the rest. All round-1 findings below are closed except B6 (note-only by the reviewer) and B8 (documented remnant, by choice).

| Round-1 finding | Sev | Fix commit | State |
|---|---|---|---|
| GATE-30 positioned-matching false negatives (keywords/wrappers/launchers/interpreter args) | medium | 7dd10c9 | fixed — token scanner restarts at keywords/separators, wrapper tables, Start-Process, interpreter recursion incl. EncodedCommand and pwsh positional; test per manager probe line; `rg shutdown` win kept |
| GATE-21 redaction misses env-var forms (`$env:GITHUB_TOKEN`, `AWS_SECRET_ACCESS_KEY`, `curl -u`, `mysql -pSecret`) | medium | c2d194d | fixed — whole-identifier match via `_sensitive_param` |
| GATE-20 hardlink bypass of instruction/settings name protection | medium | c2d194d | fixed — `(st_dev, st_ino)` vs hosts `INSTRUCTION_RELPATHS` + protected names + `.git/hooks`, case-insensitive candidate resolution |
| SBX-16 wrapper: `return` exits 1 | low | 0b3f955 | fixed — preset defaults + try/finally recapture |
| GATE-29 exemption covers `git add FOO~1` | low | 7dd10c9 | fixed — exempt only log/diff/show/blame/rev-parse |
| GATE-24 POSIX kill misses reviewer descendants | low | 0b3f955 | fixed — `/proc` descendant enumeration, bottom-up TERM→KILL, bounded |
| X-1 bare `git` host-side | low | 0b3f955 | fixed — resolved once via `fsutil.find_program`, absolute path |
| B1 AGY-25 residual (settings before capability/model check) | low | 89e7467 | fixed |
| B2 AGY-23 scan escape via alias/nested fields | low | 89e7467 | fixed — recursive target-field scan |
| B3 AGY-30 set misses `'`/`()` in adapter | low | 89e7467 | fixed in adapter (stricter than src GATE-31 set, which allows `'` under cmd; divergence is by shell context) |
| B4 AGY-24 jetski single-line condition | low | 89e7467 | fixed |
| B5 AGY-21 flags trusted from exit-124 output | low | 89e7467 | fixed — exit 0 only |
| B6 AGY-20 orphan if terminate+kill both fail | low | — | note only (reviewer: acceptable residual; 124 returned, bounded wait holds) |
| B7 AGY-14 legacy `runtime-secret.txt` left on upgrade | low | 89e7467 | fixed — deleted on bootstrap `--write` |
| B8 AGY-16 `st_ino==0` identity skip | low | 89e7467 | documented remnant (`_identity_differs` comment + pinning tests); rejecting would break ino==0 filesystems, digest/HMAC still gate content |

Round-1 ship gate: re-review after these fixes is recorded in README.md.

---

# Round 2 review (2026-12-10, independent Ember reviewer vs main)

Round-1 closures held except GATE-30/GATE-20 partials below. Fixed per manager instruction: structural floor over more wrapper words.

| Round-2 finding | Sev | Fix commit | State |
|---|---|---|---|
| M-1 execution-wrapper tier loss (find -exec, fd -x, rg --pre, parallel, watch, ionice/chrt/taskset/runuser/unbuffer/systemd-run/busybox/docker/podman/at/saps/timeout /t…) | medium | c745cd9 | fixed — tier = max(positioned, main anywhere-match floor, interpreter recursion); lowering only for sure search/read argument cases |
| M-2 deny→review downgrades (bash -lc combined, wsl, docker/kubectl exec, ssh, pwsh -Command:/cmd /c:, Start-Process -Command,comma) | medium | c745cd9 | fixed by same floor (deny patterns untouched) |
| M-3 GATE-20 candidates miss `.git/config`, `.claude/settings.local.json`, home files | medium | 25eae83 | fixed — per-gitdir config, both settings files, home gitconfig/codex/claude candidates, existence-bounded |
| L-1 anchored-pattern losses (`.\dotnet.exe nuget push`, `.\yarn.exe npm publish`) | low | c745cd9 | fixed via floor |
| L-2 GATE-21 residual leaks (spaced sshpass/docker -p, setx incl quoted, JSON apiKey/password, ?apikey=) | low | 25eae83 | fixed; spaced `mysql -p` deliberately untouched (prompt form — next word is dbname, test locks it) |
| L-3 B2 scan residuals (unknown tools, prompt-nested commands, contentPath) | low | 52f9663 | fixed — recursive unknown-tool scan denies command-shaped/bare secret targets; prose routes to reviewer (documented residual: mid-sentence buried commands) |
| L-4 GATE-24 darwin descendant kill | low | 52f9663 | fixed — bounded `pgrep -P` enumeration via absolute `/usr/bin/pgrep`; reparented descendants documented residual |

Round-2 ship re-review at 52f9663: PASS/PASS.

---

# Round 3 review (2026-12-10, independent Ember reviewer vs main)

Round-2 closures held except the two mediums below. Fixed on branch `gate-fix3` (base b5cd0f9, integrate). Each fix landed with regression tests written red first (builder-reported, reviewer shadow-checked) and a fresh reviewer per unit; the commands unit took one fix round (short-option bundles), the paths/rules unit took three (walk-limit flood, reviewer cap exact-fill, mysql-family/`cmdLine` completeness). Combined check caught one landing defect (mid-file `unittest.main()` guard hiding `Round3PathsRulesTests` in script mode), fixed in 2876c65.

| Round-3 finding | Sev | Fix commit | State |
|---|---|---|---|
| M-A abbreviated git long options auto-approved (`git grep --open-files-in-pag=shutdown`, `--op=`, `--open-f=`; full spelling was blocked) | medium | af0fc1f | fixed — sure lowering only when every long option is a known-safe option spelled in full; any prefix-of-dangerous or unknown option keeps main's floor. Probe test: branch tier never below main's over the repro list |
| M-A follow-up: short-option bundles evade `-O` (`git grep -iOshutdown`, `-iO shutdown`; real git ran `echo` as pager) | medium | af0fc1f | fixed — any short bundle containing `O` before `--` keeps the floor; `git -P` global keeps tier 0 (case fix) |
| M-B hardlink candidates miss `.git/config.worktree` (+gitdir), `~/.claude.json`, `~/.config/git/config`, `~/.gemini/settings.json` | medium | cd1e918 | fixed — candidates derived from the gate's protected-path definitions (`HOME_SECRETS`, `secret_reason` git names, `AGENT_DIRS`, `REVIEW_WRITE_DIRS`); hand list deleted. Walk truncation fails toward review, so flooding a protected dir cannot approve past unseen files |
| git log sure clause ignores `--ext-diff`/`--textconv` (incl. abbreviations) | low | af0fc1f | fixed by the same spelled-in-full rule |
| path-qualified sure programs (`./rg`, `./cat`, `C:/tools/rg`) approved by basename | low | af0fc1f | fixed — any path separator in the program token drops the sure lowering |
| rg exec-option abbreviations (`--hostname-b=`, `--pre=`) | low | af0fc1f | fixed by the same rule (rg reuses the exec prefix family) |
| workspace protected dirs (`.vscode`, `.husky`, `.devcontainer`, `.opencode`) not hardlink candidates | low | cd1e918 | fixed — any file under those dirs is a candidate (bounded walk, truncation → review) |
| L-2 log leaks: `podman login -p` (flags before login, attached `-p123456`), `setx /s`/`/u`/`/d ,` forms, all-digit `mysql -p123456` incl. wrappers/backticks/`$(...)` | low | cd1e918 | fixed — mysql family is a prefix match (`mysql*`/`mariadb*` program tokens), not a name list; `ssh -p2222` stays unmasked |
| L-3 nested command dict (`{"command":{"nested":"mimikatz"}}`) and depth cutoff went to reviewer | low | cd1e918 | fixed — command-key danger propagates at any depth (incl. `cmdLine`); known-dangerous content seen before the cutoff denies. Prose residual unchanged (`please cat ~/.ssh/id_rsa` → reviewer) |
| L-4 pid enumeration past 1024 cap truncated silently; `_kill` could report success | low | cd1e918 | fixed — truncated iff a node's children were left unenumerated (pid-cap skip, leftover frontier probed by `_kill`); exact-fit trees still succeed; locked depth-cap test behavior kept |

Pre-existing, noted by reviewers, not round-3 regressions (same tier on main/b5cd0f9): quoted exec options (`git grep "--open-files-in-pag=shutdown" ...` tier 0); `docker login -p123456` attached-digit leak (digit exemption, non-mysql programs); hardlinks to home `~/.config/gh/hosts.yml` and ws `.github/workflows/ci.yml` approve.

Round-3 ship gate at 1128bd1: PASS/PASS (two fresh Ember phase reviewers re-ran the original probes; nits only, see README round-3 section).
