// Optional end-to-end check. Run from the repository root with Playwright available.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const {spawn} = require("node:child_process");
const {createInterface} = require("node:readline");
const {once} = require("node:events");
const {chromium} = require("playwright");

const temp = fs.mkdtempSync(path.join(os.tmpdir(), "csa-panel-"));
const home = path.join(temp, "csa");
const env = {...process.env, HOME: temp, USERPROFILE: temp, CLI_SUBAGENTS_HOME: home,
  CODEX_HOME: path.join(temp, "codex"), CLAUDE_CONFIG_DIR: path.join(temp, "claude"),
  CLI_SUBAGENTS_JOB_ID: "", CLI_SUBAGENTS_DEPTH: "0",
  CLAUDE_CODE_SESSION_ID: "", CLAUDE_CODE_HOST_SESSION_ID: ""};
const children = [];
function csa(thread, ...args) {
  const proc = spawn(process.env.PYTHON || "python", ["-m", "cli_subagents", ...args],
    {env: {...env, CODEX_THREAD_ID:thread}, stdio: ["pipe", "pipe", "inherit"], windowsHide: true});
  children.push(proc);
  return proc;
}
function save(name, value) {
  const file = path.join(home, name);
  fs.mkdirSync(path.dirname(file), {recursive: true});
  fs.writeFileSync(file, JSON.stringify(value) + "\n");
}
function fixture() {
  const now = Math.floor(Date.now() / 1000);
  const local = (id, title, state, account, model, runtime, owner = "sample") => {
    save("jobs/" + id + "/spec.json", {title, runtime, account, model, effort:"high",
      access:"edit", owner_session:owner, cwd:temp, prompt:"Never display the full prompt"});
    save("jobs/" + id + "/status.json", {state, runtime, account, worker_model:model,
      started_at:now-840, updated_at:now, outcome:state==="done" ? "success" : null});
  };
  local("task-b", "Check keyboard navigation and focus after a refresh", "running", "primary", "gpt-6.3-astra", "codex");
  local("task-a", "Review cache invalidation when a worker finishes", "running", "team", "claude-opus-5-6", "claude");
  save("jobs/task-a/events.jsonl", {type:"assistant",message:{content:[
    {type:"tool_use",id:"t1",name:"Bash",input:{command:"echo private-command"}}]}});
  local("task-c", "Inspect <img src=x onerror=alert()> as text", "done", "team", "claude-opus-5-6", "claude");
  save("jobs/task-c/events.jsonl", {type:"result",total_cost_usd:1.75,usage:{input_tokens:300,output_tokens:250}});
  local("task-d", "Another session", "running", "primary", "gpt-6.3-astra", "codex", "other");
  const remote = {schema:1,job_id:"20260101-120000-abc123",runtime:"codex",account:"primary",
    model:"gpt-6.3-astra",effort:"high",access:"read",started_at:now-1020,updated_at:now,
    owner_session:"sample",state:"running",worker_model:"gpt-6.3-astra"};
  save("observed/bridge/" + remote.job_id + ".json", remote);
  const job = "20260101-120001-aaa111";
  save("cloud/jobs/" + job + "/plan.json", {...remote,job,paths:[],created:now-350});
  save("cloud/jobs/" + job + "/status.json", {state:"unresolved",owner_session:"sample",remote_pending:true});
}
function usageFixture() {
  const now = Math.floor(Date.now() / 1000);
  save("state/usage-snapshot.json", {generated_at:now,accounts:[
    {account:"primary",runtime:"codex",plan:"Pro",state:"ok",running_jobs:2,max_jobs:4,updated_at:now,windows:[
      {name:"5h",left_percent:83,resets_at:now+4600},{name:"week",left_percent:17,resets_at:now+80000}]},
    {account:"team",runtime:"claude",state:"full",usage_stale:true,windows:[{name:"week",left_percent:11,resets_at:now-1}]}],
    spend:[{label:"Development · This week",used_usd:3,cap_usd:20}]});
}

