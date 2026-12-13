# Evidence: generic `proxy` and `on_limit` hooks

Claim: a runtime or account `proxy` reaches every worker's environment, and an `on_limit` command that exits 0 after a usage-limit attempt clears the cooldown and resumes the same job on the same account and conversation instead of ending it at the limit. Without the settings, behaviour is unchanged.

## Setup

| | |
|---|---|
| Machine | Windows 11 (64-bit), Python 3.12.10, 20-core host |
| Date | 2026-12-12 (baseline, first measurement) – 2026-12-13 (final suite, measurement rerun) |
| Before | commit `950fa41c944d8be56a6130fbde439edf26d77db1` (clean tree for the baseline suite; the new tests and the measurement script added on top for the before measurement) |
| After | Code commit: 37b2730 (rebased onto 0.2.85; originally 7d653c6, the parent of this evidence commit), applied from the builder patch on this branch (code, tests and docs; the release version bump is left to the release commit, so the changelog entry sits under Unreleased) |
| CLIs | fake ones only (`tests/fake_codex.py` and friends). Temporary `CLI_SUBAGENTS_HOME` and account homes. No real CLI ran and no quota was spent. |

Commands, from the repository root (PowerShell: `$env:PYTHONPATH="src;tests"`):

```bash
python docs/evidence/on-limit-measure.py              # limited-once job, before and after
python -m unittest -v test_on_limit_hooks             # the new tests (33)
python -m unittest test_capacity test_config_files test_core   # neighbouring suites, serial
python -m unittest test_opencode                      # OpenCode adapter, serial
python -m unittest discover -s tests -t tests         # full suite (see the sharding note)
```

## Limited-once job: before and after

`on-limit-measure.py` (kept beside this file) runs one fake-Codex job that is usage-limited until a marker file exists; the configured `on_limit` command creates the marker. Same script, same config, before and after:

```text
before: {"outcome": "usage_limit", "runner_exit_code": 1, "wall_seconds": 0.203, "attempts": 1, "on_limit_runs": 0}
after:  {"outcome": "success", "runner_exit_code": 0, "wall_seconds": 0.532, "attempts": 2, "on_limit_runs": 1} (rerun on the final code; the first after-run measured 0.64 s)
```

Before: the job ended at its usage limit and the command never ran. After: one hook run, then the same account resumed the same conversation and succeeded.

## Full suite counts

A single-process full-suite run exceeded the 1800 s command cap in this environment (about 416 tests in), so both counts come from the same sharded method: all 91 (before) / 92 (after) test modules split round-robin over 6 parallel `python -u -m unittest -v` processes, summed. The after count was re-run on the final code. Sharding changes timing.

| | Before (950fa41) | After (final code) |
|---|---|---|
| Full suite (sharded) | 1849 tests: 70 failures, 29 errors, 48 skipped; wall 474.8 s | 1882 tests: 69 failures, 28 errors, 48 skipped; wall 346.6 s (1849 + 33 new tests, no other drift; per chunk 495/359/233/258/289/248 tests) |
| New tests (`test_on_limit_hooks`, 33 tests) | red first: the module failed to import (`split_on_limit_command` did not exist), and the before measurement above ended `usage_limit` | 33 of 33 pass (the module grew 18 → 30 → 32 → 33 across the rounds; neighbours `test_capacity test_config_files test_core` 87 OK alongside, 120 combined) |

Failure sets compared with the baseline list below: the final run has 97 unique failing tests, a strict subset of the baseline's 98 — no test fails on the final code that passed at baseline. The one difference is a parallel-load timing flake that failed at baseline, passed in the final sharded run, and also passes serially:

- only before: `test_caps_exact_under_concurrency (test_admission_queue.AdmissionQueueTests.test_caps_exact_under_concurrency)`
- only after: none

