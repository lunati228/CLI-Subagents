"""Tally reasoning-carrying events in real csa job logs. Prints counts and shapes only, never content."""
import json, sys, collections
from pathlib import Path

root = Path.home() / ".cli-subagents" / "jobs"
tally = collections.defaultdict(lambda: collections.Counter())
shapes = collections.defaultdict(set)
for folder in sorted(root.iterdir()):
    spec_path = folder / "spec.json"
    ev = folder / "events.jsonl"
    if not ev.is_file():
        continue
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
    except Exception:
        spec = {}
    runtime = spec.get("runtime") or "?"
    model = str(spec.get("model") or "default")
    effort = str(spec.get("effort") or "-")
    key = (runtime, model, effort)
    tally[key]["jobs"] += 1
    with open(ev, "rb") as fh:
        for raw in fh:
            try:
                e = json.loads(raw)
            except Exception:
                continue
            if not isinstance(e, dict):
                continue
            if runtime == "claude" and e.get("type") == "assistant":
                for b in (e.get("message") or {}).get("content") or []:
                    if isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking"):
                        t = str(b.get("thinking") or "")
                        tally[key]["thinking_blocks"] += 1
                        tally[key]["thinking_nonempty" if t.strip() else "thinking_empty"] += 1
                        shapes["claude"].add(tuple(sorted(b.keys())) + (b.get("type"),))
            elif runtime == "codex" and e.get("type", "").startswith("item."):
                it = e.get("item") or {}
                if it.get("type") == "reasoning":
                    tally[key][f"reasoning_{e['type']}"] += 1
                    tally[key]["reasoning_nonempty" if str(it.get("text") or "").strip() else "reasoning_empty"] += 1
                    shapes["codex"].add((e["type"],) + tuple(sorted(it.keys())))
            elif runtime == "antigravity" and e.get("event") == "step_update":
                st = e.get("step_update") or {}
                stype = str(st.get("step_type") or "")
                if "think" in stype or "plan" in stype.lower():
                    tally[key][f"step_{stype}"] += 1
                    if str(st.get("text_delta") or "").strip():
                        tally[key]["think_delta_nonempty"] += 1
                    shapes["antigravity"].add((stype,) + tuple(sorted(st.keys())))
            elif runtime == "opencode":
                if e.get("type") == "reasoning":
                    p = e.get("part") or {}
                    tally[key]["reasoning_events"] += 1
                    tally[key]["reasoning_nonempty" if str(p.get("text") or "").strip() else "reasoning_empty"] += 1
                    shapes["opencode"].add(tuple(sorted(e.keys())) + tuple(sorted(p.keys())))
                if e.get("type") == "step_finish":
                    tok = ((e.get("part") or {}).get("tokens") or {})
                    if isinstance(tok, dict) and tok.get("reasoning"):
                        tally[key]["reasoning_tokens_steps"] += 1

for key in sorted(tally):
    print(key, dict(tally[key]))
print()
for rt, s in shapes.items():
    for shape in sorted(s, key=str)[:8]:
        print(rt, shape)