const output = process.argv[2];
async function capture(page, name) {
  const width = await page.evaluate(() => document.documentElement.scrollWidth);
  assert.ok(width <= page.viewportSize().width, "Overflow in " + name);
  if (output) await page.screenshot({path:path.join(output, name + ".png"), fullPage:true});
}
async function companion(browser) {
  const proc = csa("sample", "panel", "--no-open");
  const lines = createInterface({input: proc.stdout});
  let url;
  for await (const line of lines) if (line.startsWith("http://127.0.0.1:")) {url = line; break;}
  assert.ok(url);
  const page = await browser.newPage({viewport:{width:980,height:740}});
  const failures = [];
  page.on("pageerror", e => failures.push(e.message));
  page.on("request", r => {if (!r.url().startsWith(new URL(url).origin + "/")) failures.push("external request");});
  const started = Date.now();
  await page.clock.install();
  await page.goto(url);
  await page.getByText("Running 3", {exact:true}).waitFor();
  console.log("CLI to first visible rows after URL (ms)", Date.now() - started);
  assert.equal(new URL(page.url()).hash,"");
  await page.getByText("Status unknown 1", {exact:true}).waitFor();
  assert.match(await page.locator("main").textContent(), /PC bridge.*Codex Cloud|Codex Cloud.*PC bridge/);
  assert.doesNotMatch(await page.locator("main").textContent(), /Another session|private-command|full prompt/);
  await capture(page, "agents");
  await page.locator("#finished").click();
  assert.equal(await page.locator("main img").count(), 0);
  await page.locator("#job-task-a").focus();
  await page.keyboard.press("Enter");
  await page.getByText("Recent tools").waitFor();
  assert.match(await page.locator("main").textContent(), /Bash/);
  await capture(page, "detail");
  await page.locator("#back").click();
  await page.locator("[id^=job-cloud-]").click();
  await page.getByText(/Status unknown.*Check the original/).waitFor();
  assert.equal(await page.getByText("Elapsed", {exact:true}).count(), 0);
  await page.locator("#back").click();
  await page.locator("#all").click();
  await page.getByText("Another session", {exact:false}).first().waitFor();
  await page.setViewportSize({width:320,height:780});
  await capture(page, "narrow");
  await page.locator("[data-view=usage]").click();
  await page.getByText(/Usage pending.*csa usage --json --refresh/).waitFor();
  assert.doesNotMatch(await page.locator("main").textContent(), /No configured accounts/);
  assert.ok(!fs.existsSync(path.join(home, "state/usage-snapshot.json")));
  await capture(page, "pending");
  usageFixture();
  await page.clock.fastForward(30000);
  await page.getByText("83% left").waitFor();
  await page.getByText("Full · Stale").waitFor();
  assert.doesNotMatch(await page.locator("main").textContent(), /11% left/);
  await capture(page, "usage");
  await page.locator("[data-view=spend]").click();
  await page.getByText("$1.75").first().waitFor();
  await capture(page, "spend");
  assert.deepEqual(failures, []);
  await page.close();
}
async function native(browser, entrypoint) {
  const globalView = entrypoint === "global";
  const proc = csa(globalView ? "" : "sample", "mcp", "--host", "codex");
  const waiting = new Map();
  let next = 0;
  createInterface({input:proc.stdout}).on("line", line => {
    const {id, result, error} = JSON.parse(line);
    if (error) throw Error(error.message);
    waiting.get(id)(result);
    waiting.delete(id);
  });
  const call = (method, params) => new Promise(resolve => {
    const id = ++next;
    waiting.set(id, resolve);
    proc.stdin.write(JSON.stringify({jsonrpc:"2.0",id,method,params})+"\n");
  });
  const mime = "text/html;profile=mcp-app";
  const init = await call("initialize", {capabilities:{extensions:{"io.modelcontextprotocol/ui":{mimeTypes:[mime]}}}});
  assert.ok(init.capabilities.resources);
  const tool = (await call("tools/list", {})).tools.find(t =>
    t._meta?.["openai/ui"]?.entrypoints?.some(e => e.type === entrypoint));
  assert.equal(tool?.name, "subagent_panel", "Discover " + entrypoint + " panel");
  const html = (await call("resources/read", {uri:tool._meta.ui.resourceUri})).contents[0].text;
  const page = await browser.newPage({viewport:{width:globalView ? 980 : 540,height:780}});
  await page.route("https://panel.invalid/", route => route.fulfill({contentType:"text/html", body:"<!doctype html><body>"}));
  await page.goto("https://panel.invalid/");
  await page.clock.install();
  let failRead = false;
  const reads = [];
  await page.exposeFunction("readPanel", params => {
    assert.equal(params.name, "subagent_panel_read");
    reads.push(params.arguments.view);
    return failRead ? {isError:true} : call("tools/call", params);
  });
  await page.exposeFunction("openPanel", () => call("tools/call", {name:tool.name, arguments:{}}));
  await page.evaluate(({html, title}) => {
    const launch = document.createElement("button");
    launch.textContent = title;
    launch.onclick = async () => mount(await window.openPanel());
    document.body.append(launch);
    function mount(opened) {
      const frame = document.createElement("iframe");
      frame.style.cssText = "width:100%;height:760px;border:none";
      frame.sandbox = "allow-scripts";
      addEventListener("message", async ({source,data}) => {
        if (source !== frame.contentWindow) return;
        const send = msg => source.postMessage({jsonrpc:"2.0",...msg},"*");
        if (data.method === "ui/initialize") send({id:data.id,result:{hostContext:{theme:"light"}}});
        if (data.method === "ui/notifications/initialized") send({method:"ui/notifications/tool-result",params:opened});
        if (data.method === "tools/call") send({id:data.id,result:await window.readPanel(data.params)});
      });
      frame.srcdoc = html;
      document.body.replaceChildren(frame);
    }
  }, {html,title:tool.title});
  await page.getByRole("button", {name:"CLI Subagents"}).click();
  const app = page.frameLocator("iframe");
  if (globalView) {
    await app.getByText(/Choose All/).waitFor();
    assert.ok(await app.locator("#session").isDisabled());
    await page.clock.fastForward(10000);
    await app.locator("[data-view=spend]").click();
    await app.getByText(/Choose All/).waitFor();
    assert.deepEqual(reads, []);
    await capture(page, "global-scope");
    await app.locator("#all").click();
    await app.getByText("$1.75").first().waitFor();
    await app.locator("[data-view=usage]").click();
    await app.getByText("83% left").waitFor();
    await app.locator("[data-view=jobs]").click();
    await app.getByText("Running 4").waitFor();
    await capture(page, "global");
    await app.locator("#job-task-d").click();
    await app.getByText("Recent tools").waitFor();
    await app.locator("#back").click();
    await app.locator("#job-task-d").waitFor();
    await page.close();
    return;
  }
  await app.getByText("Running 3").waitFor();
  assert.equal(await app.locator("#session").getAttribute("aria-pressed"), "true");
  assert.equal(await app.locator("#job-task-d").count(), 0);
  await capture(page, "native");
  save("jobs/task-a/status.json", {state:"done",runtime:"claude",outcome:"cancelled"});
  await page.clock.fastForward(10000);
  await app.getByText("Running 2").waitFor();
  await app.locator("#finished").click();
  await app.locator("#job-task-a .warning").waitFor();
  await app.locator("#job-task-a").click();
  await app.locator(".line .warning").waitFor();
  assert.match(await app.locator(".line").textContent(), /Cancelled/);
  await app.locator("#back").click();
  await app.locator("#job-task-b").click();
  await app.locator(".line .dot").waitFor();
  failRead = true;
  await page.clock.fastForward(4000);
  await app.getByText(/Showing an earlier reading/).waitFor();
  failRead = false;
  save("jobs/task-b/status.json", {state:"done",runtime:"codex",outcome:"error"});
  await page.clock.fastForward(30000);
  await app.locator(".line .error").waitFor();
  assert.match(await app.locator(".line").textContent(), /Failed/);
  assert.equal(await app.locator("#notice").textContent(), "");
  await capture(page, "failed");
  await app.locator("#back").click();
  await app.locator("#job-task-b .error").waitFor();
  await app.locator("#all").click();
  await app.getByText("Another session", {exact:false}).first().waitFor();
  await page.close();
}
(async () => {
  const watchdog = setTimeout(() => {for (const child of children) child.kill();}, 65000);
  let browser;
  try {
    fixture();
    browser = await chromium.launch({chromiumSandbox:true,channel:process.env.CHANNEL || "chrome"});
    console.log("Chromium", browser.version());
    await companion(browser);
    await native(browser, "global");
    await native(browser, "thread");
    console.log("PASS companion and simulated global and thread entrypoints");
  } finally {
    clearTimeout(watchdog);
    if (browser) await browser.close();
    for (const proc of children) {
      if (proc.exitCode !== null || proc.signalCode) continue;
      const done = once(proc, "exit");
      proc.kill();
      await done;
    }
    fs.rmSync(temp,{recursive:true,force:true});
  }
})().catch(err => {console.error(err); process.exitCode = 1;});
