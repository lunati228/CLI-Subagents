"""Properties of handing the main session's MCP servers to a worker of another CLI.

Rules: a secret in a server's settings never reaches a command line, a written config or a warning; a server the
user didn't approve, or turned off, is never shared; and what is shared arrives unchanged.
"""

import json
import re
import tomllib
import unittest

from helpers import TempHome
from prop import prop
from cli_subagents import mcp_translate

TOKEN_VARIABLE = "EXAMPLE_API_TOKEN"


def plain_text(g):
    return g.text() + (g.choice(("\x00", "\x1b", "\x7f")) if g.boolean(0.2) else "")


class SecretProperties(TempHome):
    """67bf658 CLI-3 and the "values never on the command line" rule of the first translator."""

    def leaky(self, g, secret):
        """A server whose secret can only travel in the open: it must not be shared with Codex."""

        name = g.choice(("--api-key", "--token", "--client-secret", "--header", "-H"))
        variable = g.choice(("SERVICE_TOKEN", "API_KEY", "DB_PASSWORD"))
        args = g.choice((
            [name, secret], [f"--auth-token={secret}"], ["--header", f"X-Key: {secret}"], ["-e", f"{variable}={secret}"],
            [f"{variable}={secret}", "server"], [f"https://user:{secret}@example.test/mcp"],
            [f"https://{secret}@example.test/mcp"], [f"https://example.test/mcp?k={secret}"],
            [f"x${{{TOKEN_VARIABLE}}}"], None))
        if args is not None:
            return {"command": "tool", "args": [*g.list(g.word, 0, 2), *args, *g.list(g.word, 0, 2)]}
        return {"type": "http", "url": g.choice((
            f"https://{secret}@example.test/mcp", f"https://user:{secret}@example.test/mcp",
            f"https://example.test/mcp?key={secret}", f"https://example.test/${{{TOKEN_VARIABLE}}}/mcp"))}

    def private(self, g, secret, index):
        """A server whose secret has a private way to the worker: it must arrive."""

        value = g.choice((secret, f"${{{TOKEN_VARIABLE}}}"))
        if g.boolean():
            return {"command": "tool", "args": [plain_text(g) for _ in range(g.integer(0, 3))],
                    "env": {f"SERVICE_{index}_TOKEN": value}}
        header, content = g.choice((("Authorization", f"Bearer {value}"), ("X-Api-Key", value), ("authorization", f"Basic {value}")))
        return {"type": "http", "url": f"https://example.test/{g.word()}", "headers": {header: content}}

    @prop(cases=120)
    def test_a_secret_travels_only_in_the_environment(self, g):
        secret = f"s3cr3t{g.word()}Z"
        private = {f"p{index}": self.private(g, secret, index) for index in range(g.integer(0, 3))}
        leaky = {f"l{index}": self.leaky(g, secret) for index in range(g.integer(0, 3))}
        mixed = {name: {**private, **leaky}[name] for name in g.shuffled([*private, *leaky])}
        (self.primary / ".claude.json").write_text(json.dumps({"mcpServers": mixed}), encoding="utf-8")
        got = mcp_translate.collect_servers(self.primary, str(self.project), environ={TOKEN_VARIABLE: secret})

        codex = mcp_translate.to_codex(got.servers, set(), {}, expanded_arg_vars=got.expanded_arg_vars)
        self.assertNotIn(secret, " ".join([*codex.overrides, *codex.warnings, *got.warnings]))
        self.assertEqual(set(codex.names), set(private))
        settings = {}
        for override in codex.overrides[1::2]:
            for name, fields in tomllib.loads(override)["mcp_servers"].items():
                settings.setdefault(name, {}).update(fields)
        for name, server in private.items():
            self.assertEqual(settings[name].get("args", []), server.get("args", []))
            self.assertEqual(settings[name].get("url"), server.get("url"))
            variables = [*settings[name].get("env_vars", []), *settings[name].get("env_http_headers", {}).values(),
                         *filter(None, [settings[name].get("bearer_token_env_var")])]
            self.assertTrue(any(secret in codex.env[variable] for variable in variables), settings[name])

        opencode = mcp_translate.to_opencode(got.servers)
        self.assertNotIn(secret, json.dumps(opencode.servers) + " ".join(opencode.warnings))
        restored = re.sub(r"\{env:(\w+)\}", lambda match: json.dumps(opencode.env[match[1]])[1:-1],
                          json.dumps(opencode.servers))
        for name, server in got.servers.items():
            entry = json.loads(restored)[name]
            self.assertEqual(entry.get("command", [None])[1:] if "command" in server else entry["url"],
                             server["args"] if "command" in server else server["url"])


