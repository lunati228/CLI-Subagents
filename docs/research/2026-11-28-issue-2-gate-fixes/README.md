# Issue #2 gate and Antigravity fixes

The Critical and High sections assign 40 findings to this branch. Counts are **40 fixed, 0 wrong, 0 already fixed, 0 not done**. The runtime IDs here cover Antigravity. The other RT findings cover Claude, Codex or OpenCode.

| ID | Status | Commit | Regression test | Cause |
|---|---|---|---|---|
| GATE-1 | fixed | `5b4e78e` | `tests/test_agy_gate.py::test_edit_job_cannot_modify_active_host_gate_package` | The gate's active Python import root was outside the worker's protected paths. |
| GATE-2 | fixed | `92038d8` | `tests/test_agy_review.py::test_git_repo_config_and_bare_repo_require_review` | Git invocations classified as read-only could still use executable repository settings. |
| GATE-3 | fixed | `92038d8` | `tests/test_agy_review.py::test_shadowed_command_in_workspace_path_entry_requires_review` | Executable lookup could resolve a trusted name to a program under workspace control. |
| GATE-4 | fixed | `83e7748` | `tests/test_agy_review.py::test_unsafe_options_go_to_review_in_read_jobs` | The operand check treated GNU find expressions as harmless after the option separator. |
| GATE-5 | fixed | `418e54b` | `tests/test_agy_review.py::test_run_command_sandbox_rules` | Read-only approval could precede the check for a request to bypass the sandbox. |
| GATE-6 | fixed | `e0560c4` | `tests/test_agy_review.py::test_resolve_sees_uncollapsed_parent_traversal` | Path normalization discarded parent traversal before resolving directory links. |
| GATE-7 | fixed | `e0560c4` | `tests/test_agy_review.py::test_windows_reparse_point_to_network_share_rejected_before_realpath` | Windows resolution could follow a remote path before authorization. |
| GATE-8 | fixed | `e0560c4` | `tests/test_agy_review.py::test_posix_inside_does_not_treat_backslash_as_separator` | POSIX containment treated backslashes in filenames as separators. |
| GATE-9 | fixed | `e34b677` | `tests/test_agy_review.py::test_relocated_gitdir_and_commondir_are_write_protected` | The write policy missed Git metadata stored outside the ordinary .git directory. |
| GATE-10 | fixed | `1800e6f`, `adb04f2` | `tests/test_agy_review.py::test_git_configuration_is_private_but_git_status_still_works` | Shared path checks omitted Git config despite the credential policy. |
| GATE-11 | fixed | `e0560c4` | `tests/test_agy_review.py::test_protected_paths_match_physical_target` | The policy compared only the spelled form of protected roots. |
| GATE-12 | fixed | `df1c2fe`, `bd1778e` | `tests/test_opencode.py::test_grep_denies_secret_and_protected_files`, `test_grep_requires_an_existing_file_for_content_search` | Folder preflight skipped protected-state checks on descendants. Folder grep now requires an explicit file. |
| GATE-13 | fixed | `df1c2fe`, `bd1778e` | `tests/test_opencode.py::test_grep_requires_an_existing_file_for_content_search` | Folder preflight could disagree with ripgrep's ignore decisions. The single-file policy removes preflight. |
| GATE-14 | fixed | `bd1778e` | `tests/test_opencode.py::test_grep_requires_an_existing_file_for_content_search` | OpenCode's folder search traversed a fresh file set after preparation. |
| GATE-15 | fixed | `83e7748` | `tests/test_agy_review.py::test_powershell_provider_paths_are_checked_by_their_target` | PowerShell provider checks missed later members of a path list. |
| GATE-16 | fixed | `92038d8` | `tests/test_agy_review.py::test_git_chained_dash_c_and_enclosing_repo_require_review` | The command check could evaluate paths outside the effective repository root. |
| GATE-17 | fixed | `83e7748` | `tests/test_agy_review.py::test_rg_double_dash_or_pattern_files_is_not_filename_listing` | Text supplied as a search pattern could be classified as a filename-only flag. |
| GATE-18 | fixed | `c9af27e` | `tests/test_agy_review.py::test_cache_does_not_reuse_approval_when_resolved_target_changes` | The cache key omitted the current resolved file target. |
| GATE-19 | fixed | `c9af27e` | `tests/test_agy_review.py::test_nonzero_exit_and_late_codex_failure_fail_closed` | A process failure could arrive after the reviewer had printed a candidate verdict. |
| AGY-1 | fixed | `1bfea92` | `adapters/antigravity/tests/test_review_gate.py::test_denies_write_to_active_adapter_even_inside_project_root`, `test_denies_write_to_active_python_runtime` | The adapter and Python runtime could fall inside writable workspace roots. |
| AGY-2 | fixed | `a91ee4c` | `adapters/antigravity/tests/test_reviewer_client.py::test_rejects_oversized_action_or_objective_instead_of_truncating` | The broker could sign full arguments after giving a reviewer a truncated request. |
| AGY-3 | fixed | `a91ee4c` | `adapters/antigravity/tests/test_review_gate.py::test_broker_request_rejects_bypass_sandbox_and_passes_timeout` | Broker preparation discarded execution options from the tool call. |
| AGY-4 | fixed | `e686dcc` | `adapters/antigravity/tests/test_broker_security.py::test_rejects_relative_and_network_cwd_and_signs_resolved_cwd` | The approval signature did not bind the canonical working directory. |
| AGY-5 | fixed | `a91ee4c` | `adapters/antigravity/tests/test_review_gate.py::test_broad_content_reads_require_review` | Directory-wide content searches could return protected file contents. |
| AGY-6 | fixed | `a91ee4c` | `adapters/antigravity/tests/test_review_gate.py::test_denies_extended_secret_and_host_config_paths` | Direct file checks missed common credential and host configuration paths. |
| AGY-7 | fixed | `a91ee4c` | `adapters/antigravity/tests/test_review_gate.py::test_denies_windows_network_and_device_paths_before_resolve` | The gate could resolve Windows network or device paths before refusing them. |
| AGY-8 | fixed | `e686dcc` | `adapters/antigravity/tests/test_broker_security.py::test_approved_exec_sanitized_env_allowlist_and_absolute_taskkill` | Timeout cleanup resolved a bare executable name through the worker's lookup path. |
| AGY-9 | fixed | `e686dcc` | `adapters/antigravity/tests/test_broker_security.py::test_approved_exec_sanitized_env_allowlist_and_absolute_taskkill` | The broker passed its environment through to approved programs. |
| AGY-10 | fixed | `6e828b7` | `adapters/antigravity/tests/test_bootstrap_local.py::test_bootstrap_applies_private_acl_before_writing_secrets` | Bootstrap wrote secrets before applying a private Windows ACL. |
| AGY-11 | fixed | `6e828b7` | `adapters/antigravity/tests/test_bootstrap_local.py::test_bootstrap_rejects_drive_root_profile_and_credential_dirs` | Bootstrap and the server disagreed on eligible workspace roots. |
| AGY-12 | fixed | `6e828b7` | `adapters/antigravity/tests/test_bootstrap_local.py::test_single_workspace_env_preserves_semicolons` | A list delimiter split one Windows workspace into multiple paths. |
| AGY-13 | fixed | `fdb994b` | `adapters/antigravity/tests/test_agy_adapter.py::test_live_capability_probe_uses_plan_mode_and_deny_all_hook_workspace` | Live probes started without the bridge's tool restrictions. |
| RT-2 | fixed | `8b33d94` | `tests/test_agy_gate.py::test_rt2_linked_gemini_ancestor_aborts_prepare` | Setup could write through linked ancestors into another profile. |
| RT-3 | fixed | `682fddf` | `tests/test_agy_gate.py::test_managed_job_requires_a_working_gate`, `test_primary_with_a_file_login_keeps_the_real_home` | Managed launch accepted missing hooks and tied the edit sandbox to hook availability. |
| RT-4 | fixed | `71bde95` | `tests/test_antigravity.py::test_worker_keeps_exclusive_access_to_its_mcp_config` | Setup released the lock before the worker was done with its account-wide MCP config. |
| RT-9 | fixed | `8b33d94` | `tests/test_agy_gate.py::test_rt9_user_csa_parent_server_stripped_and_untrusted_when_channel_off` | The gate trusted the parent server name before confirming csa had installed it. |
| RT-11 | fixed | `8b33d94`, `73dd1f2` | `tests/test_agy_gate.py::test_rt11_reviewer_home_fails_when_generated_config_cannot_be_written` | A reviewer could start after a mandatory hook or MCP config write failed. |
| RT-12 | fixed | `8b33d94` | `tests/test_agy_gate.py::test_rt12_legacy_google_accounts_json_does_not_disable_primary_managed_home` | Legacy profile metadata looked like an active file-backed primary login. |
| RT-13 | fixed | `8e33d1a` | `tests/test_opencode_reviewer.py::test_named_agy_reviewer_uses_its_selected_login_mode` | A named reviewer inherited the caller's login selector despite using its own home. |
| RT-14 | fixed | `8b33d94` | `tests/test_agy_gate.py::test_rt14_identity_config_is_copied_not_hardlinked_and_removed_when_enable_adc_added` | A shared config could survive after it began selecting the primary account's identity. |

See the [redesign evidence](../2026-11-28-gate-redesign/README.md#issue-2-replay-and-haiku-eval) for the updated replay and evaluation.
