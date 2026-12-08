import json, collections
from pathlib import Path
root = Path.home() / ".cli-subagents" / "jobs"
types = collections.Counter(); keys = collections.defaultdict(collections.Counter); evkinds = collections.Counter()
for folder in root.iterdir():
    try: spec = json.loads((folder/"spec.json").read_text(encoding="utf-8"))
    except Exception: continue
    if spec.get("runtime") != "antigravity": continue
    for raw in open(folder/"events.jsonl","rb"):
        try: e = json.loads(raw)
        except Exception: continue
        if not isinstance(e, dict): continue
        evkinds[e.get("event") or e.get("type")] += 1
        st = e.get("step_update")
        if isinstance(st, dict):
            t = st.get("step_type"); types[t] += 1
            for k, v in st.items():
                keys[t][k + ("" if not isinstance(v, str) else (":nonempty" if v.strip() else ":empty"))] += 1
print(evkinds); print(types)
for t, c in keys.items(): print(t, dict(c))
