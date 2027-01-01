"""Minimal MCP server over stdio (JSON-RPC 2.0, one message per line).

Implements the parts of the protocol a tool server needs: initialize, ping,
tools/list, tools/call and optional panel resources. No third-party dependencies.
"""

from __future__ import annotations

import json
import os
import queue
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
        self._panel: Any = None
        self._worker_job = worker_job
        # The job-tools server gets the caller's id from the worker environment.
        # --worker instead selects the separate parent messaging server.
        self._helper_root = os.environ.get("CLI_SUBAGENTS_JOB_ID") or None
        self._client: str | None = None
        self._host = host  # the CLI that started this server, when its client name may not say
        self._neutral = neutral and not worker_job
        self._cancelled: set[Any] = set()
        # Latest cancel sequence per id, and the sequences captured at spawn by
        # requests still in flight. serve() records cancels and captures spawn
        # sequences inline, in arrival order, so a dispatch thread that starts
        # late cannot resurrect a stale cancel nor lose an in-flight one: a
        # request honors only cancels with seq greater than its spawn capture.
        self._cancel_seq: dict[Any, int] = {}
        self._pending_captures: dict[Any, dict[int, int]] = {}
        self._cancelled_lock = threading.Lock()

    def _record_cancelled(self, request_id: Any) -> None:
        if request_id is None:
            return
        try:
            with self._cancelled_lock:
                self._cancel_seq[request_id] = self._cancel_seq.get(request_id, 0) + 1
                self._cancelled.add(request_id)
        except TypeError:
            return  # an unhashable id can never match a request we are handling

    def _capture_cancel_seq(self, request_id: Any) -> int | None:
        """Register and return the id's cancel sequence at spawn (None if uncapturable)."""

        if request_id is None:
            return None
        try:
            with self._cancelled_lock:
                captured = self._cancel_seq.get(request_id, 0)
                counts = self._pending_captures.setdefault(request_id, {})
                counts[captured] = counts.get(captured, 0) + 1
                return captured
        except TypeError:
            return None

    def _release_cancel_capture(self, request_id: Any, captured: int | None) -> None:
        # Evict the id's cancel entry only when no capture remains pending
        # for the id (any pending capture, equal or older, still needs the
        # live seq to compare against — evicting resets it to 0 and the next
        # cancel would recreate a seq the pending request cannot see past)
        # and no cancel arrived after this request was spawned.
        if request_id is None or captured is None:
            return
        try:
            with self._cancelled_lock:
                counts = self._pending_captures.get(request_id)
                if counts:
                    if counts.get(captured, 0) <= 1:
                        counts.pop(captured, None)
                    else:
                        counts[captured] -= 1
                    if not counts:
                        self._pending_captures.pop(request_id, None)
                current = self._cancel_seq.get(request_id)
                pending = self._pending_captures.get(request_id, {})
                if current is not None and current == captured and not pending:
                    self._cancel_seq.pop(request_id, None)
                    self._cancelled.discard(request_id)
        except TypeError:
            return

    def _is_cancelled(self, request_id: Any, after_seq: int | None = None) -> bool:
        if request_id is None:
            return False
        try:
            with self._cancelled_lock:
                if after_seq is None:
                    return request_id in self._cancelled
                return self._cancel_seq.get(request_id, 0) > after_seq
        except TypeError:
            return False

    def _forget_cancelled(self, request_id: Any, captured: int | None = None) -> None:
        if captured is not None:
            self._release_cancel_capture(request_id, captured)
            return
        if request_id is None:
            return
        try:
            with self._cancelled_lock:
                pending = self._pending_captures.get(request_id, {})
                if not pending:
                    self._cancel_seq.pop(request_id, None)
                    self._cancelled.discard(request_id)
        except TypeError:
            return

    def handle(self, message: dict[str, Any], *, cancel_after_seq: int | None = None) -> None:
        method = message.get("method")
        request_id = message.get("id")
        if method is None:
            # A capture handed in by serve() must still be released here:
            # skipping it would strand the pending capture and block eviction.
            self._release_cancel_capture(request_id, cancel_after_seq)
            return  # a response to something we never send
        if request_id is None:
            if method == "notifications/cancelled":
                params = message.get("params")
                if isinstance(params, dict):
                    self._record_cancelled(params.get("requestId"))
            return  # notification (initialized, cancelled, ...)
        # Capture at spawn (serve passes it in); direct callers capture here.
        # Only cancels recorded after this capture are this request's: stale
        # cancels from a previous incarnation of the id never drop it, however
        # late this thread starts.
        captured = cancel_after_seq if cancel_after_seq is not None else self._capture_cancel_seq(request_id)
        try:
            if self._is_cancelled(request_id, captured):
                return  # the client already gave up on this request
            params = message.get("params") or {}
            if not isinstance(params, dict):
                raise _RpcError(-32602, "params must be an object")
            result = self._dispatch(method, params, request_id, captured)
            if self._is_cancelled(request_id, captured):
                return  # cancelled while running: never deliver the result
            self._write({"jsonrpc": "2.0", "id": request_id, "result": result})
        except _RpcError as exc:
            if not self._is_cancelled(request_id, captured):
                self._write({"jsonrpc": "2.0", "id": request_id, "error": {"code": exc.code, "message": self._text(str(exc))}})
        except Exception as exc:  # pragma: no cover - defensive
            traceback.print_exc(file=sys.stderr)
            if not self._is_cancelled(request_id, captured):
                self._write({"jsonrpc": "2.0", "id": request_id,
                             "error": {"code": -32603, "message": self._text(f"{type(exc).__name__}: {exc}")}})
        finally:
            self._release_cancel_capture(request_id, captured)

    def _text(self, text: str) -> str:
        return tools.neutral_text(text) if self._neutral else text

    def _dispatch(self, method: str, params: dict[str, Any], request_id: Any = None,
                  cancel_after_seq: int | None = None) -> Any:
        if method == "initialize":
            client = params.get("clientInfo")
            self._client = str(client.get("name")) if isinstance(client, dict) and client.get("name") else None
            capabilities: dict[str, Any] = {"tools": {"listChanged": False}}
            self._panel = None
            manager = not (self._worker_job or self._neutral or self._helper_root)
            if manager and os.getenv("CLI_SUBAGENTS_DEPTH") in (None, "", "0") and params.get("capabilities"):
                from cli_subagents.codex_panel import mcp

                if mcp.supported(params["capabilities"]):
                    self._panel = mcp.Panel()
                    capabilities["resources"] = {}
            requested = params.get("protocolVersion")
            version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[-1]
            return {
                "protocolVersion": version,
                "capabilities": capabilities,
                "serverInfo": {"name": NEUTRAL_SERVER_NAME if self._neutral else "cli-subagents", "version": __version__},
                "instructions": WORKER_INSTRUCTIONS if self._worker_job else NEUTRAL_INSTRUCTIONS if self._neutral else INSTRUCTIONS,
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            definitions = tools.definitions(self._worker_job, neutral=self._neutral)
            if self._panel is not None:
                from cli_subagents.codex_panel import mcp

                definitions = [*definitions, *mcp.TOOLS]
            return {"tools": definitions}
        if self._panel is not None and method in ("resources/list", "resources/read"):
            from cli_subagents.codex_panel import mcp

            if method == "resources/list":
                return {"resources": [mcp.RESOURCE]}
            if params.get("uri") != mcp.RESOURCE["uri"]:
                raise _RpcError(-32002, "Unknown panel resource")
            return mcp.resource()
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict):
                raise _RpcError(-32602, "arguments must be an object")
            if self._panel is not None and name in ("subagent_panel", "subagent_panel_read"):
                return self._panel.call(name, arguments)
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
            from cli_subagents import pins

            called = pins.calling(params.get("_meta") if "codex" in str(self._host or self._client).lower() else None)
            try:
                value = tools.call(str(name), arguments, progress=progress_cb, worker_job=self._worker_job,
                                   client=self._host or self._client, helper_root=self._helper_root,
                                   cancelled=lambda: self._is_cancelled(request_id, cancel_after_seq))
                is_error = False
            except tools.ToolError as exc:
                value = {"error": str(exc)}
                is_error = True
            finally:
                pins.done(called)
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
# Fixed worker pool for requests: a long subagent_wait occupies one worker, so
# the bound is well above the calls a client makes at once, and requests past
# it queue in arrival order instead of spawning a thread each.
MAX_REQUEST_WORKERS = 8


