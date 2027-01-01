"use strict";
const $ = id => document.getElementById(id);
const main = document.querySelector("main");
const embedded = parent !== window;
const locations = {local: "Local", cloud: "Codex Cloud", bridge: "PC bridge", ssh: "SSH", codespace: "Codespace"};
const providers = {codex: "Codex", claude: "Claude", antigravity: "Antigravity", opencode: "OpenCode"};
const live = new Set(["starting", "running", "queued", "waiting"]);
const terminal = new Set(["done", "cancelled", "failed", "paused", "success"]);
const money = x => x == null ? "Unknown" : "$" + x.toFixed(2);
const now = () => Date.now() / 1000;
const clock = () => new Date().toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"});
const cap = s => s ? s[0].toUpperCase() + s.slice(1) : "";
const join = (...items) => items.filter(Boolean).join(" · ");
function age(seconds) {
  if (seconds == null) return "";
  const mins = Math.floor(seconds / 60);
  if (mins < 1) return "<1m";
  if (mins < 60) return mins + "m";
  const hours = Math.floor(mins / 60);
  if (hours < 24) return hours + "h" + (mins % 60 ? " " + mins % 60 + "m" : "");
  return Math.floor(hours / 24) + "d" + (hours % 24 ? " " + hours % 24 + "h" : "");
}
function model(job) {
  const name = (job.model || providers[job.runtime] || job.runtime || "Unknown model")
    .replace(/^gpt-([\d.]+)-([a-z]+)$/, (_, v, n) => cap(n) + " " + v)
    .replace(/^claude-([a-z]+)-(\d+)-(\d+)$/, (_, n, a, b) => cap(n) + " " + a + "." + b)
    .replace(/^gemini-([\d.]+)-([a-z]+)(?:-[a-z]+)?$/, (_, v, n) => "Gemini " + v + " " + cap(n));
  return [name, job.effort === "default" ? null : job.effort].filter(Boolean).join(" ");
}
function el(tag, cls, ...children) {
  const node = document.createElement(tag);
  node.className = cls;
  node.append(...children.filter(x => x != null));
  return node;
}
const span = (cls, ...children) => el("span", cls, ...children);
const heading = text => el("h2", "", text);
const note = text => el("p", "note", text);
function button(id, cls, click, ...children) {
  const control = el("button", cls, ...children);
  control.id = id;
  control.onclick = click;
  return control;
}

