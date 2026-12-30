# Read remote status from the manager

```sh
csa jobs --json --include-remote --all --session HOST_SESSION_ID
csa peek PANEL_JOB_ID --json
csa peek PANEL_JOB_ID --json --since 0
```

Omit `--session` for all sessions. The filter uses the host session or recorded manager ID, including a Codex thread. Jobs without an owner appear only in the all-sessions view. The filter groups work on a trusted machine. Anyone who can write the same CSA home can change the display.

The opt-in list adds `backend` and `read_only`. Local rows keep their IDs. A remote row has `read_only: true`, a prefixed panel ID such as `bridge-YYYYMMDD-HHMMSS-xxxxxx`, and the original `source_job_id`. Use the prefixed ID for details. Use the original launcher to check the actual outcome. The panel never authorizes or controls a worker.

| Backend | What appears |
|---|---|
| `bridge` | A local bridge manager's latest update. Detail can include a 12-digit hexadecimal thread ID. |
| `cloud`, `ssh`, `codespace` | An attempted [Cloud](codex-cloud.md) or [remote](remote-workers.md) job in the local ledger. A reservation appears as `waiting`. Collection into review appears as `done`. |

A reservation alone cannot prove execution. A lost connection, an unverified result or 120 seconds without an update makes the observation `stale`. Check the original job before starting more work. Never replay a job to refresh its display.

- `--all` includes stale and finished observations. The history limit applies separately to local jobs, bridge records and the Cloud/remote ledger. Active rows always appear.
- `remote_active` counts fresh queued, running and waiting rows by backend, runtime and account within the selection. It includes reservations. Consult the launcher's limits before starting another job. Display counts never enter admission or billing.
- Remote details expose status only. The incremental feed emits one notice per state change. Polling reads local files. It never refreshes quota, contacts a host, or reads a remote transcript.

## Publish from a local bridge manager

Use `cli_subagents.observed.publish_bridge(record)` in the manager process. Start with a new `jobs.new_job_id()` and `**observed.manager_identity()`. Keep those fields and the start time fixed. Supply `schema=1`, `job_id`, `runtime` (`claude` or `codex`), `account`, `model`, `effort`, `access` (`read` or `edit`), `started_at` and `updated_at` in Unix seconds, and `state`. Include `worker_model` only from a worker report. The optional `thread_id` takes 12 lowercase hex digits.

Publish `queued`, then `running` with a heartbeat every 30 seconds. On exit publish `done`, `failed` or `cancelled` when known, otherwise `stale`. A terminal state survives late heartbeats. Keep credentials, prompts, outcomes and files in the original workflow. Each bridge record occupies one file under `observed/bridge` in the CSA home. Keep unrelated services outside that directory.

## Why local records

The [Prometheus textfile collector](https://github.com/prometheus/node_exporter/blob/master/collector/textfile.go#L171-L224) (Apache 2.0) reads per-producer files. Its [stale metrics issue](https://github.com/prometheus/node_exporter/issues/713) explains why readers need update times. CSA uses its own [atomic JSON writer](../src/cli_subagents/fsutil.py) and checks freshness on each read. This avoids a polling service and keeps observations out of the [local job store](../src/cli_subagents/jobs.py). No external code or dependency is required.

[Offline tests](../tests/test_observed.py) exercise the local feed with fake records. Whether a worker really runs after its last update still requires evidence from its launcher.
