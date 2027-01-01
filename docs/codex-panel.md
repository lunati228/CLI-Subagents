# CLI Subagents panel in Codex

Click **CLI Subagents** in the Codex sidebar to open the full panel, or choose **CLI Subagents** from a thread’s content tabs to keep the conversation in view. Neither shortcut needs a prompt or a browser. Codex decides which shortcuts appear. If your client supports only inline apps, you can still ask Codex to open `subagent_panel`.

For the [Codex plugin from this marketplace](hosts.md#codex), you can also try this desktop shortcut in a launcher that handles `codex://` links.

```text
codex://plugins/cli-subagents@cli-subagents/app/subagent_panel
```

The [desktop link](https://github.com/openai/mcp-extensions/blob/main/docs/spec.md#deep-links) names the plugin, marketplace and tool. It needs no token or session ID. It requires a desktop app that recognizes the installed plugin and its global entrypoint. A standalone MCP server registration may lack that plugin identity.

If the host lacks MCP Apps support, run `csa panel` in a terminal on the computer that stores the jobs. It opens the same view in your browser. Leave the terminal running. Press Ctrl+C to stop it.

- **Agents** opens on **This session** when CSA knows the host ID. A terminal outside the session can use `csa panel --session <host-id>`. Without an ID, choose **All** explicitly. It shows active jobs and recent history across sessions. A shared checkout never establishes ownership.
- Open a row for the job ID, requested and reported model and effort, and recent tool names. Each continuation has its own row. Remote jobs carry a location badge. **Status unknown** means you should check the original job before starting more work.
- **Usage** shows the last cached account readings and limits across sessions. If the cache is missing or predates your configuration, **Usage pending** appears. Run `csa usage --json --refresh` in a terminal to get new readings. The panel only rereads the cache.
- **Spend** separates billed amounts from API estimates for the selected jobs. Unknown prices stay unknown. Native Codex sessions outside CSA and subscription charges are excluded.

The panel reads the feeds behind `csa jobs --json --include-remote --all` and `csa peek --json`. Jobs refresh every 10 seconds, open active jobs every 4 seconds and usage every 30 seconds. Hidden tabs pause polling. The panel cannot launch, pause, resume or cancel jobs.

## Privacy

The panel shows short job titles and account labels. Keep secrets out of those fields. It omits raw prompts, messages, tool arguments, results and checkout fields. On an MCP Apps host the view data travels through the host in tool result metadata. The model-facing text only reports panel status. Open it in a trusted host.

The browser companion listens on a random port on `127.0.0.1` and exits after 30 minutes without a successful read. `csa panel --no-open` prints a private link. Anyone on this computer with the link can read the panel while it runs, so keep it out of chats and logs. The page removes the access token from the address bar. Use the panel’s refresh button. After a browser reload, reopen the link or restart the command.

## Host support and checks

CSA registers both [OpenAI entrypoints](https://github.com/openai/mcp-extensions/blob/main/docs/spec.md#mcp-app-entrypoints) on `subagent_panel` (spec checked 2027-01-01). Either shortcut calls the same tool with `{}`. Inline calls still use the same [MCP Apps handshake](https://github.com/modelcontextprotocol/ext-apps/blob/main/specification/2026-01-26/apps.mdx). The server exposes the panel only to managers whose client advertises `io.modelcontextprotocol/ui` with `text/html;profile=mcp-app`. The [host bridge](https://developers.openai.com/plugins/build/chatgpt-ui) handles refreshes. The implementation uses the Python standard library and browser APIs. No SDK code was copied.

The [registration test](../tests/test_panel_registration.py) checks the entrypoints over stdio. The [browser test](../tests/test_codex_panel_browser.cjs) drives the same server with disposable jobs in a simulated host. It checks that a panel without a session ID waits for **All** before reading jobs and that a thread with an ID starts with just its own jobs. It also checks the browser companion, polling and recovery after a failed read.

Run from the repository root with `src` and `tests` on `PYTHONPATH`. The optional browser test needs Playwright available to Node and an installed Chrome. Pass an existing output directory to keep screenshots.

```sh
python -m unittest -v test_codex_panel test_panel_registration
node tests/test_codex_panel_browser.cjs
```

Sidebar placement and desktop link handling still need a live Codex check. Try each shortcut with the plugin enabled. In a thread, compare **This session** with `csa jobs --json --include-remote --all --session <host-id>`. If no ID reaches CSA, the panel should wait for **All** before listing jobs.