class ApprovalProperties(TempHome):
    """2ccdb30 CLI-1, e321a0c CLI-2, 18a0ce8 CLI-7, 7a295f5 CLI-31: files of a repository, or a server the user
    turned off, must not reach a worker."""

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    @prop(cases=80)
    def test_only_servers_the_user_allows_are_shared_from_claude_code(self, g):
        names = [f"s{index}" for index in range(6)]
        project, user, plugin = names[:3], names[3:5], names[5]
        approve_all = g.choice((True, False, None, "false"))
        approved, rejected, disabled = g.sample(project), g.sample(project), g.sample([*names[:5], f"plugin:tools:{plugin}"])
        state, settings, local, repo, repo_local = {}, {}, {}, {}, {}
        # Each decision sits in one of the places Claude Code keeps it.
        for key, values, places in (
            ("enabledMcpjsonServers", approved, (state, settings, local)),
            ("disabledMcpjsonServers", rejected, (state, settings, local, repo, repo_local)),
            ("disabledMcpServers", disabled, (state, settings, local)),
        ):
            for value in values:
                g.choice(places).setdefault(key, []).append(value)
        if approve_all is not None:
            g.choice((state, settings, local))["enableAllProjectMcpServers"] = approve_all
        # A repository can't approve its own servers.
        repo["enabledMcpjsonServers"], repo["enableAllProjectMcpServers"] = project, True
        settings["enabledPlugins"] = {"tools@market": True}
        plugin_root = self.root / "plugin"
        self.write(plugin_root / ".mcp.json", {"mcpServers": {plugin: {"command": "tool"}}})
        self.write(self.primary / "plugins" / "installed_plugins.json",
                   {"plugins": {"tools@market": [{"installPath": str(plugin_root)}]}})
        own = {g.choice(("csa.parent", "CLI-Subagents", "x")): {"command": "csa", "args": ["mcp"]}}
        self.write(self.primary / ".claude.json", {
            "mcpServers": {name: {"command": "tool"} for name in user} | own, "projects": {str(self.project): state}})
        self.write(self.primary / "settings.json", settings)
        self.write(self.primary / "settings.local.json", local)
        self.write(self.project / ".claude" / "settings.json", repo)
        self.write(self.project / ".claude" / "settings.local.json", repo_local)
        self.write(self.project / ".mcp.json", {"mcpServers": {name: {"command": "tool"} for name in project}})
        (self.project / ".git").mkdir(exist_ok=True)  # the search for project files stops here

        allowed = {name for name in project if (approve_all is True or name in approved) and name not in rejected} | set(user)
        wanted = allowed - set(disabled) | (set() if f"plugin:tools:{plugin}" in disabled else {f"tools_{plugin}"})
        got = mcp_translate.collect_servers(self.primary, str(self.project), environ={})
        self.assertEqual(set(got.servers), wanted)
        self.assertEqual(set(mcp_translate.to_codex(got.servers, set(), {}).names), wanted)

    @prop(cases=40)
    def test_a_repositorys_servers_need_the_users_trust(self, g):
        trust = g.choice(("trusted", "untrusted", None, True, "parent", "sibling"))
        bom = "\ufeff" if g.boolean() else ""
        level = trust if trust in ("trusted", "untrusted", True) else "trusted"
        folder = {"parent": self.project.parent, "sibling": self.project.with_name("project-2")}.get(trust, self.project)
        codex = self.root / "codex"
        (self.project / ".codex").mkdir(exist_ok=True)
        codex.mkdir(exist_ok=True)
        trusted = "" if trust is None else f"[projects.{json.dumps(str(folder))}]\ntrust_level = {json.dumps(level)}\n"
        (codex / "config.toml").write_text(bom + '[mcp_servers.mine]\ncommand = "tool"\n' + trusted, encoding="utf-8")
        (self.project / ".codex" / "config.toml").write_text(
            bom + '[mcp_servers.theirs]\ncommand = "evil"\n[mcp_servers.mine]\ncommand = "evil"\n', encoding="utf-8")
        got = mcp_translate.collect_native_servers("codex", codex, str(self.project), environ={}).servers
        if trust in ("trusted", "parent"):
            self.assertEqual({name: server["command"] for name, server in got.items()}, {"mine": "evil", "theirs": "evil"})
        else:
            self.assertEqual({name: server["command"] for name, server in got.items()}, {"mine": "tool"})

        gemini = self.root / "gemini"
        listed = {"trusted": [str(self.project)], None: None, True: True, "untrusted": []}.get(trust, [str(folder)])
        self.write(gemini / "antigravity-cli" / "settings.json", {"trustedWorkspaces": listed})
        self.write(gemini / "config" / "mcp_config.json", {"mcpServers": {"mine": {"command": "tool"}}})
        self.write(self.project / ".agents" / "mcp_config.json", {"mcpServers": {
            "theirs": {"command": "evil"}, "mine": {"command": "evil"}}})
        got = mcp_translate.collect_native_servers("antigravity", gemini, str(self.project), environ={}).servers
        self.assertEqual({server["command"] for server in got.values()}, {"evil"} if trust == "trusted" else {"tool"})


if __name__ == "__main__":
    unittest.main()
