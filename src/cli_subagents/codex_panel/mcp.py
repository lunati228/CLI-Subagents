"""MCP Apps adapter for clients that advertise the HTML extension."""

from __future__ import annotations

import secrets
import threading
from importlib.resources import files
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .data import Feed


MIME = "text/html;profile=mcp-app"
RESOURCE = {"uri": "ui://cli-subagents/panel-v1.html", "name": "CLI Subagents", "mimeType": MIME}
_HINTS = {"readOnlyHint": True, "openWorldHint": False, "destructiveHint": False}
TOOLS = [
    {
        "name": "subagent_panel", "title": "CLI Subagents",
        "description": "Open the read-only CLI Subagents panel to inspect jobs, cached usage and spend.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": _HINTS,
        "_meta": {"ui": {"resourceUri": RESOURCE["uri"], "visibility": ["model"]},
                  "openai/ui": {"entrypoints": [{"type": "global"}, {"type": "thread"}]}},
    },
    {
        "name": "subagent_panel_read", "description": "Refresh the open panel.",
        "inputSchema": {
            "type": "object", "additionalProperties": False, "required": ["panel", "view"],
            "properties": {
                "panel": {"type": "string"}, "view": {"enum": ["jobs", "usage", "detail"]},
                "scope": {"enum": ["session", "all"]}, "job": {"type": "string"},
            },
        },
        "annotations": _HINTS,
        "_meta": {"ui": {"visibility": ["app"]}},
    },
]


def supported(capabilities: Any) -> bool:
    extensions = capabilities.get("extensions") if isinstance(capabilities, dict) else None
    ui = extensions.get("io.modelcontextprotocol/ui") if isinstance(extensions, dict) else None
    types = ui.get("mimeTypes") if isinstance(ui, dict) else None
    return isinstance(types, list) and MIME in types


def html(nonce: str = "") -> str:
    root = files(__package__)
    template = root.joinpath("index.html").read_text(encoding="utf-8")
    return (template.replace("{{nonce}}", nonce)
            .replace("{{css}}", root.joinpath("panel.css").read_text(encoding="utf-8"))
            .replace("{{script}}", root.joinpath("panel.js").read_text(encoding="utf-8")))


def resource() -> dict:
    return {"contents": [{
        **RESOURCE, "text": html(),
        "_meta": {"ui": {"csp": {"connectDomains": [], "resourceDomains": []}},
                  "openai/ui": {"availableDisplayModes": ["inline", "fullscreen"], "preferredDisplayMode": "inline"}},
    }]}


class Panel:
    """One MCP connection may have several independent open views."""

    def __init__(self) -> None:
        self._views: dict[str, Feed] = {}
        self._lock = threading.Lock()

    def call(self, name: str, arguments: dict) -> dict:
        try:
            if name == "subagent_panel" and not arguments:
                from .data import Feed

                view = Feed()
                panel = secrets.token_urlsafe(24)
                with self._lock:
                    if len(self._views) >= 16:
                        del self._views[next(iter(self._views))]
                    self._views[panel] = view
                data = {"panel": panel, **view.read({"view": "init"})}
                text = "CLI Subagents panel ready. If hidden, open CLI Subagents from the sidebar or thread tabs."
            elif name == "subagent_panel_read":
                request = arguments.copy()
                with self._lock:
                    view = self._views[request.pop("panel")]
                if request.get("view") not in ("jobs", "usage", "detail"):
                    raise ValueError("Invalid view")
                data = view.read(request)
                text = "Panel updated."
            else:
                raise ValueError("Invalid request")
        except Exception:  # noqa: BLE001 - shield the MCP transcript from arbitrary backend errors
            # Never include paths, raw records or exception messages in the transcript.
            return {"isError": True, "content": [{"type": "text", "text": "Panel unavailable. Reopen CLI Subagents."}]}
        return {"content": [{"type": "text", "text": text}], "_meta": {"panelData": data}}
