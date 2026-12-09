# Verdicts: issue-2 core/cli findings vs current code (0.2.72+, HEAD a9af6aa)

Verified 2026-12-09 on a Windows 11 PC, one Investigator batch per
~10 findings (Ember free), spot-checked by the orchestrator at the cited lines.
Counts: **54 real, 3 already fixed, 2 not real, 0 unclear** (59 items:
54 findings + X-1..X-5). Grades: 0 high, 27 medium, 27 low (after re-grade; corrected 2026-12-10, recount from the table).

| id | original severity | verdict | new grade | evidence | fix size |
|---|---|---|---|---|---|
| CORE-8 | medium | real | medium | Repro: ranked=['reg','free'] at 98% reg vs 0% fallback. `accounts.py:504-510` fallback sorts before nearly_full; `limits.py:254` admission excludes ceiling. | M |
| CORE-9 | medium | real | medium | `jobs.py:383` compares resolved_cwd to `Path(path.anchor).resolve()` (original drive). Junction to another drive's root passes. Spot-checked. | S |
| CORE-10 | medium | real | medium | `runner.py:232` fallback=spec.prompt (follow-up only); `:565-566` transfer fail sets prompt=fallback, warns "with a summary" but sends none. | M |
| CORE-11 | medium | real | medium | `jobs.py:503-509` attempts searched before `_session_from_events`; `runner.py:797` events per line, session persisted only on 2s heartbeat `:806-816`. Repro returned older session. | M |
| CORE-12 | medium | real | medium | `claude.py:599` allocates uuid before Popen; `runner.py:624,670` persists it with before_start=True; `jobs.py:504-507` accepts any session_id. Repro returned phantom uuid. | S |
| CORE-13 | medium | real | low (down) | `jobs.py:556` `item.get("before_start", True)`; repro: legacy attempt with exit_code=1 → `_never_ran`=True → "nothing ran". Legacy records only. | S |
| CORE-14 | medium | real | low (down) | `jobs.py:337` queued written, `:353` runner.pid after spawn; `read_status:660` requires pid; `clean_old_jobs:890` skips active. Crash in window ⇒ queued forever. Small window. | M |
| CORE-15 | medium | real | medium | `runner.py:480-493` lease return checks only deadline; cancelled checked `:497` only when lease None. Cancel during sleep→lease→launch unchecked. | S |
| CORE-16 | medium | real | medium | `runner.py:794-795` EOF returns from _pump; `:657-661` fixed wait(30) ignores deadline/cancel. Worker closing stdout at 29s, exiting 40s escapes 30s limit. | M |
| CORE-17 | medium | real | medium | `runner.py:796-805` poll() only when stdout empty; busy descendant stdout skips it, later TIMEOUT overrides success. `_drain:834-841` backlog defeats deadline. | M |
| CORE-18 | medium | real | low (down) | `fsutil.py:563-568` POSIX kill_tree signals only original pgid; setsid descendant escapes. Windows fixed via Job Object. POSIX-only. Cross-area candidate (fsutil shared). | L |
| CORE-19 | medium | real | medium | `runner.py:267-268` lease released in finally; cooldown published later `:333-337`. Race window remains (acquire rechecks, `accounts.py:485`). | S |
| CORE-20 | medium | real | medium | `messages.py:52`, `follow.py:894` use splitlines() on JSONL; repro: U+2028 record reads back []. Spot-checked both lines. | S |
| CORE-21 | medium | real | medium | `messages.py:82,85` strips + truncates to 20,000 in `_record`; repro 20,001→20,000, indent lost. Live path truncates, stopped path passes full (`tools.py:535` vs `:540`). | S |
| CORE-22 | medium | real | low (down) | Relay agents deleted (6a495eb); main --watch flow adopts new job (`cli.py:626-635`). Legacy window flow still emits answer without --follow then follows old job (`follow.py:1452-1454,1474`). | S |
| CORE-23 | medium | real | low (down) | `follow.py:1521` failed_start always mints fresh id; reached for existing-job messages via legacy relay-file (`cli.py:570-572`). Relay-file path only now. | S |
| CORE-24 | medium | not real | - | agents/*.md gone; current skill uses --prompt-file/--text-file, no replay instruction remains. unlink persists only in legacy relay-file compat (`docs/claude-code.md:99`). | - |
| CORE-25 | medium | real | medium | `follow.py:1407` claims delivery before emitting result frames `:1414-1425`; `:1460` marks question followed before emitting `:1469-1479`. Broken pipe loses frame permanently. | M |
| CORE-26 | medium | real | medium | `cli.py:515` sync run waits timeout+960; runner deadline is created+timeout+queue (`runner.py:88`), continuation queue 2700s (`:42`). | S |
| CORE-27 | medium | real | low (down) | `follow.py:1210` catch_up calls read_lines(events,0); `:937-949` reads whole file. Runs before deadline set (`:1486-1493`). Needs huge log. | M |
| CORE-28 | medium | real | medium | `runner.py:685` reads whole stderr then [-4000:]; `jobs.py:784-788` read_text whole result then slices to max_chars. | S |
| CORE-29 | medium | real | medium | `relay_input.py:41` rejects only uid mismatch or &0o022 (writable); 0755 passes. `fsutil.py:53` existing dirs left as-is. POSIX. | S |
| CORE-30 | medium | not real | - | agents/*.md deleted in 6a495eb; current flow is MCP wait/watch (cli.py:921-923 single call). --window is legacy compat only. | - |
| CORE-31 | low | real | low | Quiet add_news shortens (cap 600, follow.py:177,1137) but finish:1400 compares news[-1] to full display_text; outbox notes at :1393-94 also displace. Repro False for 1000-char answer. | M |
| CORE-32 | low | real | low | `jobs.py:92-93` id = 1s timestamp + random hex; list_jobs:835 sorts names reversed; float created_at (`:313`) unused for sort. Same-second repro reverses order. | S |
| CORE-33 | low | real | low | `cli.py:65` --max-turns type=int accepts 0; `jobs.py:300` (spot-checked) maps 0→None; claude.py:557 omits flag when falsy. MCP minimum 1 not shared. | S |
| CORE-34 | low | real | low | `runner.py:159` sum(...) or None turns known 0.0 into None; tools.py:299 summarize drops None cost. Reprobed. | S |
| CLI-11 | medium | real | low (down) | `cli.py:754` cmd_launch subprocess.call unchecked; workers go through worker_process (fsutil.py:713) which calls batch_argument_problem. | S |
| CLI-12 | medium | real | medium | `setup.py:509` marketplace check is name-presence only; `:515` setdefault keeps a different existing source; `:517` enables PLUGIN_ID there. | S |
| CLI-13 | medium | real | low (down) | Backup half fixed (rules.py:184 O_EXCL 0o600). Replacement still loses prior mode: rules.py:175 write_private → fsutil.py:132 always 0o600 non-linked path. | S |
| CLI-14 | medium | real | medium | `sync.py:272-273` rmtree+copytree in place, no staging; repro: partial copy left, retry hits "changed in account folder" (:267-269) and never repairs. | M |
| CLI-16 | medium | real | low (down) | `sync.py:131` pops manifest entry before _remove; `:150` saves manifest despite OSError (:135-136). Repro: file remains, entry lost. | S |
| CLI-17 | medium | real | medium | `setup.py:771-773` duplicate-folder check same-runtime only; repro: same folder for claude+codex. Separate locks, shared manifest (sync.py:46). Rejection fix fits setup.py+config.py load. | M |
| CLI-20 | medium | real | medium | `mcp_server.py:60-61` returns on notifications, so cancelled ignored; thread-per-request (:160-162) keeps running, tools.py:663 claims delivery. | M |
| CLI-22 | medium | real | medium | `config.py:43-44` returns unresolved relative home; cli.py:1021 stores raw env; base.py:65,89 propagate verbatim. Repro home()='state' not absolute. | S |
| CLI-23 | medium | real | low (down) | `config.py:286-287` _opt_text lowercases; used for model/account :433-434; lookup case-sensitive :239. Repro Work→work. | S |
| CLI-24 | medium | real | medium | `config.py:428` rejects effort only for antigravity, so agy+effort loads; serializer writes antigravity (:669), reload fails. Reproduced end-to-end. | S |
| CLI-25 | medium | real | medium | `setup.py:1144-1146` syncs Claude settings whenever claude is a candidate, ignoring found; repro created settings.json under nonexistent fake primary. | S |
| CLI-26 | medium | real | low (down) | Relay/viewer installs retired (setup.py:205-206), but Antigravity plugin still installs from running package (:1098-1102) while Windows package reinstall deferred (:1070-1071). | S |
| CLI-27 | medium | real | low (down) | `setup.py:1066` renders Path(argv[0]).stem; repro shown='python -m pip'. Execution uses full argv (:1074); only displayed command wrong. | S |
| CLI-28 | medium | real | medium | `cli.py:437-448` starts every probe in one loop, no per-account try; a create_job LimitError aborts doctor, losing started results. | S |
| CLI-29 | medium | already fixed | - | `hosts.py:38-39` env branch ANTIGRAVITY_AGENT→antigravity (test_hosts.py:17) plus MCP --host antigravity (setup.py:465); viewer relays retired. Spot-checked hosts.py:38. | — |
| CLI-30 | medium | already fixed | - | `hosts.py:88-112` _project_folders walks ancestors; `:152-160` collects each folder's files. Repro: ancestor CLAUDE.md included. (project_skills still exact-only :161.) Spot-checked. | — |
| CLI-31 | medium | real | medium | `mcp_translate.py:327-329` antigravity branch reads only global config/mcp_config.json, ignores cwd (codex uses it :317); workspace .agents/mcp_config.json documented antigravity.md:45. Repro: workspace-only server → {}. | M |
| CLI-32 | medium | already fixed | - | No substring discovery remains: setup.py:261-265 writes fixed cli-subagents-relays folder; claude/codex exact id match setup.py:120-124. Spot-checked setup.py:41. | — |
| CLI-33 | medium | real | medium | _plugin_state returns installed=None when unknown (setup.py:175-184), but update_plugin :1113-1119 `if not state["installed"]` collapses None/False; run_update :1152 exits 0. | S |
| CLI-34 | medium | real | medium | pyproject.toml:2 setuptools>=68 admits pre-PEP639 versions for SPDX license/license-files (:11-12); workflows/tests.yml:21-24 never builds. | S |
| CLI-36 | low | real | low | `mcp_translate.py:559-562` (to_agy) copies url+headers, no headersHelper guard — unlike codex :512-513/opencode :613. Repro: helper server shared, no warning. | S |
| CLI-37 | low | real | low | `mcp_translate.py:84-88` exact environ.get(name); dict(os.environ) :247 loses Windows case-insensitivity. Repro ${ProgramFiles} missing. | S |
| CLI-38 | low | real | low | `cli.py:424-428` doctor prints `csa accounts login primary…` for claude/codex; cli.py:231-233 rejects name primary. Antigravity primary special-cased only. | S |
| CLI-39 | low | real | low | `cli.py:1010-1012` splits -- only if argv[:1]==["launch"]; repro --home state launch -- --model fixture → exit 2. | S |
| CLI-40 | low | real | low | `mcp_server.py:152-156` catches only JSONDecodeError; repro invalid UTF-8 → UnicodeDecodeError, serve dies, following ping never answered. | S |
| CLI-41 | low | real | low | `sync.py:101-106` (raw_items or {}).items() unchecked, unlike fallback_copies:160; repro items=["x"] → AttributeError. | S |
| CLI-42 | low | real | low | `cli.py:516-521` reads 1M chars, claims delivery, prints result+summary omitting result_truncated/result_path (jobs.py:789-790). | S |
| X-1 | extra | real | medium | `peek.py:368-379` _job_row re-scans whole events.jsonl per active job via _read_activity:206/event_rows; no offset cache as live.py:138-164 has. | M |
| X-2 | extra | real | low | `peek.py:346-349` pane_state collapses all but success/cancelled/usage_limit to failed; repro timeout/error/lost all → failed. snapshot:440 keeps real outcome. | S |
| X-3 | extra | real | low | `mcp_server.py:100,102` progress=None then def progress — pyflakes F811 redefinition. No runtime effect. | S |
| X-4 | extra | real | low | No shipped template/skill uses relay-start (grep 0 in templates/skills), but kept for pre-0.2.58 relays: docs/claude-code.md:99, live-view/README.md:121-124; --window still terminal path, hooks.json:12 installs hook, tests cover all. Removal = compat decision (L). Fix deferred to owner decision; see README. | L |
| X-5 | extra | real | low | 13 named retired pools: examples/skills/use-agents/SKILL.md:82-90,113, loop-building/SKILL.md:30,31,33 (+generic relay :32, use-agents:73). | S |

## Independent review round 1 (2026-12-10, Ember max, scratchpad review-round1-core.md)

Verdicts on the fixed branch state at 3aa12fa: no highs; M1 medium
(load-time shared-home refusal bricks every command incl. repair
path); L1-L8 low. Fixes landed on top of 3aa12fa (history not
rewritten; parallel pane-job-controls loop branched from 3aa12fa):

| id | fix commit | what |
|---|---|---|
| M1 | cdc5ff5 | load-time shared-home check warns loudly (stderr + Config.warnings, compare=False) instead of raising; registration refusal unchanged; colliding configs stay repairable via csa accounts; save→load no longer bricks (dump erosion residual: warns) |
| L1 | 494b911 | continuation fallback reads previous result via bounded _read_tail(4032) |
| L2 | 494b911 | start=False stubs stamped stub:True, exempt from 120s grace recovery |
| L4 | 029eef7 | peek streaming prunes steps only, keeps in-flight calls (parallel results preserved) |
| L5 | 029eef7 | sync sweeps stale staging siblings on adoption/unchanged paths too |
| L6 | 029eef7 | method-less frames capture/release no pending-cancel entry |
| L3 | bb7be5a | directory/git marketplace sources accepted only for this repo (guarded checkout root or own-.git origin match); fail-closed otherwise. Residual by design: origin URL is a config string (fabricated .git/config can match) |
| L7 | bb7be5a | exact would-run LINE assertion restored next to substring checks (was loosened-but-equivalent; exact passes) |
| L8 | bb7be5a | link-fixture creation failures skip instead of error (test_sync/test_core helpers) |

Each fix red-first with Reviewer pass (M1 reviewer PASS + compare=False nit fixed; L3 first attempt FAILed for installed-layout fail-open, narrowed and re-PASSed).