let read, view = "jobs", scope, selected, expanded = false, shown = 10;
let busy = false, revision = 0, timer, stopped = false, last;
function route(job) {
  const location = locations[job.backend] || "Location unknown";
  return span("route", span(job.backend === "local" ? "" : "badge", location),
    join(providers[job.runtime] || job.runtime, job.account, job.account_plan, job.access));
}
function status(job) {
  if (job.state === "waiting") return job.backend === "local" ? "Needs an answer" : "Pending";
  if (live.has(job.state)) return cap(job.state);
  if (!terminal.has(job.state)) return "Status unknown";
  if (job.state === "cancelled" || job.state === "paused") return cap(job.state);
  if (job.outcome === "usage_limit") return "Usage limit";
  if (job.state === "failed") return "Failed";
  return job.outcome && job.outcome !== "success" ? cap(job.outcome.replaceAll("_", " ")) : "Done";
}
function activity(job) {
  const text = status(job);
  const tone = ["Failed", "Usage limit"].includes(text) ? "error"
    : ["Cancelled", "Paused", "Queued", "Pending", "Needs an answer", "Status unknown"].includes(text) ? "warning" : "dot";
  const label = job.backend !== "local" ? job.activity : job.state === "running" && cap(job.activity);
  return span("line", span(tone, "●"), " ", label || text);
}
function card(job) {
  const duration = job.state === "stale" ? null : live.has(job.state) && job.started_at ? now() - job.started_at : job.duration_seconds;
  return button("job-" + job.job_id, "card", () => {
    selected = job;
    change();
    $("back").focus();
  }, span("pair", span("title", span("model", model(job)), job.title || job.job_id), span("age", age(duration))),
  route(job), activity(job));
}
function agents({jobs}) {
  const active = jobs.filter(j => live.has(j.state));
  const unknown = jobs.filter(j => !terminal.has(j.state) && !live.has(j.state));
  const done = jobs.filter(j => terminal.has(j.state));
  const list = [heading("Running " + active.length), ...active.map(card)];
  if (unknown.length) list.push(heading("Status unknown " + unknown.length), ...unknown.map(card));
  if (!jobs.length) list.push(note(scope === "session" ? "No CSA jobs in this session." : "No CSA jobs yet."));
  if (done.length) {
    const count = state => done.filter(j => j.state === state).length;
    const label = join("Finished " + done.length, ...["failed", "cancelled", "paused"].map(s => count(s) && count(s) + " " + s));
    const toggle = button("finished", "", () => {
      expanded = !expanded;
      paint(last);
    }, label + (expanded ? " ▾" : " ›"));
    toggle.setAttribute("aria-expanded", String(expanded));
    list.push(toggle);
    if (expanded) {
      list.push(...done.slice(0, shown).map(card));
      if (shown < done.length) list.push(button("more", "", () => {
        const firstNew = done[shown].job_id;
        shown += 10;
        paint(last);
        $("job-" + firstNew)?.focus();
      }, "Show " + Math.min(done.length - shown, 10) + " more"));
    }
  }
  if (scope === "all") list.push(note("All sessions · active jobs and recent history"));
  return list;
}
function detail(info) {
  const job = {...selected, state: info.state, outcome: info.outcome, activity: info.activity};
  const facts = el("dl", "");
  const fact = (key, value, cls = "") => facts.append(el("dt", "", key), el("dd", cls, value ?? "Unknown"));
  fact("Job", job.job_id);
  if (info.thread) fact("Bridge thread", info.thread);
  fact("Requested", join(job.model, job.effort) || null);
  fact("Reported", join(info.worker_model, info.worker_effort) || "Unverified");
  for (const [label, check] of [["Model", info.model_check], ["Effort", info.effort_check]]) {
    fact(label, cap(check) || "Unverified", check === "mismatch" ? "error" : "");
  }
  if (job.continues) fact("Continues", job.continues);
  if (job.state !== "stale" && info.elapsed_seconds != null) fact("Elapsed", age(info.elapsed_seconds));
  const tools = info.tools.map(t => el("div", "pair", t.tool || "Tool", span("meta", t.status || "")));
  return [el("h2", "detail", span("model", model(job)), job.title || job.job_id), route(job), activity(job), facts,
    heading("Recent tools"), tools.length ? el("div", "card tools", ...tools) : note("No tool activity reported.")];
}
function meter(label, percent, value, reset) {
  const track = el("progress", percent == null ? "" : percent >= 95 ? "empty" : percent >= 80 ? "low" : "");
  track.max = 100;
  track.value = percent ?? 0;
  track.setAttribute("aria-hidden", "true");
  track.hidden = percent == null;
  return el("div", "meter", label, track, span("", value), span("meta", reset));
}
function usage(data) {
  const stale = t => t != null && now() - t > 1800;
  const list = [heading("Account usage")];
  const action = "Run csa usage --json --refresh in a terminal, then refresh this panel.";
  if (data.generated_at == null) return [...list, note("Usage pending. " + action)];
  const snapshot = join("Cached " + age(now() - data.generated_at) + " ago",
    data.pending ? "Refresh pending" : stale(data.generated_at) && "Stale");
  list.push(note(snapshot + ". " + action));
  if (!data.accounts.length && !data.pending) list.push(note("No configured accounts."));
  for (const a of data.accounts) {
    const old = data.pending || stale(data.generated_at) || stale(a.updated_at) || a.stale;
    const slots = a.max_jobs != null && a.running_jobs != null ? a.running_jobs + "/" + a.max_jobs + " jobs" : "";
    const head = el("div", "pair", el("strong", "", join(providers[a.runtime] || a.runtime, a.label || a.account)),
      span(old ? "warning" : "meta", join(cap(a.state), old && "Stale")));
    const rows = a.windows.map(w => {
      const left = w.resets_at && now() >= w.resets_at ? null : w.left_percent;
      const reset = w.resets_at > now() ? "in " + age(w.resets_at - now()) : "";
      return meter(join(w.group, w.name === "week" ? "Weekly" : w.name), left == null || left > 100 ? null : 100 - left,
        left == null || left > 100 ? "Unknown" : Math.round(left) + "% left", reset);
    });
    const cooldown = a.cooldown_until > now() ? "Cooldown " + age(a.cooldown_until - now()) : "";
    list.push(el("div", "card", head, span("meta", join(a.plan, slots, cooldown)),
      ...(rows.length ? rows : [note("No limit readings.")])) );
  }
  if (data.spend.length) list.push(heading("Spending limits"));
  for (const s of data.spend) {
    const percent = s.cap_usd && s.used_usd != null ? 100 * s.used_usd / s.cap_usd : null;
    list.push(el("div", "card", meter(s.label || join(s.account, s.period), percent,
      money(s.used_usd), "/ " + money(s.cap_usd))));
  }
  return list;
}
function spend({jobs}) {
  const list = [heading(scope === "session" ? "CSA jobs in this session" : "CSA jobs in recent history")];
  const groups = [{kind: "billed", label: "Billed"}, {kind: "api_estimate", label: "API estimate"}];
  let missing = jobs.length;
  for (const {kind, label} of groups) {
    const models = new Map();
    let total = 0;
    for (const job of jobs) {
      if (job.cost.kind !== kind || job.cost.usd == null) continue;
      missing--;
      total += job.cost.usd;
      const name = model(job);
      models.set(name, (models.get(name) || 0) + job.cost.usd);
    }
    const summary = el("div", "pair cost", label, span("total", models.size ? money(total) : "Unknown"));
    const rows = Array.from(models, ([name, usd]) => el("div", "pair cost meta", name, span("", money(usd))));
    list.push(el("div", "card", summary, ...rows));
  }
  list.push(note("Estimates use API prices. Subscription charges and native Codex sessions are excluded."));
  if (missing) list.push(note("Cost unavailable for " + missing + (missing === 1 ? " job." : " jobs.")));
  return list;
}

