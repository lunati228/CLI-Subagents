# Codex Cloud for a local manager

Run locally by default. A batch is one list of independent tasks for one approved environment, repository and commit. Choose it for the current request. Never preapprove future work or create standing permission by project. Use `csa cloud` with CSA 0.2.108 or later. The examples below use `csa-cloud`, the separate Windows launcher for installations where the main CSA must stay on an older version. Replace it with `csa cloud` on a standard installation.

## Requirements

Submission uses the signed Windows x64 executable from [OpenAI's 0.180.0 package](https://registry.npmjs.org/@openai%2fcodex/0.180.0-win32-x64). The CLI checks its [pinned digest](research/codex-cloud/README.md) at `cloud/bin/0.180.0/codex.exe` under the CSA home. Use a separate copy. Keep the primary Codex installation in place. The normal installer does not fetch this executable.

## Choose the launcher

- Claude managing a Codex job, or Codex targeting a verified different subscription, can use `csa-cloud start`. Same-account dispatch through CSA is refused for both single jobs and batches. If the login folders differ, CSA compares ChatGPT user IDs via the official local app-server. Unknown identity stops the start.
- Codex on its own account runs the official Codex CLI directly. The desktop sidebar thread tool in the tested version offers local and worktree targets. `spawn_agent` does not select a hosted environment. Use the direct procedure below.
- All paths need the same owner approval, quota checks and local verification. Reserve capacity for each direct launch. Also count any workers running outside CSA. Never use it to bypass a limit or a denied action.

## Choose the environment

1. Confirm the owner explicitly approves Cloud, the scope, account, environment, repository or none, branch and edit paths. Keep the exact quote local. It must include the word `Cloud` and at least three words. Check it against the conversation. A generic go-ahead fails. A changed scope requires fresh approval.
2. Prefer the [default environment](https://learn.chatgpt.com/docs/environments/cloud-environments) with an existing GitHub connection. Each worker clones only the named published branch. A local-only base stays local. Never publish a branch, send local files, grant access, change a login or retry a locked environment draft to unblock a worker. No browser session is required for this route.
3. Check subscription capacity and export the complete environment list from Codex desktop into a private workspace outside any repository. Use the same login for the desktop and target CLI. Refresh after 15 minutes. Keep this file local.

```javascript
const read = response => JSON.parse(response.content[0].text)
const {accountId} = read(await tools.mcp__codex_app__get_usage_limits({}))
let cursor, environments = []
do {
  const page = read(await tools.mcp__codex_app__list_cloud_environments({cursor}))
  environments.push(...page.environments)
  cursor = page.nextCursor
} while (cursor)
const body = JSON.stringify({accountId, environments, capturedAt:Date.now()/1000, nextCursor:null})
await tools.apply_patch("*** Begin Patch\n*** Add File: work/env-list.json\n+" + body + "\n*** End Patch")
```

Use the exact ID returned. Keep any workspace prefix. Only identical empty default entries can repeat. The environment must be ready and runnable. For a saved checkout without `branch`, verify the origin and commit are already checked out. Include `github` in the local catalog with the approved repository's numeric `id` and `full_name` from `gh api --hostname github.com repos/OWNER/REPOSITORY --jq '{id,full_name}'` on an existing authorized login. CSA requires that one mount. No-repository reports require zero mounts. A matching workspace and a local preview cannot prove the service will accept a saved ID.

## Prepare a batch or one job

The manager creates the list. Use separate files per worker. Omit paths for reports.

```json
{
  "env": "asenvcfg_base",
  "repo": "OWNER/REPOSITORY",
  "branch": "dev/sample",
  "cwd": "CLEAN_CHECKOUT",
  "tasks": [
    "Review input parsing against the committed examples. Report mismatches.",
    {"task": "Fix the documented timeout and add a test.", "paths": ["src/timer.py", "tests/test_timer.py"]}
  ]
}
```

```text
csa-cloud batch tasks.json --catalog work/env-list.json
csa-cloud prepare --env asenvcfg_base --repo OWNER/REPOSITORY --branch dev/sample --cwd CLEAN_CHECKOUT --catalog work/env-list.json --task "Review input parsing"
csa-cloud show JOB_ID --confirm JOB_DIGEST
```

Review each outgoing prompt. `show` reconstructs it and checks the original digest. Never send the plan JSON or the approval to the worker. Before dispatch CSA checks a clean checkout, the exact origin tracking branch and GitHub's published tip. The worker must run the printed first command unchanged. It checks origin, branch, commit, tree, clean status and tracked rule files in the edit scopes. Read the receipt to confirm the worker followed applicable instructions. Keep work that needs enforceable read-only permissions, personal skills, local hooks or Windows resources on the PC.

For public research use `--env asenvcfg_base --repo none --public-research` with the catalog, or set `"public_research": true` on a no-repository batch. Send only public information. Collection accepts only documented search, open, find and click calls through `codex_apps` tool `search_service.web_run`. Review the actual queries and sources locally. These are receipt checks. They cannot prevent a worker from making a call. `audit-search JOB_ID --receipt FILE` checks an older bound public report without changing its outcome or running it again.

## Direct native dispatch from Codex

For the same primary login, reserve one job at a time just before launching it. Supply the batch ID for a batch member or its digest for a single job. Reservation verifies the subscription, workspace, policy and available slots. It records a pending job without starting Codex. Never repeat a reservation or launch on uncertain delivery.

```text
csa-cloud reserve JOB_ID --confirm BATCH_ID_OR_SINGLE_DIGEST --catalog work/env-list.json --approval "OWNER'S EXACT CLOUD APPROVAL"
```

From an empty directory outside Git, use the returned signed `binary`, exact `env` and UTF-8 `outgoing` string as stdin. Use the selected ChatGPT login without API keys or provider overrides. Write raw stdout directly to the returned `events_file` and keep stderr separate. Never edit or combine logs. An empty idle thread can be discarded only when its ID matches a unique recorded start and no turn was previously observed. Without evidence of what happened, leave the reservation pending.

```text
codex exec --cloud --env ENV_ID --ignore-user-config --skip-git-repo-check --json -m gpt-6.3-astra --effort high -
```

In PowerShell 7.4 or later, keep the reservation JSON in `$p` and use native stdout redirection. Check the reservation succeeded before continuing. Use this command once in place of the generic example above.

```powershell
if ($env:OPENAI_API_KEY -or $env:OPENAI_BASE_URL -or $env:CODEX_API_KEY -or $env:CODEX_HOME) { throw 'Unexpected profile override' }
if (Test-Path -LiteralPath $p.events_file) { throw 'Check the existing job' }
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$p.outgoing | & $p.binary exec --cloud --env $p.env --ignore-user-config --skip-git-repo-check --json -m $p.model --effort $p.effort - > $p.events_file
```

Use the first approved branch job as the pilot. Get its `thread.started` ID. If stdout is buffered, use desktop `list_threads` with `mode: "history", hostId: "durable"` and page through candidates. The list may omit the job ID. Read candidate threads and match the exact job in the user message. Never bind by title or time alone. Stop on ambiguity. Read the full live receipt below and run `csa-cloud pilot JOB_ID --receipt FILE`. Only fan out once it verifies the exact prompt, checkout, model and High effort. Each job needs its own reservation. Re-read the complete idle thread before collection. An active record may show only the user message until the CLI exits. Keep the pilot pending and wait for the original turn to finish before checking again. Never send follow-ups to poll.

## Claude or verified different account

Use `csa-cloud start BATCH_ID --catalog work/env-list.json --approval "OWNER'S EXACT CLOUD APPROVAL"` or `start JOB_ID --confirm DIGEST` with the same options. Check one pilot before approving broader work. Exit 3 means inspect `csa-cloud status BATCH_ID` and `csa-cloud pending`. CSA uses available slots. A repeat within 24 hours skips attempted jobs. Never retry a disconnected job or switch accounts. Use desktop to interrupt a running worker.

## Collect in Codex desktop

Use `status BATCH_ID` for job and thread IDs. The trusted manager reads the actual turn, including every page of tool output. Never accept a receipt provided by a worker. For a batch, run this in the Codex desktop JavaScript tool with its thread IDs. Use a private workspace outside any repository. Only the local receipt goes into `work/`.

```javascript
const readAll = async (id,live=false,limit=12)=>{
 if(!/^[a-f0-9-]{36}$/.test(id))throw Error('Missing thread ID')
 const read=async q=>JSON.parse((await tools.mcp__codex_app__read_thread({threadId:id,includeOutputs:true,maxOutputCharsPerItem:20000,itemLimit:limit,...q})).content[0].text)
 const receipt=await read({includeTurns:true,turnLimit:2})
 if(receipt.thread.id!==id||(!live && receipt.thread.status.type!=='idle')||receipt.turns.length>1||receipt.page.hasMore)throw Error('Incomplete or active thread')
 if(!receipt.turns.length)return receipt
 const t=receipt.turns[0],seen=new Set()
 while(t.nextItemCursor){
   if(seen.has(t.nextItemCursor))throw Error('Repeated page')
   seen.add(t.nextItemCursor)
   const p=await read({itemCursor:t.nextItemCursor})
   if(p.threadId!==id||p.turnId!==t.id||!p.items?.length)throw Error('Wrong page')
   t.items=p.items.concat(t.items)
   t.nextItemCursor=p.nextItemCursor
 }
 for(const i of t.items){
   if(i.truncated || (i.type==='commandExecution' && !i.command?.trim()))
     throw Error('Incomplete action evidence. Read the same thread again with fewer items per page.')
 }
 for(const i of t.items)if(i.type==='reasoning')Object.keys(i).forEach(k=>{if(k!=='type')delete i[k]})
 return receipt
}
const blockers = ({thread,turns})=>{
 const issues=[]
 const first=turns[0]?.items.find(i=>!['userMessage','agentMessage','reasoning'].includes(i.type))
 if(first?.type==='commandExecution' && first.exitCode===128){
   if(first.output?.truncated!==true && first.output?.text?.trim()==='Command denied by sandbox')
     issues.push('First command reported a sandbox denial (128). Stop fan-out. Do not retry.')
   else issues.push('First command exited 128. Check the original receipt for the cause.')
 }
 if(thread.reasoningEffort==null)issues.push('Missing reasoningEffort. High is unverified.')
 else if(thread.reasoningEffort!=='high')issues.push('Recorded effort is not High.')
 if(thread.model!=='gpt-6.3-astra')issues.push('Missing or unexpected Astra model.')
 if(!first && thread.status.type==='active')issues.push('No action visible yet. Wait for the original turn.')
 return issues
}
for (const id of ["THREAD_UUID"]) {
  const receipt = await readAll(id) // use readAll(id,true) for the pilot
  const file = "work/cloud-" + id + "-" + Date.now() + ".json"
  const issues = blockers(receipt)
  if(issues.length)text({file,hold:issues})
  const body = JSON.stringify(receipt).replace(/[\u2028\u2029]/g, c => "\\u" + c.charCodeAt(0).toString(16))
  text(await tools.apply_patch("*** Begin Patch\n*** Add File: " + file + "\n+" + body + "\n*** End Patch"))
}
```

The reader prints a `hold` notice for each file with visible blockers. It preserves the receipt, reports simultaneous problems separately and never prints the command or its output in the notice. Silence does not prove a valid checkout. Only CSA can verify the approved job.

Run `csa-cloud collect JOB_ID --receipt RECEIPT_FILE` for a complete idle receipt without blockers. Only for a pre-upgrade direct launch without a reservation, add `--native-thread THREAD_UUID --approval "ORIGINAL CLOUD APPROVAL"` and `--confirm DIGEST` for a single job. CSA verifies the job, model, effort, base, allowed files, patch length and digest and replays the result in an isolated Git index. Receipts rely on a trusted local manager. No private API is involved.

### When evidence is missing

- **Missing pages or commands.** Desktop can shorten a large page even with the per-item limit at 20,000 characters. Start with 12 items per page. If a command is missing or an item is marked truncated, read the same thread from the first page with `readAll(id,false,4)`. Keep each snapshot separate. Never splice reads, clear a truncation flag or submit another turn. If the smaller read is still incomplete, hold the job.
- **No checkout marker.** Exit 128 alone does not identify the cause. If the first clone reports `Command denied by sandbox` before `CSA0`, stop. The approved checkout never verified. Keep the receipt and pause fan-out. Do not retry the clone, change its directory, change permissions or request a new GitHub grant based on this error.
- **Missing effort.** A null or absent `reasoningEffort` leaves the job unresolved even if the request specified High. A new complete read of that same idle turn can pass only if Desktop supplies the missing evidence and every other check succeeds. Never infer effort from the command, model name or worker report.
- **Truncated patch data.** For a truncated chunk, an authorized manager with existing access to the VM may retrieve the original `/tmp/JOB_ID.patch` and pass `--patch FILE` with the complete receipt and manifest. Otherwise keep the result unresolved. A missing effort, wrong model, missing manifest or corrupt patch cannot pass.

For a confirmed terminal rejection, append `--discard "reason"`. An empty thread must match the captured thread ID. No turn is resubmitted by collecting or discarding.

## Review here

`review` means a candidate is available. Inspect `result.md`, `status.json` and any `review.patch`. Verify its recorded SHA-256. In an authorized separate clean worktree on the exact base, run `git apply --check --index --binary PATCH` before applying. Compare `git write-tree` to the recorded result tree. Only the local manager combines changes, runs the required checks and handles landing through the usual guards.
