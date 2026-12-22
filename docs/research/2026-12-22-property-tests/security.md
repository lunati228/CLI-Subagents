# Property tests: review gate and command sandbox

Each past fix was read as the rule it restored, and the rule is tested over generated cases. This covers
the most serious fixes only: approvals that should have been denials or reviews, sandbox grants outside the
approved folders, secrets in logs, and malformed input. The other fixes in the list were left out on purpose;
their example tests stay.

Tests: `tests/test_props_gate.py` and `tests/test_props_sandbox_policy.py`. Commands are only judged, never run,
and no sandbox starts. Every secret, name and path in them is invented.

| Property | Past fixes it covers | Seen red by |
|---|---|---|
| A dangerous command keeps its verdict in every spelling | GATE-30, M-1, M-2, L-1, 259e6ac, 9684e95 | turning off wrapper detection; turning off the pattern tiers |
| Git internals and agent settings are seen in every path form | eec1dc4, 85cfbee, GATE-9 | matching the markers only as written |
| A secret file is denied in every spelling | GATE-10, GATE-15, GATE-29, ac5cb98 | reading typographic quotes as plain text |
| A file outside the workspace is never read without review | GATE-4, GATE-6, GATE-15, GATE-16, ac5cb98, b0a6927 | reading `a,b` and `FileSystem::x` as one name |
| A read that can run a program is reviewed | GATE-2, GATE-17, 061f73d | skipping the repository settings check |
| Harmless commands stay allowed | 0d2e65b, 8e20ad2, 31e25bb, GATE-29, GATE-30 | splitting web URLs at the colon again |
| A planted secret never reaches the log | GATE-21, L-2 | matching only whole names such as `token` |
| An answer or input that isn't exactly right never approves | GATE-19, GATE-22, GATE-25, AGY-6, bfe04bc | keeping the last of two duplicate JSON keys; skipping paths that aren't text |
| Only the approved folders are writable, nothing private is readable | SBX-3, SBX-7 to SBX-10, SBX-20, SBX-22, 85cfbee, f94ccd9 | granting a `.git` file's target without checking it |
| A folder with private state is never a workspace | SBX-5, SBX-11 | dropping the folder check; dropping the identity check |
| A malformed policy or command is refused | c50872e, 8fe54e9 | building the policy without type checks |

One example test goes with them: a linked folder is not searched for hard links (GATE-20, M-B), red when
junctions are followed.

The nine gate tests also failed on the code before this change, which is how the bugs below were found. The three
sandbox properties found nothing new. Search run: 1500 cases per gate property and 250 per sandbox property
(`PROP_CASES`), all green after the fixes. Windows 11, Python 3.12, 2026-12-22.

## Bugs found and fixed

| Bug | Failing case |
|---|---|
| Typographic quotes and dashes, which PowerShell reads as ASCII ones, hid a secret file | `Get-Content` with `.env` in curly quotes was a plain read |
| `~name`, `~+` and `~-` were read as names inside the workspace | `sort ~+/../other/notes.txt` was approved |
| Quoting one plain word removed it from the pattern check | `git push "--force"`, `"cmdkey" /list` |
| Deletes were only found at the start of a statement | `sudo rm -rf /`, `{ rm -rf /; }`, `bash -c "rm -rf /"`, `Remove-Item build,/` |
| Protected folders were matched only as written | `.git//hooks`, `".git"/hooks`, `.gemini./x`, `git -C . config` |
| A file in git's index (`:0:.env`) or behind `FileSystem::` was not seen as a secret | `git show :0:.env` |
| Repository settings on the section's own line, after a byte order mark, or in `[pager]` and `gpg.program` passed | `[core] fsmonitor = x` |
| Quoted flag values, escaped JSON and other `Authorization` schemes stayed in the log | `{\"apiKey\":\"...\"}` |
| A path list with an entry that isn't text was judged by its other entries | `["README.md", ["../other/x"]]` |
| Two different files in `path` and `filePath` were judged by the first | `{"path": "README.md", "filePath": "../other/x"}` |
| A job context took any truthy `sandbox` value and unchecked home folders | `"sandbox": "false"` |
| A quoted search program lost its exemption | `"rg" shutdown README.md` went to the reviewer |
| The hard-link check walked through junctions, so one under `.claude` sent every edit to the reviewer | a junction to a folder with over 1024 files |

## Effect on real calls

2026-12-22, Windows 11, Python 3.12: every recorded gate call of 223 jobs (Antigravity and OpenCode), except file edits and
writes, judged by the fixed rules before and after the commits above. No command was run and no reviewer asked.

| | approve | review | deny |
|---|---:|---:|---:|
| before | 7,946 | 3,813 | 246 |
| after | 7,946 | 3,813 | 246 |

None of the 12,005 verdicts changed. The calls come from the test PC's own job records, so only the totals are kept here. The
method is `docs/research/2026-11-28-gate-false-positives/gate_replay.py`, with the edit and write tools skipped and the jobs split
over four processes. A run with edits included was cut off after 85 jobs (8,360 calls) and also showed no change.