function paint(data) {
  const focus = document.activeElement?.id;
  main.replaceChildren(...(selected ? detail(data) : {jobs: agents, usage, spend}[view](data)));
  if (focus && document.activeElement === document.body) ($(focus) || $("finished") || $("refresh")).focus({preventScroll:true});
  last = data;
}
function notice(text, error = false) {
  $("notice").className = error ? "error" : "";
  $("notice").textContent = text;
}
async function refresh() {
  clearTimeout(timer);
  if (!read || stopped || document.hidden || busy || (!scope && view !== "usage")) return;
  const stamp = revision;
  busy = true;
  $("refresh").setAttribute("aria-busy", "true");
  let delay = selected ? 4000 : view === "usage" ? 30000 : 10000;
  try {
    const data = await read(selected ? {view: "detail", scope, job: selected.job_id}
      : view === "usage" ? {view} : {view: "jobs", scope});
    if (revision !== stamp || stopped) return;
    paint(data);
    notice("");
    $("stamp").textContent = "Read " + clock();
    if (selected && terminal.has(data.state)) delay = 30000;
  } catch {
    if (revision !== stamp || stopped) return;
    delay = 30000;
    notice((last ? "Showing an earlier reading. " : "") + "Couldn’t update. Refresh or reopen the panel.", true);
  } finally {
    busy = false;
    $("refresh").removeAttribute("aria-busy");
    if (!stopped) timer = setTimeout(refresh, stamp === revision ? delay : 0);
  }
}
function change() {
  revision++;
  last = null;
  $("stamp").textContent = "";
  $("back").hidden = !selected;
  $("scope").hidden = !!selected || view === "usage";
  for (const b of $("views").children) b.setAttribute("aria-pressed", String(b.dataset.view === view));
  for (const b of $("scope").children) b.setAttribute("aria-pressed", String(b.id === scope));
  main.replaceChildren();
  if (!scope && view !== "usage") {
    notice("No host session ID. Choose All to view jobs across sessions." +
      (embedded ? "" : " To limit jobs to one session, run csa panel --session with the host ID."));
    return;
  }
  notice("Reading…");
  refresh();
}
function start(session, reader) {
  read = reader;
  scope = session ? "session" : null;
  $("session").disabled = !session;
  $("all").disabled = $("refresh").disabled = false;
  $("refresh").onclick = refresh;
  for (const b of $("views").children) b.onclick = () => {
    view = b.dataset.view;
    selected = null;
    change();
  };
  for (const b of $("scope").children) b.onclick = () => {
    if (scope === b.id) return;
    scope = b.id;
    expanded = false;
    shown = 10;
    change();
  };
  $("back").onclick = () => {
    selected = null;
    change();
    $("views").querySelector("[aria-pressed=true]").focus();
  };
  document.addEventListener("visibilitychange", refresh);
  change();
}
function failed() {
  notice(embedded ? "Couldn’t connect. Reopen CLI Subagents."
    : "Couldn’t connect. Reopen the panel or run csa panel in a terminal.", true);
}
async function companion() {
  const key = location.hash.slice(1);
  history.replaceState(null, "", "/");
  if (!key) return failed();
  async function local(request) {
    const response = await fetch("/read", {
      method: "POST", cache: "no-store", credentials: "omit", redirect: "error", mode: "same-origin",
      headers: {"Authorization": "Bearer " + key, "Content-Type": "application/json"},
      body: JSON.stringify(request), signal: AbortSignal.timeout(20000)
    });
    if (!response.ok) throw Error();
    return response.json();
  }
  start((await local({view: "init"})).session, local);
}
async function app() {
  let seq = 0, origin = "*";
  const pending = new Map();
  function send(message) {
    parent.postMessage({jsonrpc: "2.0", ...message}, origin);
  }
  function rpc(method, params) {
    const id = ++seq;
    return new Promise((resolve, reject) => {
      const timeout = setTimeout(() => { pending.delete(id); reject(Error()); }, 20000);
      pending.set(id, response => {
        clearTimeout(timeout);
        if (response.error || !response.result || response.result.isError) reject(Error());
        else resolve(response.result);
      });
      send({id, method, params});
    });
  }
  function theme(context) {
    if (context?.theme) document.documentElement.dataset.theme = context.theme === "light" ? "light" : "dark";
  }
  addEventListener("message", event => {
    const msg = event.data;
    if (event.source !== parent || msg?.jsonrpc !== "2.0" || (origin !== "*" && origin !== event.origin)) return;
    if (msg.method === "ui/resource-teardown") {
      stopped = true;
      clearTimeout(timer);
      send({id: msg.id, result: {}});
    } else if (msg.method === "ui/notifications/host-context-changed") {
      theme(msg.params);
    } else if (msg.method === "ui/notifications/tool-result" && !read) {
      const data = msg.params?._meta?.panelData;
      if (!data?.panel) return failed();
      start(data.session, async request => {
        const result = await rpc("tools/call", {name: "subagent_panel_read", arguments: {panel: data.panel, ...request}});
        return result._meta.panelData;
      });
    } else if (!msg.method && pending.has(msg.id)) {
      if (event.origin && event.origin !== "null") origin = event.origin;
      pending.get(msg.id)(msg);
      pending.delete(msg.id);
    }
  });
  const result = await rpc("ui/initialize", {
    appInfo: {name: "CLI Subagents", version: "1.0.0"}, protocolVersion: "2026-01-26",
    appCapabilities: {availableDisplayModes: ["inline", "fullscreen"]}
  });
  theme(result.hostContext);
  send({method: "ui/notifications/initialized", params: {}});
  const size = new ResizeObserver(() => send({method: "ui/notifications/size-changed",
    params: {height: document.body.offsetHeight, width: document.body.offsetWidth}}));
  size.observe(document.body);
  setTimeout(() => { if (!read && !stopped) failed(); }, 20000);
}
(embedded ? app() : companion()).catch(failed);