Serial spot-checks after the change: `test_capacity test_config_files test_core` — 87 tests OK (9 skipped). `test_opencode` differs by environment, honestly: in this worktree (temp projects created under the repository root) it shows the same 3 failures as in the before sharded run (`test_environment_and_parent_instructions_and_mcp`, `test_unspecified_model_preserves_native_default_and_applies_effort`, `test_gate_blocks_denied_command_and_unknown_shell_writes`) — the first two because this worktree's own `AGENTS.md` is picked up as project context for those temp projects, the third because `git status` is denied in this sandbox; a reviewer run of the same module in a scratch copy passed all 46. Neither outcome touches the changed code (the failures are identical before the change in this environment).

The baseline's 98 pre-existing failures in this environment cluster around filesystem links/junctions, the Antigravity gate and sandbox launcher timeouts, and parallel-load timing; they occur identically without the change, and the final run's 97 are the same set minus the one flake named above. Names (baseline list):

- `test_a_helper_at_the_last_level_gets_nothing (test_agy_helpers.AgyHelperTests.test_a_helper_at_the_last_level_gets_nothing)`
- `test_a_last_level_agy_helper_cannot_reach_the_helper_tools (test_agy_helpers.AgyHelperTests.test_a_last_level_agy_helper_cannot_reach_the_helper_tools)`
- `test_a_new_nested_junction_cannot_move_an_item_outside_the_workspace (test_command_sandbox.LauncherTests.test_a_new_nested_junction_cannot_move_an_item_outside_the_workspace)`
- `test_a_new_protected_link_is_moved_without_touching_its_target (test_command_sandbox.LauncherTests.test_a_new_protected_link_is_moved_without_touching_its_target)`
- `test_a_user_server_with_the_same_name_is_replaced_and_never_trusted_otherwise (test_agy_helpers.AgyHelperTests.test_a_user_server_with_the_same_name_is_replaced_and_never_trusted_otherwise)`
- `test_a_worker_that_may_delegate_gets_the_helper_tools_in_its_own_home (test_agy_helpers.AgyHelperTests.test_a_worker_that_may_delegate_gets_the_helper_tools_in_its_own_home)`
- `test_an_existing_dangling_protected_link_is_left_untouched (test_command_sandbox.LauncherTests.test_an_existing_dangling_protected_link_is_left_untouched)`
- `test_antigravity_run (test_follow.FollowTests.test_antigravity_run)`
- `test_busy_slot_that_frees_while_warm_stays_on_owner (test_antigravity_transfer.CrossAccountResumeTests.test_busy_slot_that_frees_while_warm_stays_on_owner)`
- `test_busy_slot_waits_until_cache_expires_then_moves (test_antigravity_transfer.CrossAccountResumeTests.test_busy_slot_waits_until_cache_expires_then_moves)`
- `test_cancel_after_success_for_every_runtime (test_exit_codes.ExitCodeJobTests.test_cancel_after_success_for_every_runtime) (runtime='antigravity')`
- `test_caps_and_spend_caps_hold_for_helpers_of_an_agy_parent (test_agy_helpers.AgyHelperTests.test_caps_and_spend_caps_hold_for_helpers_of_an_agy_parent)`
- `test_caps_exact_under_concurrency (test_admission_queue.AdmissionQueueTests.test_caps_exact_under_concurrency)`
- `test_check_that_outlives_its_time_is_denied (test_opencode_reviewer.PluginCheckTests.test_check_that_outlives_its_time_is_denied)`
- `test_claude_servers_are_shared_and_yours_win (test_agy_gate.ParentMcpTests.test_claude_servers_are_shared_and_yours_win)`
- `test_early_auth_stop_keeps_output_already_written (test_exit_codes.ExitCodeJobTests.test_early_auth_stop_keeps_output_already_written) (scenario='early_auth')`
- `test_edit_job_cannot_modify_active_host_gate_package (test_agy_gate.GateJobTests.test_edit_job_cannot_modify_active_host_gate_package)`
- `test_edit_job_runs_sandboxed_behind_the_gate (test_agy_gate.GateJobTests.test_edit_job_runs_sandboxed_behind_the_gate)`
- `test_empty_success_with_denied_actions_is_an_error (test_agy_gate.DeniedRunTests.test_empty_success_with_denied_actions_is_an_error)`
- `test_entries_reached_through_links_are_refused (test_nested_worktrees.NestedWorktreeTests.test_entries_reached_through_links_are_refused)`
- `test_environment_and_parent_instructions_and_mcp (test_opencode.LaunchTests.test_environment_and_parent_instructions_and_mcp)`
- `test_every_failure_denies (test_opencode_reviewer.GateTests.test_every_failure_denies) (case='timeout')`
- `test_explicit_gemini_model_resumes_opus_after_both_accounts_hit_quota (test_antigravity_transfer.CrossAccountResumeTests.test_explicit_gemini_model_resumes_opus_after_both_accounts_hit_quota)`
- `test_explicit_same_model_resume_has_no_model_switch_note (test_antigravity_transfer.CrossAccountResumeTests.test_explicit_same_model_resume_has_no_model_switch_note)`
- `test_extra_account_runs_behind_the_gate_in_its_folder (test_agy_gate.GateJobTests.test_extra_account_runs_behind_the_gate_in_its_folder)`
- `test_failover_continues_the_same_conversation (test_antigravity_transfer.CrossAccountResumeTests.test_failover_continues_the_same_conversation)`
- `test_failover_off_keeps_resume_pinned_to_unavailable_owner (test_antigravity_transfer.CrossAccountResumeTests.test_failover_off_keeps_resume_pinned_to_unavailable_owner)`
- `test_failover_off_runs_unpinned_jobs_on_the_primary (test_antigravity.AntigravityJobTests.test_failover_off_runs_unpinned_jobs_on_the_primary)`
- `test_fake_agy_fails_over_to_an_account_with_pool_budget (test_quota_pools.QuotaTests.test_fake_agy_fails_over_to_an_account_with_pool_budget)`
- `test_free_owner_wins_even_with_a_cold_cache (test_antigravity_transfer.CrossAccountResumeTests.test_free_owner_wins_even_with_a_cold_cache)`
- `test_full_job_has_no_gate (test_agy_gate.GateJobTests.test_full_job_has_no_gate)`
- `test_gate_blocks_denied_command_and_unknown_shell_writes (test_opencode.ReviewTests.test_gate_blocks_denied_command_and_unknown_shell_writes)`
- `test_generated_settings_allow_reads_in_job_folders (test_agy_gate.GateJobTests.test_generated_settings_allow_reads_in_job_folders) (access='edit')`
- `test_generated_settings_allow_reads_in_job_folders (test_agy_gate.GateJobTests.test_generated_settings_allow_reads_in_job_folders) (access='full')`
- `test_generated_settings_allow_reads_in_job_folders (test_agy_gate.GateJobTests.test_generated_settings_allow_reads_in_job_folders) (access='read')`
- `test_git_in_a_worker_home_uses_your_git_identity (test_antigravity.AntigravityJobTests.test_git_in_a_worker_home_uses_your_git_identity)`
- `test_helper_tools_pass_the_gate_without_a_reviewer_and_run_one_level_down (test_agy_helpers.AgyHelperTests.test_helper_tools_pass_the_gate_without_a_reviewer_and_run_one_level_down)`
- `test_helpers_of_an_agy_parent_stay_within_its_access_and_folders (test_agy_helpers.AgyHelperTests.test_helpers_of_an_agy_parent_stay_within_its_access_and_folders)`
- `test_helpers_of_an_extra_account_worker_get_the_real_home_and_no_file_login_markers (test_agy_helpers.AgyHelperTests.test_helpers_of_an_extra_account_worker_get_the_real_home_and_no_file_login_markers)`
- `test_hook_command_runs_through_available_shells (test_claude_read.ValidatorTests.test_hook_command_runs_through_available_shells) (shell='C:\\Program Files\\Git\\bin\\bash.exe', command='Get-Content README.md')`
- `test_hook_command_runs_through_available_shells (test_claude_read.ValidatorTests.test_hook_command_runs_through_available_shells) (shell='C:\\Program Files\\Git\\bin\\bash.exe', command='git diff --output=x')`
- `test_hook_command_runs_through_the_shell (test_lifecycle.WorkerInboxTests.test_hook_command_runs_through_the_shell)`
- `test_install_keeps_own_text_byte_for_byte_and_is_idempotent (test_shared_context.SharedContextTests.test_install_keeps_own_text_byte_for_byte_and_is_idempotent)`
- `test_job_note_drops_global_lines_the_block_already_names (test_shared_context.SharedContextTests.test_job_note_drops_global_lines_the_block_already_names)`
- `test_job_note_is_empty_when_the_block_covers_everything (test_shared_context.SharedContextTests.test_job_note_is_empty_when_the_block_covers_everything)`
- `test_job_runs_on_the_signed_in_account (test_antigravity.AntigravityJobTests.test_job_runs_on_the_signed_in_account)`
- `test_killed_runner_leaves_a_continuable_codex_job (test_always_resume.ResumeTests.test_killed_runner_leaves_a_continuable_codex_job)`
- `test_late_stderr_auth_for_every_runtime (test_exit_codes.ExitCodeJobTests.test_late_stderr_auth_for_every_runtime) (runtime='antigravity')`
- `test_late_stderr_limit_for_every_runtime (test_exit_codes.ExitCodeJobTests.test_late_stderr_limit_for_every_runtime) (runtime='antigravity')`
- `test_linked_folder_in_account_is_not_written_through (test_review_fixes.SyncSafetyTests.test_linked_folder_in_account_is_not_written_through)`
- `test_linked_git_metadata_is_refused (test_nested_worktrees.NestedWorktreeTests.test_linked_git_metadata_is_refused)`
- `test_links_shared_setup_and_skips_identity_settings (test_antigravity.SharedSetupTests.test_links_shared_setup_and_skips_identity_settings)`
- `test_live_view_prints_gate_decisions (test_agy_gate.GateJobTests.test_live_view_prints_gate_decisions)`
- `test_login_prompt_for_an_extra_account_names_the_login_command (test_antigravity.AntigravityJobTests.test_login_prompt_for_an_extra_account_names_the_login_command)`
- `test_login_prompt_on_stderr_stops_the_run_early (test_antigravity.AntigravityJobTests.test_login_prompt_on_stderr_stops_the_run_early)`
- `test_model_switch_cannot_report_success_on_a_different_conversation (test_antigravity_transfer.CrossAccountResumeTests.test_model_switch_cannot_report_success_on_a_different_conversation)`
- `test_model_switch_transfer_failure_keeps_owner_and_does_not_start_fresh (test_antigravity_transfer.CrossAccountResumeTests.test_model_switch_transfer_failure_keeps_owner_and_does_not_start_fresh)`
- `test_moves_now_when_reset_is_after_a_warm_cache_expires (test_antigravity_transfer.CrossAccountResumeTests.test_moves_now_when_reset_is_after_a_warm_cache_expires)`
- `test_native_skill_links_never_claim_existing_or_replaced_paths (test_codex_context.CodexContextTests.test_native_skill_links_never_claim_existing_or_replaced_paths)`
- `test_normal_success_for_every_runtime (test_exit_codes.ExitCodeJobTests.test_normal_success_for_every_runtime) (runtime='antigravity')`
- `test_on_limit_fails_over_with_the_partial_output (test_antigravity.AntigravityJobTests.test_on_limit_fails_over_with_the_partial_output)`
- `test_on_limit_skips_an_account_without_login (test_antigravity.AntigravityJobTests.test_on_limit_skips_an_account_without_login)`
- `test_opus_uses_short_window_when_resume_omits_the_model (test_antigravity_transfer.CrossAccountResumeTests.test_opus_uses_short_window_when_resume_omits_the_model)`
- `test_override_and_account_sync_cannot_change_a_workers_mcp_config (test_antigravity.AntigravityJobTests.test_override_and_account_sync_cannot_change_a_workers_mcp_config)`
- `test_parallel_running_job_reserves_remainder_and_blocks_second_start (test_spend.SpendRunnerTests.test_parallel_running_job_reserves_remainder_and_blocks_second_start)`
- `test_parent_files_and_channel_are_allowed (test_agy_gate.GateJobTests.test_parent_files_and_channel_are_allowed)`
- `test_pinned_extra_account_runs_in_its_own_home_with_a_channel (test_antigravity.AntigravityJobTests.test_pinned_extra_account_runs_in_its_own_home_with_a_channel)`
- `test_prepare_reports_delegation_only_for_a_worker_home (test_agy_helpers.AgyHelperTests.test_prepare_reports_delegation_only_for_a_worker_home)`
- `test_print_timeout_follows_the_job_timeout (test_audit_fixes.AntigravityTests.test_print_timeout_follows_the_job_timeout)`
- `test_project_files_come_from_parent_folders_nearest_last (test_shared_context.SharedContextTests.test_project_files_come_from_parent_folders_nearest_last)`
- `test_protected_name_is_quarantined_after_job_timeout_or_cancel (test_sandbox.RunnerTests.test_protected_name_is_quarantined_after_job_timeout_or_cancel) (stop='cancel')`
- `test_quota_on_primary_without_failover_sets_no_cooldown (test_antigravity.AntigravityJobTests.test_quota_on_primary_without_failover_sets_no_cooldown)`
- `test_quota_on_the_single_account_sets_no_cooldown (test_audit_fixes.AntigravityTests.test_quota_on_the_single_account_sets_no_cooldown)`
- `test_read_access_uses_plan_mode_and_resume (test_antigravity.AntigravityJobTests.test_read_access_uses_plan_mode_and_resume)`
- `test_read_job_uses_plan_mode_and_denies_edits (test_agy_gate.GateJobTests.test_read_job_uses_plan_mode_and_denies_edits)`
- `test_rejected_model_switch_preserves_the_original_resume_point_and_model (test_antigravity_transfer.CrossAccountResumeTests.test_rejected_model_switch_preserves_the_original_resume_point_and_model)`
- `test_remove_leaves_own_text_and_other_manifest_entries (test_shared_context.SharedContextTests.test_remove_leaves_own_text_and_other_manifest_entries)`
- `test_removed_source_leaves_no_dangling_link (test_codex_context.CodexContextTests.test_removed_source_leaves_no_dangling_link)`
- `test_resume_continues_on_the_other_account_when_the_owner_has_no_room (test_antigravity_transfer.CrossAccountResumeTests.test_resume_continues_on_the_other_account_when_the_owner_has_no_room)`
- `test_review_chain_falls_back_from_haiku_and_secondary_luna_to_primary_luna (test_agy_gate.GateJobTests.test_review_chain_falls_back_from_haiku_and_secondary_luna_to_primary_luna)`
- `test_reviewer_off_and_bad_answers_deny (test_agy_gate.GateJobTests.test_reviewer_off_and_bad_answers_deny)`
- `test_rewrite_refusal_fails_over_to_a_compatible_account (test_runner_robustness.SuffixRewriteAllowanceTests.test_rewrite_refusal_fails_over_to_a_compatible_account)`
- `test_same_action_is_reviewed_once_per_job (test_agy_gate.GateJobTests.test_same_action_is_reviewed_once_per_job)`
- `test_session_transfer_never_writes_through_a_hard_link (test_audit_fixes.LinkSafetyTests.test_session_transfer_never_writes_through_a_hard_link)`
- `test_setup_installs_for_the_given_hosts_only (test_shared_context.SharedContextTests.test_setup_installs_for_the_given_hosts_only)`
- `test_setup_lock_timeout_resumes_on_the_other_account (test_antigravity_transfer.CrossAccountResumeTests.test_setup_lock_timeout_resumes_on_the_other_account)`
- `test_shared_setup_failover_and_environment (test_codex.CodexJobTests.test_shared_setup_failover_and_environment)`
- `test_stale_entry_behind_linked_folder_is_not_removed (test_review_fixes.SyncSafetyTests.test_stale_entry_behind_linked_folder_is_not_removed)`
- `test_success_then_exit_one_for_every_runtime (test_exit_codes.ExitCodeJobTests.test_success_then_exit_one_for_every_runtime) (runtime='antigravity')`
- `test_third_party_quota_cools_the_opus_pool_on_both_accounts (test_antigravity_transfer.CrossAccountResumeTests.test_third_party_quota_cools_the_opus_pool_on_both_accounts)`
- `test_timeout_after_success_for_every_runtime (test_exit_codes.ExitCodeJobTests.test_timeout_after_success_for_every_runtime) (runtime='antigravity')`
- `test_timeout_ignores_workspace_taskkill_cmd (test_opencode_reviewer.PluginCheckTests.test_timeout_ignores_workspace_taskkill_cmd)`
- `test_two_delegating_workers_on_one_account_each_get_their_own_helper_tools (test_antigravity.AntigravityJobTests.test_two_delegating_workers_on_one_account_each_get_their_own_helper_tools)`
- `test_two_workers_run_concurrently_with_two_account_slots (test_antigravity.AntigravityJobTests.test_two_workers_run_concurrently_with_two_account_slots)`
- `test_unspecified_model_preserves_native_default_and_applies_effort (test_opencode.LaunchTests.test_unspecified_model_preserves_native_default_and_applies_effort)`
- `test_user_hooks_are_kept_next_to_the_gate (test_agy_gate.GateJobTests.test_user_hooks_are_kept_next_to_the_gate)`
- `test_waits_for_a_reset_before_cache_expiry (test_antigravity_transfer.CrossAccountResumeTests.test_waits_for_a_reset_before_cache_expiry)`
- `test_without_room_for_helpers_the_worker_gets_no_helper_tools (test_agy_helpers.AgyHelperTests.test_without_room_for_helpers_the_worker_gets_no_helper_tools)`

