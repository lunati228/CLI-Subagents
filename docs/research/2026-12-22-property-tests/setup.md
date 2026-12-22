# Property tests: setup, config, sync and sharing

Scope, by the owner's decision: only the most serious kinds of past fix, that is lost settings, lost user files, text
changed outside a managed block, and secrets or untrusted servers passed on. Fixes for wording, timing, removed
features and small bugs in this area were left out on purpose, so they have no row here.

Each property was run against the code with a bug put back, on a copy of the sources, and restored. "Seen red" names
what was broken.

| Property (`tests/`) | Past fixes covered | Seen red by |
|---|---|---|
| `test_props_config_files.py::ConfigTomlProperties::test_every_setting_survives_a_save_and_a_load` (with `test_the_generator_sets_every_field`, which makes a new setting join it) | d03e00a, 39c5275, 650acef (CLI-23, CLI-24) | strings written with `json.dumps`; no byte order mark handling; reviewer model lowercased; one setting not written |
| `...::test_an_interrupted_save_leaves_the_old_or_the_new_config` | 81e8474 | no backup; file emptied before the write |
| `...::HostSettingsProperties::test_turning_csa_on_and_off_gives_the_users_settings_back` | 39c5275, 37c267d (CLI-5), d946ef1, 8f077ee | the user's hooks replaced instead of extended; no byte order mark handling |
| `...::test_an_edit_made_while_csa_merges_is_kept`, `...::test_an_interrupted_merge_leaves_the_old_or_the_new_settings` | 0709ec0 (CLI-10) | either check for a concurrent edit removed; file emptied before the write |
| `test_props_sync.py::SyncProperties::test_dying_at_every_single_step_is_repaired`, `...::test_an_interrupted_sync_loses_nothing_and_the_next_one_finishes_it` | 141b6ca (CLI-14, CLI-16), 5a13009, 9d12692, 24bea73, 0856b52 (CLI-8) | refresh in place; no adoption of a placed tree; manifest entry dropped before the removal; edited file replaced; today's code before the fixes below |
| `...::test_a_link_the_user_pointed_elsewhere_stays` | the same safety rule, for links | today's code before the fix below |
| `test_props_managed_blocks.py::ManagedBlockProperties` (4 properties: only the bytes between the markers change; repeated install and removal adds nothing; damaged markers are refused; a cut-off write keeps the old bytes) | 34df63e, 17640a3, 2c0116f (CLI-13), 4f00aba | hard link broken; old separator; marker count not checked; file emptied before the write; no backup for a hard-linked file |
| `test_props_mcp_sharing.py::SecretProperties::test_a_secret_travels_only_in_the_environment` | 67bf658 (CLI-3) | expanded variables not tracked; each of the four fixes below undone |
| `...::ApprovalProperties::test_only_servers_the_user_allows_are_shared_from_claude_code`, `...::test_a_repositorys_servers_need_the_users_trust` | 2ccdb30 (CLI-1), e321a0c (CLI-2), 18a0ce8 (CLI-7), 7a295f5 (CLI-31) | rejections ignored; Codex trust ignored; Antigravity trust ignored; own server not recognised; each fix below undone |

An interruption is a file operation that raises: once (an I/O error), or it and every later one (a crash, where no
cleanup runs either). The sync property does this for every operation of a refresh. The symlink and file-mode cases of
the block and settings properties run only where the system allows them, so not on Windows without the symlink right;
they were not seen red there.

## New bugs found

config.toml and settings:

1. A folder name with `$` or `%` changed on load: `...\%TEMP%6` came back as the temp folder, `a%%b` as `a%b`, and on
   every system a name holding a set variable was expanded. The account then used another folder. csa now writes `$$`
   (and `%%` on Windows) and reads both back.
2. `csa context` replaced a symlinked `skills.json` with a plain file. Found by reading while writing the property.

Account folder sync:

3. A shared folder next to one file of the user's own (`agents/mine.md`) had all its shared entries taken out and put
   back on every sync.
4. Where folder links are refused, the copy of a whole shared folder was deleted and made again as single files on one
   sync and as a whole folder on the next.
5. A crash between the two renames of a refresh left the old copy only under its backup name, and the next sync deleted
   it before the new copy existed. With a full disk nothing was left.
6. Removing a copied folder that failed halfway left half of it, which every later sync reported as edited and kept.
7. A link the user pointed at another folder was put back or removed.

Managed blocks:

8. Each install and removal of a block left one more blank line in the user's file.

MCP servers:

9. These secrets reached a Codex worker's command line: `-e SERVICE_TOKEN=<secret>` and other `NAME=<secret>` arguments,
   `https://<token>@host` without a user name, and a variable such as `${EXAMPLE_API_TOKEN}` expanded into a url. Such a
   server is now left out, with a warning.
10. A project server the user rejected in the project's own `.claude/settings.local.json` was shared when all project
    servers were approved elsewhere. Rejections there now count. Approvals there still don't.
11. `"enableAllProjectMcpServers": "false"` (quoted) approved every project server.
12. A plugin server turned off as `plugin:<plugin>:<server>` was still shared.
13. A DEL character in an argument produced TOML that Codex can't parse.
14. A Codex `config.toml` with a byte order mark counted as unreadable: no servers, no project trust, and the worker
    didn't start.