def serve(stdin=None, stdout=None, worker_job: str | None = None, *, host: str | None = None,
          neutral: bool = False) -> None:
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    lock = threading.Lock()

    def write(message: dict[str, Any]) -> None:
        data = (json.dumps(message, ensure_ascii=False, default=str) + "\n").encode("utf-8", "replace")
        with lock:
            stdout.write(data)
            stdout.flush()

    server = Server(write, worker_job, host=host, neutral=neutral)
    work: queue.Queue = queue.Queue()
    # Set once serve() stops waiting at end of input: workers then drop queued
    # requests instead of starting them after serve() has returned. Requests
    # already running finish, as they did under the per-request joins.
    stopping = threading.Event()

    def worker_loop() -> None:
        while True:
            item = work.get()
            try:
                if item is None:
                    return
                message, captured = item
                if stopping.is_set():
                    server._release_cancel_capture(message.get("id"), captured)
                    continue
                server.handle(message, cancel_after_seq=captured)
            except Exception:  # handle() reports its own errors; never lose a worker
                pass
            finally:
                work.task_done()

    workers = [threading.Thread(target=worker_loop, daemon=True, name=f"csa-mcp-{index}")
               for index in range(MAX_REQUEST_WORKERS)]
    for worker in workers:
        worker.start()
    for raw in stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):  # not JSON, a number too long to read, or nested too deep
            write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        batch = message if isinstance(message, list) else [message]
        for item in batch:
            if isinstance(item, dict):
                if item.get("method") == "notifications/cancelled" and item.get("id") is None:
                    # Recorded inline, in arrival order: the sequence, not the
                    # dispatch thread's start time, decides which request a
                    # cancel belongs to.
                    params = item.get("params")
                    if isinstance(params, dict):
                        server._record_cancelled(params.get("requestId"))
                    continue
                # No method: handle() ignores the frame, so registering a
                # capture for it would only leak a pending entry.
                captured = server._capture_cancel_seq(item.get("id")) if item.get("method") is not None else None
                if item.get("method") in ("ping", "initialize") and item.get("id") is not None:
                    # Trivial and order-free: answer inline so a pool full of
                    # long waits cannot starve ping (it answered instantly
                    # under the old thread-per-request serve).
                    server.handle(item, cancel_after_seq=captured)
                    continue
                work.put((item, captured))
    # End of input: give queued and running calls a bounded grace to deliver
    # their responses, as the per-request joins did, then stop the workers.
    drained = threading.Event()

    def note_drained() -> None:
        work.join()
        drained.set()

    threading.Thread(target=note_drained, daemon=True, name="csa-mcp-drain").start()
    drained.wait(timeout=SHUTDOWN_JOIN_SECONDS)
    stopping.set()
    for _ in workers:
        work.put(None)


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
