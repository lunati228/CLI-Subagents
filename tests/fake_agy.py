"""Stand-in for `agy --output-format stream-json --print=...` used by the tests.

  FAKE_AGY_SCENARIO  success (default) | quota | third_party_quota | reject_model_resume | replace_model_resume |
                    login_prompt | denied | success_exit_1 |
                    success_pause | success_quota | success_auth |
                    early_auth (stdout events, then the login prompt; keeps running)
  FAKE_AGY_LIMITED   comma-separated account folder names (HOME basenames) that report a quota error
  FAKE_AGY_TOOLS     JSON list of tool calls ({"name", "args"}) the "model" makes (a task line
                     "FAKE_AGY_TOOLS: <JSON>" overrides it for that job). Like agy, the fake
                     runs every PreToolUse hook in HOME/.gemini/config/hooks.json for each call and
                     lists the decisions in its answer ("<name>: <decision>").
  FAKE_AGY_CONVERSATION  the id a new conversation reports (default conv-1)
  FAKE_AGY_MCP_ENV   JSON object. When set, an approved call_mcp_tool really runs: the fake starts that
                     server from HOME/.gemini/config/mcp_config.json (command, args, env) like agy, with its
                     own environment minus CLI_SUBAGENTS_* plus these variables (so tests can point nested
                     runners at fake binaries), calls the tool over stdio and adds a line
                     "mcp <server>/<tool>: <JSON result>" to its answer. "$JOB" in the arguments is the job id
                     the last subagent_start returned.
  FAKE_AGY_MCP_BARRIER  return the worker's MCP config, waiting for this file if the task asks to wait
  A task line "FAKE_AGY_STEER: <file>" makes the model wait (up to 20 s) for that file to appear, then run the
                     PreInvocation hooks like agy does before a model call: each injected user message is
                     reported as a user_input step and repeated in the answer ("told: <text>").
                     FAKE_AGY_DROP_STEER=1 ignores what the hooks inject.
  FAKE_AGY_REVIEW    the answer the fake gives as a reviewer (a plan-mode run whose prompt starts like
                     the review gate's prompt); default: allow, low risk.

Like agy, it treats SSH_CONNECTION as "store the login in a file under HOME": then a
missing `.gemini/antigravity-cli/antigravity-oauth-token` under HOME (USERPROFILE on
Windows) makes it print the headless login prompt on stderr and wait, as agy does.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

TOKEN = Path(".gemini") / "antigravity-cli" / "antigravity-oauth-token"
REVIEW_PROMPT = "You are a security reviewer"


def emit(event):
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def wait_for_login():
    sys.stderr.write("Authentication required. Please visit the URL to log in:\n")
    sys.stderr.write("https://accounts.google.com/o/oauth2/auth?fake=1\n")
    sys.stderr.flush()
    time.sleep(60)  # agy waits for a code until --print-timeout
    return 1


def run_hooks(home, call, conversation, step):
    """Run each PreToolUse hook command like agy does; return the last decision."""

    path = home / ".gemini" / "config" / "hooks.json"
    try:
        sets = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "no-hooks"
    payload = {
        "toolCall": call, "stepIdx": step, "conversationId": conversation, "workspacePaths": [os.getcwd().replace("\\", "/")],
        "artifactDirectoryPath": str(home / ".gemini" / "antigravity-cli" / "brain" / conversation).replace("\\", "/"),
        "transcriptPath": "", "modelName": "gemini-test",
    }
    decision = "allow"
    for hook_set in sets.values():
        for entry in (hook_set or {}).get("PreToolUse") or []:
            for hook in entry.get("hooks") or []:
                try:
                    done = subprocess.run(
                        hook["command"], shell=True, input=json.dumps(payload), capture_output=True, text=True,
                        timeout=hook.get("timeout", 30), cwd=str(path.parent),
                    )
                    answer = json.loads(done.stdout) if done.returncode == 0 else {"decision": "hook-error"}
                except (subprocess.TimeoutExpired, ValueError):
                    answer = {"decision": "hook-error"}
                decision = answer.get("decision") or "?"
                if decision == "deny":
                    return decision
    return decision


def before_model_call(home, conversation, number):
    """Run the PreInvocation hooks; the user messages they inject."""

    sets = json.loads((home / ".gemini" / "config" / "hooks.json").read_text(encoding="utf-8"))
    payload = {"hookEventName": "PreInvocation", "invocationNum": number, "conversationId": conversation,
               "rootConversationId": conversation}
    told = []
    for hook_set in sets.values():
        for hook in (hook_set or {}).get("PreInvocation") or []:
            done = subprocess.run(hook["command"], shell=True, input=json.dumps(payload), capture_output=True, text=True,
                                  encoding="utf-8", timeout=hook.get("timeout", 30))
            told += [step["userMessage"] for step in json.loads(done.stdout).get("injectSteps") or []]
    return [] if os.environ.get("FAKE_AGY_DROP_STEER") else told


def call_mcp(home, args, state):
    """One MCP round trip like agy's: start the configured server, initialize, call the tool, stop it."""

    servers = json.loads((home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))["mcpServers"]
    entry = servers.get(args.get("ServerName"))
    if not entry:
        return {"error": f"no MCP server named {args.get('ServerName')}"}
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("CLI_SUBAGENTS_")}
    env.update(json.loads(os.environ["FAKE_AGY_MCP_ENV"]))
    env.update(entry.get("env") or {})
    arguments = json.loads(json.dumps(args.get("Arguments") or {}).replace("$JOB", state.get("job") or ""))
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "jetski"}, "capabilities": {}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": args.get("ToolName"), "arguments": arguments}},
    ]
    # Like agy, keep the server's stdin open until the answer arrives (a long wait runs in a thread).
    server = subprocess.Popen([entry["command"], *entry.get("args", [])], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, encoding="utf-8", env=env)
    try:
        server.stdin.write("".join(json.dumps(item) + "\n" for item in requests))
        server.stdin.flush()
        for line in server.stdout:
            message = json.loads(line)
            if message.get("id") == 1:
                state["server_info"] = message.get("result", {})
            if message.get("id") == 2:
                if "error" in message:
                    return {"rpc_error": message["error"]}
                value = json.loads(message["result"]["content"][0]["text"])
                if args.get("ToolName") == "subagent_start" and isinstance(value, dict) and value.get("job_id"):
                    state["job"] = value["job_id"]
                return value
        return {"error": "no answer", "stderr": server.stderr.read()[-500:]}
    finally:
        server.stdin.close()
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            server.kill()


