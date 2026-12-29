# CLI Subagents panel in Codex

Open **CLI Subagents** from a conversation’s side panel if your host lists it. You can also ask Codex to open `subagent_panel` when the tool is available.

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

Checked 2026-12-29. The local Codex CLI package was 0.177.3. The [Codex status line](https://learn.chatgpt.com/docs/config-file/config-reference) accepts a list of footer items. For an interactive view CSA uses [OpenAI’s thread entrypoint](https://github.com/openai/mcp-extensions/blob/main/docs/spec.md#thread-entrypoint) and the [MCP Apps handshake](https://github.com/modelcontextprotocol/ext-apps/blob/main/specification/2026-01-26/apps.mdx). The server exposes the panel only to managers whose client advertises `io.modelcontextprotocol/ui` with `text/html;profile=mcp-app`. The [host bridge](https://developers.openai.com/plugins/build/chatgpt-ui) handles refreshes. The implementation uses the Python standard library and browser APIs. No SDK code was copied.

The baseline `7112e59` had no Codex panel. On Windows with Python 3.12, Node 24 and Chrome 159, the [unit tests](../tests/test_codex_panel.py) passed, including 250 generated job IDs. The [browser test](../tests/test_codex_panel_browser.cjs) drove both commands with disposable local data. It checked the dark companion at 980 and 320 pixels and a simulated light MCP Apps host at 540 pixels. Three active jobs became two on the next poll. The stale reservation stayed separate. A missing usage cache left a damaged job untouched. An open detail recovered from a failed read and showed the same failure as the list. No live provider or desktop session was used.

Run from the repository root with `src` and `tests` on `PYTHONPATH`. The optional browser test needs Playwright available to Node and an installed Chrome. Pass an existing output directory to keep screenshots.

```sh
python -m unittest -v test_codex_panel
node tests/test_codex_panel_browser.cjs
```

A live desktop check still needs a host that advertises MCP Apps and forwards UI metadata. Open the thread panel, compare the session view with `csa jobs --json --include-remote --all --session <host-id>` and verify the host reports the right session.
