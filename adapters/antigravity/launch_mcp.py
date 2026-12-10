#!/usr/bin/env python
"""Start the MCP server with a fresh per-launch runtime identity (AGY-14).

The runtime identity is generated in memory on every launch and exported via
the environment; it is distinct from the persistent installation signing key
(broker-secret.bin) and from every previous launch. The server passes its
environment to AGY, and AGY passes its environment to the hook and broker
children, so the hook (issue_approval) and broker (consume_approval) see this
launch's identity. If a child were spawned without it, runtime_secret_hash()
fails closed and the approval is denied rather than matched cross-launch.
"""

from __future__ import annotations

import os

from broker_security import new_runtime_secret


def main() -> None:
    os.environ["ANTIGRAVITY_BRIDGE_RUNTIME_SECRET"] = new_runtime_secret()
    from mcp_server import mcp

    mcp.run("stdio")


if __name__ == "__main__":
    main()
