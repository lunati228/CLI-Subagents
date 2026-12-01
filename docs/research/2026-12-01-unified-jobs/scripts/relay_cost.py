"""What the relay agents cost for DeepSeek jobs: Haiku requests and tokens per relay, from Claude Code transcripts.

Usage: python relay_cost.py [~/.claude/projects]

Reads every subagent transcript whose `.meta.json` names a `cli-subagents:` relay agent type, keeps the
ones whose description or first prompt names DeepSeek, and counts per relay the API requests (assistant
messages, deduplicated by message id, since stream records repeat per content block), their token usage,
the relay's model and its run time (first to last timestamp). Prints aggregate numbers only: no prompt,
path or project name leaves this script.
"""

from __future__ import annotations

import json
from pathlib import Path
import statistics
import sys
from datetime import datetime

USAGE = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
# Haiku 5.5 list prices as recorded in docs/research/relay-live-messages.md: $0.10 in, $0.50 out per
# million tokens; cache reads 0.1x and 5-minute cache writes 1.25x of input.
PRICE = {"input_tokens": 0.10, "cache_creation_input_tokens": 0.125, "cache_read_input_tokens": 0.01,
         "output_tokens": 0.50}


def stamp(value: str | None) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def ending(meta: dict, last: dict) -> str:
    """How a relay ended: Claude Code marks a subagent run that finished; otherwise the last record says why."""

    content = (last.get("message") or {}).get("content")
    first = content[0] if isinstance(content, list) and content and isinstance(content[0], dict) else {}
    text = str(first.get("text") or "")
    if text.startswith("API Error"):
        return "API error (refusal)"
    if "hit your" in text and "limit" in text:
        return "the seat's usage limit"
    if "Request interrupted" in text:
        return "interrupted"
    if meta.get("finished"):
        return "finished"
    return "never finished (stopped or its session ended)"


def relay(path: Path) -> dict | None:
    meta = json.loads(path.with_suffix(".meta.json").read_text(encoding="utf-8"))
    if not str(meta.get("agentType") or "").startswith("cli-subagents:"):
        return None
    seen, totals, models, times, first_prompt, refused = set(), dict.fromkeys(USAGE, 0), set(), [], "", False
    last = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if record.get("type") in ("user", "assistant"):
            last = record
        when = stamp(record.get("timestamp"))
        if when:
            times.append(when)
        message = record.get("message") or {}
        if record.get("type") == "user" and not first_prompt:
            content = message.get("content")
            first_prompt = content if isinstance(content, str) else json.dumps(content)[:4000]
        if "reasoning_extraction" in line:
            refused = True
        if (record.get("type") != "assistant" or not message.get("id") or message["id"] in seen
                or message.get("model") == "<synthetic>"):  # Claude Code's own notices, not API requests
            continue
        seen.add(message["id"])
        models.add(message.get("model"))
        for key in USAGE:
            totals[key] += int((message.get("usage") or {}).get(key) or 0)
    text = (str(meta.get("description") or "") + " " + first_prompt[:2000]).lower()
    if "deepseek" not in text or not seen:
        return None
    return {"requests": len(seen), **totals, "models": sorted(str(m) for m in models),
            "minutes": (max(times) - min(times)) / 60 if len(times) > 1 else 0.0,
            "usd": sum(totals[key] * PRICE[key] for key in USAGE) / 1_000_000, "refused": refused,
            "ending": ending(meta, last),
            "day": datetime.fromtimestamp(min(times)).strftime("%Y-%m-%d") if times else "?"}


def main() -> None:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else Path.home() / ".claude" / "projects").expanduser()
    found = []
    for path in root.glob("*/*/subagents/*.jsonl"):
        if path.with_suffix(".meta.json").exists():
            try:
                item = relay(path)
            except (OSError, ValueError):
                continue
            if item:
                found.append(item)
    if not found:
        print("no DeepSeek relay transcripts found")
        return
    requests = [item["requests"] for item in found]
    minutes = [item["minutes"] for item in found]
    usd = [item["usd"] for item in found]
    total = {key: sum(item[key] for item in found) for key in USAGE}
    print(f"DeepSeek relay transcripts: {len(found)} ({min(i['day'] for i in found)} to {max(i['day'] for i in found)})")
    print(f"relay models: {sorted({m for item in found for m in item['models']})}")
    print(f"Haiku requests per relay: median {statistics.median(requests):g}, mean {statistics.mean(requests):.1f}, "
          f"max {max(requests)}, total {sum(requests)}")
    print(f"relay run time per relay: median {statistics.median(minutes):.1f} min, total {sum(minutes) / 60:.1f} h")
    print(f"requests per relay hour: {sum(requests) / max(sum(minutes) / 60, 1e-9):.0f}")
    for key in USAGE:
        print(f"{key}: total {total[key]:,}, median per relay {statistics.median(item[key] for item in found):,.0f}")
    print(f"tokens per relay (all four kinds): median {statistics.median(sum(item[k] for k in USAGE) for item in found):,.0f}")
    print(f"est. cost at Haiku 5.5 list prices: total ${sum(usd):.2f}, median ${statistics.median(usd):.4f} per relay, "
          f"${sum(usd) / max(sum(minutes) / 60, 1e-9):.3f} per relay hour")
    print(f"relays whose transcript shows a reasoning_extraction refusal: {sum(item['refused'] for item in found)}")
    endings: dict[str, int] = {}
    for item in found:
        endings[item["ending"]] = endings.get(item["ending"], 0) + 1
    print("how the relay transcripts end: " + "; ".join(f"{name}: {count}" for name, count in
                                                         sorted(endings.items(), key=lambda pair: -pair[1])))


if __name__ == "__main__":
    main()
