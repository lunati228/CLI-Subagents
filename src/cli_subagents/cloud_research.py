"""Receipt checks for an explicitly approved public, report-only search."""

import re
from urllib.parse import unquote, urlsplit

from .cloud_patch import check


def check_text(task):
    check(not re.search(r"(?i)(?:[a-z]:[\\/]|/users/|/home/|~[/\\]|-----BEGIN .*PRIVATE KEY|"
                        r"sk-[\w-]{20,}|gh[pousr]_[\w]{20,}|github_pat_|authorization\s*:|"
                        r"(?:token|password|api[_-]?key)\s*[:=]\s*\S+)", task), "Remove local paths or sensitive text")


def public_ref(value):
    if re.fullmatch(r"turn\d+(?:search|view|open|news|reddit|find|click)\d+", value):
        return True
    url = urlsplit(value)
    host = url.hostname or ""
    return (url.scheme == "https" and url.netloc.lower() == host
            and re.fullmatch(r"(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,63}", host)
            and not host.endswith((".internal", ".local", ".localhost", ".lan", ".home", ".corp"))
            and not re.search(r"(?i)(?:token|secret|signature|key|password|auth)=", unquote(value)))


def web_search(item):
    check(item.get("server") == "codex_apps" and item.get("tool") == "search_service.web_run",
          "Unapproved connector or search tool")
    check(item.get("status") == "completed" and not item.get("error")
          and not item.get("truncated"), "Incomplete search evidence")
    args = item.get("arguments")
    fields = {"open": {"ref_id", "lineno"}, "find": {"ref_id", "pattern"},
              "click": {"ref_id", "id"}, "system2_search_query": {"q"}}
    check(isinstance(args, dict) and args.keys() & fields.keys()
          and args.keys() <= fields.keys() | {"n_tokens", "n_results"}, "Unsupported search parameters")
    for option in ("n_tokens", "n_results"):
        if option in args:
            check(type(args[option]) is int and args[option] > 0, "Invalid search limit")
    for action, allowed in fields.items():
        if action not in args:
            continue
        rows = args[action]
        check(isinstance(rows, list) and rows, "Missing search arguments")
        for row in rows:
            check(isinstance(row, dict) and allowed - {"lineno"} <= row.keys() <= allowed,
                  "Unknown search operation")
            for key, value in row.items():
                if key in ("lineno", "id"):
                    check(type(value) is int and value >= 0, "Invalid search index")
                elif key == "ref_id":
                    if value.startswith("https://"):
                        check_text(unquote(value[8:]))
                    check(public_ref(value), "Unsupported or private search reference")
                else:
                    check(isinstance(value, str) and value.strip(), "Invalid search query")
                    check_text(value)


def actions(items, research):
    if research:
        check(any(i["type"] == "mcpToolCall" for i in items), "Missing public search evidence")
    for item in items:
        kind = item["type"]
        check(kind != "collabAgentToolCall", "Cloud delegation is forbidden")
        check(kind != "modelRerouted", "Cloud model rerouted")
        if kind == "mcpToolCall":
            check(research, "MCP requires a preapproved public research job")
            web_search(item)
        elif research:
            check(kind in ("userMessage", "agentMessage", "reasoning"), "Unexpected action in public research")
        else:
            check(kind in ("userMessage", "agentMessage", "reasoning", "commandExecution", "fileChange",
                           "plan", "contextCompaction"), "Unsupported Cloud action")
