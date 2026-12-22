"""PreInvocation hook of an Antigravity worker: `<python> -I <path>/agy_steer.py`.

agy runs it before every model call. When the main session sent the running job a
message, the hook adds it to the conversation as a user message, so the worker reads
it at its next step instead of after its whole turn. Nothing new prints `{}`.

It runs on every step, so it looks for the message file before it imports anything
of csa. Any failure prints `{}` too: a message agy didn't report as added stays unread,
and the runner delivers it as a follow-up turn.
"""

import json
import os
import sys

INBOX_ENV = "CLI_SUBAGENTS_INBOX"


def steps(payload, channel):
    """The injectSteps for this model call; empty when there is nothing new.

    One user message per inbox entry: agy reports each as a step, and the runner counts those.
    """

    root = payload.get("rootConversationId")
    if root and root != payload.get("conversationId"):
        return []  # a subagent the worker started: the message is for the worker
    from pathlib import Path

    here = Path(__file__).resolve().parent
    sys.path[:] = [entry for entry in sys.path if Path(entry or ".").resolve() != here]
    sys.path.insert(0, str(here.parent))
    folder = Path(channel)
    # HOME is the worker's own here, so csa's folder comes from the channel: <home>/jobs/<job>/channel.
    os.environ["CLI_SUBAGENTS_HOME"] = str(folder.parents[2])
    from cli_subagents import messages

    return [{"userMessage": text} for text in messages.texts_for_hook(folder.parent.name)]


def main():
    answer = {}
    try:
        channel = os.environ.get(INBOX_ENV)
        if channel and not os.environ.get("AGY_REVIEW_ROLE") and os.path.isfile(os.path.join(channel, "inbox.jsonl")):
            payload = json.loads(sys.stdin.buffer.read() or b"{}")
            found = steps(payload, channel) if isinstance(payload, dict) else []
            if found:
                answer = {"injectSteps": found}
    except Exception:
        answer = {}
    sys.stdout.write(json.dumps(answer))


if __name__ == "__main__":
    main()