def main():
    argv = sys.argv[1:]
    if argv == ["--version"]:
        print("1.5.22")  # tests that exercise the usage command inject their own responses
        return 0
    record = os.environ.get("FAKE_CLAUDE_RECORD")
    prompt = next((item[len("--print="):] for item in argv if item.startswith("--print=")), "")
    reviewer = prompt.startswith(REVIEW_PROMPT)
    if record:
        with open(record, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": argv, "env": dict(os.environ), "stdin": "", "cwd": os.getcwd(), "reviewer": reviewer}) + "\n")
    home = Path(os.environ.get("USERPROFILE" if os.name == "nt" else "HOME") or os.environ.get("HOME") or ".")
    account_home = (home / TOKEN).parent.resolve().parents[1]
    if os.environ.get("FAKE_AGY_SCENARIO") == "login_prompt":
        return wait_for_login()
    scenario = os.environ.get("FAKE_AGY_SCENARIO")
    if scenario in ("early_auth",):
        # Output already written, then the missing-login prompt on stderr.
        emit({"event": "init", "conversation_id": "conv-early", "init": {"model": "gemini-test", "tools": []}})
        emit({"event": "step_update", "step_update": {"conversation_id": "conv-early", "step_index": 90, "state": "DONE", "step_type": "agent_response", "text_delta": "partial done"}})
        return wait_for_login()
    if os.environ.get("SSH_CONNECTION") and not (home / TOKEN).is_file():
        return wait_for_login()
    new_conversation = os.environ.get("FAKE_AGY_CONVERSATION") or "conv-1"
    conversation = argv[argv.index("--conversation") + 1] if "--conversation" in argv else new_conversation
    emit({"event": "init", "conversation_id": conversation, "init": {"model": "gemini-test", "permission_mode": "request-review", "tools": ["a", "b"]}})
    emit({"event": "step_update", "step_update": {"conversation_id": conversation, "step_index": 0, "state": "DONE", "step_type": "user_input"}})
    barrier = os.environ.get("FAKE_AGY_MCP_BARRIER")
    if barrier and prompt.endswith("read MCP after the other job"):
        deadline = time.monotonic() + 20
        while not Path(barrier).exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    if barrier:
        servers = json.loads((home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))["mcpServers"]
        emit({"event": "result", "result": {"status": "SUCCESS", "response": json.dumps(servers)}})
        return 0
    if reviewer:
        answer = os.environ.get("FAKE_AGY_REVIEW") or '{"decision":"allow","risk":"low","reason":"fake reviewer says fine"}'
        emit({"event": "result", "result": {"conversation_id": "review-1", "status": "SUCCESS", "response": answer + "\n", "num_turns": 1}})
        return 0
    if scenario == "reject_model_resume" and "--conversation" in argv:
        emit({"event": "result", "result": {"conversation_id": "unexpected-session", "status": "ERROR",
                                           "error": "The requested model cannot load Opus thinking blocks"}})
        return 1
    if scenario == "replace_model_resume" and "--conversation" in argv:
        emit({"event": "result", "result": {"conversation_id": "unexpected-session", "status": "SUCCESS",
                                           "response": "New conversation started"}})
        return 0
    limited = [name for name in (os.environ.get("FAKE_AGY_LIMITED") or "").split(",") if name]
    if scenario == "third_party_quota":
        emit({"event": "result", "result": {"conversation_id": conversation, "status": "ERROR",
                                           "response": "Third-party quota reached. Resets in 147h42m"}})
        return 1
    if os.environ.get("FAKE_AGY_SCENARIO") == "quota" or account_home.name in limited:
        emit({"event": "step_update", "step_update": {"conversation_id": conversation, "step_index": 1, "state": "DONE", "step_type": "agent_response", "text_delta": "half done on " + account_home.name}})
        emit({"event": "result", "result": {"conversation_id": conversation, "status": "ERROR", "error": "Baseline model quota reached"}})
        return 1
    if os.environ.get("FAKE_AGY_SCENARIO") == "denied":
        sys.stderr.write('jetski: no output produced - a tool required the "command" permission that headless mode cannot prompt for, so it was auto-denied.\n')
        emit({"event": "step_update", "step_update": {"conversation_id": conversation, "step_index": 2, "state": "ERROR", "step_type": "tool", "tool_name": "run_command"}})
        emit({"event": "result", "result": {"conversation_id": conversation, "status": "SUCCESS", "response": "", "denied_actions": [{"action": "command", "display_name": "RunCommand"}]}})
        return 0
    decisions = []
    mcp_lines = []
    state = {}
    # Task lines "FAKE_AGY_SLEEP: <seconds>" and "FAKE_AGY_TOOLS: [...]" give one job its own pace and
    # calls (the load test runs many at once).
    pause = next((line.split(":", 1)[1] for line in prompt.splitlines() if line.startswith("FAKE_AGY_SLEEP:")), None)
    if pause:
        time.sleep(float(pause))
    own = next((line.split(":", 1)[1] for line in prompt.splitlines() if line.startswith("FAKE_AGY_TOOLS:")), None)
    for step, call in enumerate(json.loads(own or os.environ.get("FAKE_AGY_TOOLS") or "[]"), start=2):
        emit({"event": "step_update", "step_update": {"conversation_id": conversation, "step_index": step, "state": "ACTIVE", "step_type": "tool", "tool_name": call["name"], "tool_info": {"name": call["name"], "parameters": call.get("args") or {}}}})
        decision = run_hooks(home, call, conversation, step)
        decisions.append(f"{call['name']}: {decision}")
        if call["name"] == "call_mcp_tool" and decision in ("auto_approve", "allow") and os.environ.get("FAKE_AGY_MCP_ENV"):
            value = call_mcp(home, call.get("args") or {}, state)
            mcp_lines.append(f"mcp {call['args'].get('ServerName')}/{call['args'].get('ToolName')}: {json.dumps(value)}")
    steer = next((line.split(":", 1)[1].strip() for line in prompt.splitlines() if line.startswith("FAKE_AGY_STEER:")), None)
    if steer:
        deadline = time.monotonic() + 20
        while not Path(steer).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        for index, text in enumerate(before_model_call(home, conversation, 1), start=50):
            emit({"event": "step_update", "step_update": {"conversation_id": conversation, "step_index": index, "state": "DONE", "step_type": "user_input"}})
            mcp_lines.append(f"told: {text}")
    emit({"event": "step_update", "step_update": {"conversation_id": conversation, "step_index": 1, "state": "ACTIVE", "step_type": "tool_call"}})
    emit({"event": "step_update", "step_update": {"conversation_id": conversation, "step_index": 90, "state": "ACTIVE", "step_type": "agent_response", "text_delta": "gemini "}})
    emit({"event": "step_update", "step_update": {"conversation_id": conversation, "step_index": 90, "state": "DONE", "step_type": "agent_response", "text_delta": "done"}})
    response = "gemini done\n" + "".join(line + "\n" for line in decisions + mcp_lines)
    emit({"event": "result", "result": {"conversation_id": conversation, "status": "SUCCESS", "response": response, "num_turns": 1}})
    scenario = os.environ.get("FAKE_AGY_SCENARIO", "success")
    if scenario == "success_pause":
        time.sleep(120)
    if scenario in ("success_exit_1", "success_quota", "success_auth"):
        sys.stderr.write({"success_exit_1": "late CLI failure\n", "success_quota": "quota reached\n",
                          "success_auth": "Unauthenticated\n"}[scenario])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