## What the new tests cover

`tests/test_on_limit_hooks.py` (33 tests): config parse/write round-trip for runtime and account `proxy`/`on_limit`/`on_limit_timeout`/`on_limit_retries`, defaults (120 s, 3 retries), empty-means-unset and invalid-value refusals; `apply_proxy_env` merging of comma- and space-separated `NO_PROXY`/`no_proxy` entries with `localhost`, `127.0.0.1`, `::1`, and no change without a proxy; every runtime's `account_env` carrying the proxy with the account value winning, OpenCode included; the command tokenizer keeping Windows backslashes in quoted paths, `--msg="hello world"` and `--msg='hello world'` as one token, `x"y z"w` as `xy zw`, `don't` as one word, and `\"`/`\\` escapes inside double quotes; a limited-once job succeeding after exactly one hook run on the same account and conversation with the `CSA_LIMIT_*` variables set; a hook exiting 7 ending the job at `usage_limit` with the cooldown published as before; the retry cap (2 retries = 3 attempts, 2 hook runs) and its counter surviving a runner restart rebuilt from the job status; a hook timeout counting as failure and ending the hook's whole process tree (a grandchild never writes its marker); a hook spewing past the output cap (patched tiny in the test) failing at the cap with a warning, and a verbose-but-under-cap hook's last line still read correctly from the bounded tail; an unbalanced quote failing the hook, not the job; an exit-0 hook that spawns a stdout-inheriting sleeper succeeding promptly (output captured to files, exit detected on the process itself); the hook's proxy env carrying no credentials while the worker's does; no hook configured behaving as today; the dedupe helper reusing a success recorded after an attempt started; two jobs limited together on one account running the command once; and three jobs limited together where the first hook run fails — exactly two genuine runs, the failed job ending at its limit and the third resuming from the success stamp under the sliced lock wait.
