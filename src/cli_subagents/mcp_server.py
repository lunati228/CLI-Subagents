"""Minimal MCP server over stdio (JSON-RPC 2.0, one message per line).

Implements the parts of the protocol a tool server needs: initialize, ping,
tools/list and tools/call. No third-party dependencies.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import traceback
from typing import Any, Callable

from cli_subagents import __version__, tools

SUPPORTED_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
INSTRUCTIONS = (
    "Start jobs on another account or in another CLI, with the same MCP servers, plugins, skills and instructions "
    "as your main setup. For your session's own account, use the native Agent tool in Claude Code, "
    "spawn_agent in Codex, or invoke_subagent in Antigravity. In Claude Code, see the cli-subagents skill "
    "for starting and watching these jobs from Bash. Elsewhere, start jobs with subagent_start, then call "
    "subagent_wait, which returns when a job finishes "
    "or a subagent sends a message or question. Answer or send follow-ups with subagent_message. "
    "subagent_accounts shows which accounts are ready."
)


WORKER_INSTRUCTIONS = (
    "Tools to talk to the main session that started you: send progress notes, ask a blocking question "
    "when you can't decide something yourself, and read follow-up instructions it sent."
)
# For a worker that may start helpers and must not see the product name (see tools.neutralize).
NEUTRAL_INSTRUCTIONS = (
    "Start helper subagents for parts of your task: subagent_start with a complete task, then subagent_wait, "
    "which returns when a helper finishes or sends a message or question. subagent_peek looks at a helper "
    "without disturbing it, subagent_message answers or follows up, subagent_result gives the final answer."
)
NEUTRAL_SERVER_NAME = "subagents"


class Server:
    def __init__(self, write: Callable[[dict[str, Any]], None], worker_job: str | None = None, *,
                 host: str | None = None, neutral: bool = False) -> None:
        self._write = write
        self._worker_job = worker_job
        # The job-tools server gets the caller's id from the worker environment.
        # --worker instead selects the separate parent messaging server.
        self._helper_root = os.environ.get("CLI_SUBAGENTS_JOB_ID") or None
        self._client: str | None = None
        self._host = host  # the CLI that started this server, when its client name may not say
        self._neutral = neutral and not worker_job
        self._cancelled: set[Any] = set()
        self._cancelled_lock = threading.Lock()

    def _record_cancelled(self, request_id: Any) -> None:
        if request_id is None:
            return
        try:
            with self._cancelled_lock:
                self._cancelled.add(request_id)
        except TypeError:
            return  # an unhashable id can never match a request we are handling

    def _is_cancelled(self, request_id: Any) -> bool:
        if request_id is None:
            return False
        try:
            with self._cancelled_lock:
                return request_id in self._cancelled
        except TypeError:
            return False

    def _forget_cancelled(self, request_id: Any) -> None:
        # Evict when the dispatch completes: the set then holds only ids of
        # requests still in flight (plus cancels that arrive before theirs),
        # and a client reusing the id is answered normally.
        if request_id is None:
            return
        try:
            with self._cancelled_lock:
                self._cancelled.discard(request_id)
        except TypeError:
            return

    def handle(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        request_id = message.get("id")
        if method is None:
            return  # a response to something we never send
        if request_id is None:
            if method == "notifications/cancelled":
                params = message.get("params")
                if isinstance(params, dict):
                    self._record_cancelled(params.get("requestId"))
            return  # notification (initialized, cancelled, ...)
        try:
            # New request = new intent for this id: discard any stale entry
            # left by a previous incarnation (a cancel processed after
            # _forget_cancelled evicted the completed request) before the
            # pre-dispatch check, so the first reuse is not silently dropped.
            # A cancel arriving from here on is in flight and still honored.
            self._forget_cancelled(request_id)
            if self._is_cancelled(request_id):
                return  # the client already gave up on this request
            params = message.get("params") or {}
            if not isinstance(params, dict):
                raise _RpcError(-32602, "params must be an object")
            result = self._dispatch(method, params, request_id)
            if self._is_cancelled(request_id):
                return  # cancelled while running: never deliver the result
            self._write({"jsonrpc": "2.0", "id": request_id, "result": result})
        except _RpcError as exc:
            if not self._is_cancelled(request_id):
                self._write({"jsonrpc": "2.0", "id": request_id, "error": {"code": exc.code, "message": self._text(str(exc))}})
        except Exception as exc:  # pragma: no cover - defensive
            traceback.print_exc(file=sys.stderr)
            if not self._is_cancelled(request_id):
                self._write({"jsonrpc": "2.0", "id": request_id,
                             "error": {"code": -32603, "message": self._text(f"{type(exc).__name__}: {exc}")}})
        finally:
            self._forget_cancelled(request_id)

    def _text(self, text: str) -> str:
        return tools.neutral_text(text) if self._neutral else text

    def _dispatch(self, method: str, params: dict[str, Any], request_id: Any = None) -> Any:
        if method == "initialize":
            client = params.get("clientInfo")
            self._client = str(client.get("name")) if isinstance(client, dict) and client.get("name") else None
            requested = params.get("protocolVersion")
            version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[-1]
            return {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": NEUTRAL_SERVER_NAME if self._neutral else "cli-subagents", "version": __version__},
                "instructions": WORKER_INSTRUCTIONS if self._worker_job else NEUTRAL_INSTRUCTIONS if self._neutral else INSTRUCTIONS,
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": tools.definitions(self._worker_job, neutral=self._neutral)}
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict):
                raise _RpcError(-32602, "arguments must be an object")
            token = (params.get("_meta") or {}).get("progressToken") if isinstance(params.get("_meta"), dict) else None
            progress_cb = None
            if token is not None:
                def progress_fn(count: int, message: str) -> None:
                    self._write({
                        "jsonrpc": "2.0",
                        "method": "notifications/progress",
                        "params": {"progressToken": token, "progress": count, "message": self._text(message)},
                    })

                progress_cb = progress_fn
            try:
                value = tools.call(str(name), arguments, progress=progress_cb, worker_job=self._worker_job,
                                   client=self._host or self._client, helper_root=self._helper_root,
                                   cancelled=lambda: self._is_cancelled(request_id))
                is_error = False
            except tools.ToolError as exc:
                value = {"error": str(exc)}
                is_error = True
            if self._neutral:
                value = tools.neutralize(value)
            return {
                "content": [{"type": "text", "text": json.dumps(value, indent=2, ensure_ascii=False, default=str)}],
                "isError": is_error,
            }
        raise _RpcError(-32601, f"method not found: {method}")


class _RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


# How long serve() waits at end of input for calls still running before it returns.
SHUTDOWN_JOIN_SECONDS = 5


def serve(stdin=None, stdout=None, worker_job: str | None = None, *, host: str | None = None,
          neutral: bool = False) -> None:
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    lock = threading.Lock()

    def write(message: dict[str, Any]) -> None:
        data = (json.dumps(message, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        with lock:
            stdout.write(data)
            stdout.flush()

    server = Server(write, worker_job, host=host, neutral=neutral)
    threads: list[threading.Thread] = []
    for raw in stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        batch = message if isinstance(message, list) else [message]
        for item in batch:
            if isinstance(item, dict):
                thread = threading.Thread(target=server.handle, args=(item,), daemon=True)
                thread.start()
                threads.append(thread)
        threads = [thread for thread in threads if thread.is_alive()]
    for thread in threads:
        thread.join(timeout=SHUTDOWN_JOIN_SECONDS)


def main(worker_job: str | None = None, *, host: str | None = None, neutral: bool = False) -> int:
    # Variables the worker's CLI passed on that the real environment doesn't have (see
    # runtimes.antigravity._restored_env): the jobs this server starts must not inherit them.
    for key in os.environ.pop("CLI_SUBAGENTS_UNSET_ENV", "").split(","):
        if key.strip():
            os.environ.pop(key.strip(), None)
    if worker_job is None and not os.environ.get("CLI_SUBAGENTS_JOB_ID"):
        tools.startup()
    serve(worker_job=worker_job, host=host, neutral=neutral)
    return 0
