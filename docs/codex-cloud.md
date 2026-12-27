# Codex Cloud for a local manager

Run locally by default. A batch is one list of independent tasks for one saved environment, repository and commit. Choose it for the current request. Never preapprove future work or create standing permission by project. Use `csa cloud` with CSA 0.2.105 or later. The examples below use `csa-cloud`, the separate Windows launcher for installations where the main CSA must stay on an older version. Replace it with `csa cloud` on a standard installation.

## Requirements

Submission uses the signed Windows x64 executable from [OpenAI's 0.180.0 package](https://registry.npmjs.org/@openai%2fcodex/0.180.0-win32-x64). The CLI checks its [pinned digest](research/codex-cloud/README.md) at `cloud/bin/0.180.0/codex.exe` under the CSA home. Use a separate copy. Keep the primary Codex installation in place. The normal installer does not fetch this executable.

## Choose the launcher

- Claude managing a Codex job, or Codex targeting a verified different subscription, can use `csa-cloud start`. Same-account dispatch through CSA is refused for both single jobs and batches. If the login folders differ, CSA compares ChatGPT user IDs via the official local app-server. Unknown identity stops the start.
- Codex on its own account runs the official Codex CLI directly. The desktop sidebar thread tool in the tested version offers local and worktree targets. `spawn_agent` does not select a hosted environment. Use the direct procedure below.
- All paths need the same owner approval, quota checks and local verification. A direct CLI invocation runs outside CSA's scheduler. Check available capacity yourself and include all active workers. Never use it to bypass a limit or a denied action.

## Prepare once

1. Confirm the owner permits the scope, repository (or none) and saved environment. Check the environment ID, repository permissions and subscription allowance in Codex desktop. Keep personal connections, secrets, write access and unrelated repos out. Never upload local files, push a branch or grant access to prepare a task.
2. Keep jobs requiring local hooks, enforceable read-only access or PC resources local. Cloud uses a separate Linux VM. A Claude manager can submit from a shell. A Codex desktop manager on the same subscription needs to collect. A Codex session cannot start a CSA worker on its own seat.
3. Put one or more briefs in a local JSON file. Use a string for a report or name exact files for edits. Choose separate files for each worker. The manager writes this list for the owner to approve.

```json
{
  "env": "asenvcfg_EXAMPLE",
  "repo": "OWNER/REPOSITORY",
  "cwd": "CHECKOUT",
  "tasks": [
    "Review input parsing against the committed examples. Report mismatches.",
    {"task": "Fix the documented timeout and add a test.", "paths": ["src/timer.py", "tests/test_timer.py"]}
  ]
}
```

With no checkout use `"repo": "none"`, omit `cwd` and give report tasks only. The default account is primary. A different eligible subscription can be named in the JSON with `account`. Astra High and the configured limits still apply. Preview locally, review the outgoing text and obtain one explicit approval covering the list. A changed scope requires a new preview and approval.

```text
csa-cloud batch tasks.json
```

For Claude or a verified different account, launch the approved batch with the ID from the preview.

```text
csa-cloud start BATCH_ID --approval "OWNER'S EXACT CLOUD APPROVAL"
csa-cloud status BATCH_ID
csa-cloud pending
```

Repository tasks require a saved environment with the exact clean checkout. The default empty environment supports reports only. A GitHub connector read does not supply a checkout. The [collector](../src/cli_subagents/cloud.py) rejects MCP tool calls, nested delegation and model reroutes.

The batch ID binds the full preview. Approval text stays local. The manager must check the quote against the conversation. Run start in the background. Exit 3 means inspect the records. The scheduler shares local CSA slots and runs additional tasks as capacity frees. Upgrade all local launchers to 0.2.105 for disconnected Cloud reservations to be recognized across clients. If a limit blocked tasks, repeating the approved start within 24 hours skips all previously attempted jobs. Never retry a disconnected job or automatically switch accounts. Use desktop to interrupt a running worker.

## Direct native dispatch from Codex

Use the approved preview's exact `outgoing` text on stdin. From an empty folder outside Git, use the signed Codex 0.180.0 binary named above or a compatible later CLI. In a separate process use only the selected ChatGPT login with no API key or provider overrides. Keep the emitted thread ID and job ID together. Run once per approved task within the available capacity.

```text
codex exec --cloud --env ENV_ID --ignore-user-config --skip-git-repo-check --json -m gpt-6.3-astra --effort high -
```

The native CLI submits one turn. It does not import patches, schedule a CSA batch, or recover an interrupted stream. Never use a resume prompt just to check the status. Keep a direct task out of `csa-cloud start`. Once it is terminal, use the receipt procedure below with `--native-thread THREAD_UUID --approval "ORIGINAL CLOUD APPROVAL"`. For a single preview outside a batch also supply `--confirm DIGEST`. This links the existing turn to the local review record without a launch.

## Collect in Codex desktop

Use `status BATCH_ID` for job and thread IDs. The trusted manager reads the actual turn, including every page of tool output. Never accept a receipt provided by a worker. For a batch, run this in the Codex desktop JavaScript tool with its thread IDs. Use a private workspace outside any repository. Only the local receipt goes into `work/`.

```javascript
const readAll = async (id,limit=100)=>{
 if(!/^[a-f0-9-]{36}$/.test(id))throw Error('Missing thread ID')
 const read=async q=>JSON.parse((await tools.mcp__codex_app__read_thread({threadId:id,includeOutputs:true,maxOutputCharsPerItem:20000,itemLimit:limit,...q})).content[0].text)
 const receipt=await read({includeTurns:true,turnLimit:2})
 if(receipt.thread.id!==id||receipt.thread.status.type!=='idle'||receipt.turns.length>1||receipt.page.hasMore)throw Error('Incomplete or active thread')
 if(!receipt.turns.length)return receipt
 const t=receipt.turns[0],seen=new Set()
 while(t.nextItemCursor){
   if(seen.has(t.nextItemCursor))throw Error('Repeated page')
   seen.add(t.nextItemCursor)
   const p=await read({itemCursor:t.nextItemCursor})
   if(p.threadId!==id||p.turnId!==t.id)throw Error('Wrong page')
   t.items=p.items.concat(t.items)
   t.nextItemCursor=p.nextItemCursor
 }
 for(const i of t.items)if(i.type==='reasoning')Object.keys(i).forEach(k=>{if(k!=='type')delete i[k]})
 return receipt
}
for (const id of ["THREAD_UUID"]) {
  const receipt = await readAll(id)
  const file = "work/cloud-" + id + ".json"
  const body = JSON.stringify(receipt).replace(/[\u2028\u2029]/g, c => "\\u" + c.charCodeAt(0).toString(16))
  text(await tools.apply_patch("*** Begin Patch\n*** Add File: " + file + "\n+" + body + "\n*** End Patch"))
}
```

Run `csa-cloud collect JOB_ID --receipt RECEIPT_FILE` for each job. CSA verifies the job, model, effort, base, allowed files, patch length and digest and replays the result in an isolated Git index. Receipts rely on a trusted local manager. No private API is involved.

If pages are missing, fetch the same record again. For a truncated chunk, an authorized manager with existing access to the VM may retrieve the original `/tmp/JOB_ID.patch` and pass `--patch FILE` with the complete receipt and manifest. Otherwise keep the result unresolved. A missing effort, wrong model, missing manifest or corrupt patch cannot pass. For a confirmed terminal rejection, append `--discard "reason"`. An empty thread must match the captured thread ID. No turn is resubmitted by collecting or discarding.

## Review here

`review` means a candidate is available. Inspect `result.md`, `status.json` and any `review.patch`. Verify its recorded SHA-256. In an authorized separate clean worktree on the exact base, run `git apply --check --index --binary PATCH` before applying. Compare `git write-tree` to the recorded result tree. Only the local manager combines changes, runs the required checks and handles landing through the usual guards.
