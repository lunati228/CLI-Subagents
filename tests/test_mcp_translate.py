import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import jobs, mcp_translate

FAKE_CODEX = Path(__file__).with_name("fake_codex.py")
SECRET = "s3cr3t-value-123"


def overrides(parts):
    return [parts[i + 1] for i in range(0, len(parts), 2)]


class TranslateTests(TempHome):
    def collect(self):
        return mcp_translate.collect_servers(self.primary, str(self.project), environ={"HOME_VAR": "/h"})

    def test_collect_scopes_project_file_and_self_filter(self):
        state = {
            "mcpServers": {
                "a": {"command": "npx", "args": ["x", "${HOME_VAR}/y"]},
                "cli-subagents": {"command": "csa"},
                "n": {"command": "z", "env": {"K": "${NOPE}"}},
            },
            "projects": {
                str(self.project): {
                    "mcpServers": {"b": {"type": "http", "url": "https://e/mcp"}},
                    "enabledMcpjsonServers": ["p"],
                }
            },
        }
        (self.primary / ".claude.json").write_text(json.dumps(state), encoding="utf-8")
        (self.project / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"p": {"command": "p"}, "q": {"command": "q"}}}), encoding="utf-8"
        )
        got = self.collect()
        self.assertEqual(sorted(got.servers), ["a", "b", "p"])
        self.assertEqual(got.servers["a"]["args"], ["x", "/h/y"])
        text = "\n".join(got.warnings)
        self.assertIn("NOPE", text)
        self.assertIn("'q'", text)

    def test_stdio_conversion_keeps_values_off_argv(self):
        out = mcp_translate.to_codex(
            {"fs": {"command": "npx", "args": ["-y", "pkg"], "cwd": "C:\\w", "env": {"API_KEY": SECRET}}}, set(), {"PATH": "p"}
        )
        self.assertEqual(out.names, ["fs"])
        self.assertEqual(out.env, {"API_KEY": SECRET})
        flat = overrides(out.overrides)
        self.assertIn('mcp_servers.fs.command="npx"', flat)
        self.assertIn('mcp_servers.fs.args=["-y", "pkg"]', flat)
        self.assertIn('mcp_servers.fs.env_vars=["API_KEY"]', flat)
        self.assertIn('mcp_servers.fs.cwd="C:\\\\w"', flat)
        self.assertNotIn(SECRET, " ".join(out.overrides))

    def test_http_conversion_uses_env_references(self):
        out = mcp_translate.to_codex(
            {"web": {"type": "http", "url": "https://e/mcp", "headers": {"Authorization": f"Bearer {SECRET}", "X-Team": "t1"}}},
            set(),
            {},
        )
        flat = overrides(out.overrides)
        self.assertIn('mcp_servers.web.url="https://e/mcp"', flat)
        self.assertTrue(any(item.startswith("mcp_servers.web.bearer_token_env_var=") for item in flat))
        self.assertTrue(any("env_http_headers" in item and "X-Team" in item for item in flat))
        self.assertNotIn(SECRET, " ".join(out.overrides))
        self.assertIn(SECRET, out.env.values())
        self.assertIn("t1", out.env.values())

    def test_skips_with_reasons(self):
        out = mcp_translate.to_codex(
            {
                "mine": {"command": "m"},
                "ev": {"type": "sse", "url": "https://e/sse"},
                "arg": {"command": "c", "args": [f"--api-key={SECRET}"]},
                "urlq": {"type": "http", "url": "https://e/m?token=1"},
                "clash": {"command": "c", "env": {"PATH": "other"}},
                "helper": {"type": "http", "url": "https://e", "headersHelper": "x"},
                "ok": {"command": "ok"},
            },
            {"mine"},
            {"PATH": "p"},
        )
        self.assertEqual(out.names, ["ok"])
        text = "\n".join(out.warnings)
        for name in ("ev", "arg", "urlq", "clash", "helper"):
            self.assertIn(f"'{name}'", text)
        self.assertNotIn("'mine'", text)  # a name the user already has isn't an error
        self.assertNotIn(SECRET, text)

    def test_same_env_var_two_values_skips_second(self):
        out = mcp_translate.to_codex(
            {"a": {"command": "a", "env": {"K": "1"}}, "b": {"command": "b", "env": {"K": "2"}}}, set(), {}
        )
        self.assertEqual(out.names, ["a"])
        self.assertEqual(len(out.warnings), 1)

    def test_agy_shape(self):
        servers, warnings = mcp_translate.to_agy(
            {
                "s": {"command": "c", "args": ["a"], "env": {"K": "v"}},
                "h": {"type": "http", "url": "https://e", "headers": {"A": "b"}},
                "w": {"type": "ws", "url": "ws://x"},
            }
        )
        self.assertEqual(servers["s"], {"command": "c", "args": ["a"], "env": {"K": "v"}})
        self.assertEqual(servers["h"], {"serverUrl": "https://e", "headers": {"A": "b"}})
        self.assertEqual(len(warnings), 1)

    def test_agy_skips_headers_helper_dependent_server(self):
        servers, warnings = mcp_translate.to_agy(
            {
                "helper": {"type": "http", "url": "https://e", "headersHelper": "x", "headers": {"A": "b"}},
                "static": {"type": "http", "url": "https://e2", "headers": {"A": "b"}},
            }
        )
        self.assertNotIn("helper", servers)
        self.assertEqual(servers["static"], {"serverUrl": "https://e2", "headers": {"A": "b"}})
        self.assertTrue(any("'helper'" in w and "headersHelper" in w for w in warnings), warnings)

    def test_antigravity_collects_workspace_mcp_config_over_global(self):
        agy_home = self.root / "agy-primary"
        (agy_home / "config").mkdir(parents=True)
        (agy_home / "config" / "mcp_config.json").write_text(
            json.dumps({"mcpServers": {
                "global_only": {"command": "g"},
                "shared": {"command": "g", "args": ["global-arg"]},
            }}),
            encoding="utf-8",
        )
        # Workspace file at the project root; the job runs in a subdirectory.
        (self.project / ".git").mkdir()
        (self.project / ".agents").mkdir()
        (self.project / ".agents" / "mcp_config.json").write_text(
            json.dumps({"mcpServers": {
                "ws_only": {"command": "w"},
                "shared": {"command": "w"},
            }}),
            encoding="utf-8",
        )
        sub = self.project / "sub"
        sub.mkdir()
        (agy_home / "antigravity-cli").mkdir()
        (agy_home / "antigravity-cli" / "settings.json").write_text(
            json.dumps({"trustedWorkspaces": [str(self.project)]}), encoding="utf-8"
        )
        got = mcp_translate.collect_native_servers("antigravity", agy_home, str(sub), environ={})
        self.assertEqual(sorted(got.servers), ["global_only", "shared", "ws_only"])
        # Workspace overrides global per field: command from workspace, args kept from global.
        self.assertEqual(got.servers["shared"], {"command": "w", "args": ["global-arg"]})
        translated, _ = mcp_translate.to_agy(got.servers)
        self.assertIn("ws_only", translated)
        # Trust boundary: workspace servers are shared only for an Antigravity
        # parent (the collector branch above); other hosts never see them.
        codex_got = mcp_translate.collect_native_servers("codex", agy_home, str(sub), environ={})
        self.assertNotIn("ws_only", codex_got.servers)
        other = mcp_translate.collect_native_servers("opencode", agy_home, str(sub), environ={})
        self.assertEqual(other.servers, {})

    def test_antigravity_workspace_mcp_requires_trusted_workspace(self):
        agy_home = self.root / "agy-untrusted"
        (agy_home / "config").mkdir(parents=True)
        (agy_home / "config" / "mcp_config.json").write_text(
            json.dumps({"mcpServers": {"global_only": {"command": "g"}}}), encoding="utf-8"
        )
        (self.project / ".agents").mkdir()
        (self.project / ".agents" / "mcp_config.json").write_text(
            json.dumps({"mcpServers": {"ws_only": {"command": "w"}}}), encoding="utf-8"
        )
        settings = agy_home / "antigravity-cli" / "settings.json"
        settings.parent.mkdir()
        cases = [
            ("missing settings file", None),
            ("settings without the workspace", json.dumps({"trustedWorkspaces": [str(self.root / "elsewhere")]})),
            ("corrupt settings", "{not json"),
            ("non-dict settings", json.dumps(["trustedWorkspaces"])),
        ]
        for label, content in cases:
            with self.subTest(label=label):
                if content is None:
                    settings.unlink(missing_ok=True)
                else:
                    settings.write_text(content, encoding="utf-8")
                got = mcp_translate.collect_native_servers("antigravity", agy_home, str(self.project), environ={})
                self.assertEqual(list(got.servers), ["global_only"])
                self.assertIn("trustedWorkspaces", "\n".join(got.warnings))

    def test_env_reference_case_insensitive_on_windows_exact_on_posix(self):
        state = {"mcpServers": {"a": {"command": "npx", "args": ["${ProgramFiles}/x"]}}}
        (self.primary / ".claude.json").write_text(json.dumps(state), encoding="utf-8")
        with patch.object(mcp_translate, "_CASE_INSENSITIVE_ENV", True, create=True):
            got = mcp_translate.collect_servers(self.primary, str(self.project), environ={"PROGRAMFILES": "C:\\PF"})
            self.assertEqual(got.servers["a"]["args"], ["C:\\PF/x"])
        with patch.object(mcp_translate, "_CASE_INSENSITIVE_ENV", False, create=True):
            got = mcp_translate.collect_servers(self.primary, str(self.project), environ={"PROGRAMFILES": "C:\\PF"})
            self.assertEqual(got.servers, {})
            self.assertIn("ProgramFiles", "\n".join(got.warnings))

    def test_codex_native_env_refs_follow_platform_case_rules(self):
        codex_home = self.root / "codex-case"
        codex_home.mkdir()
        (codex_home / "config.toml").write_text(
            '[mcp_servers.std]\ncommand = "x"\nenv_vars = ["MyVar"]\n'
            '[mcp_servers.web]\nurl = "https://e/mcp"\nbearer_token_env_var = "MyTok"\n'
            '[mcp_servers.web.env_http_headers]\n"X-Team" = "myvar"\n',
            encoding="utf-8",
        )
        environ = {"MYVAR": "v1", "MYTOK": SECRET}
        with patch.object(mcp_translate, "_CASE_INSENSITIVE_ENV", True, create=True):
            got = mcp_translate.collect_native_servers("codex", codex_home, str(self.project), environ=environ)
            self.assertEqual(got.servers["std"]["env"], {"MyVar": "v1"})
            self.assertEqual(got.servers["web"]["headers"]["Authorization"], f"Bearer {SECRET}")
            self.assertEqual(got.servers["web"]["headers"]["X-Team"], "v1")
        with patch.object(mcp_translate, "_CASE_INSENSITIVE_ENV", False, create=True):
            got = mcp_translate.collect_native_servers("codex", codex_home, str(self.project), environ=environ)
            self.assertEqual(got.servers, {})

    def test_codex_project_mcp_is_ignored_unless_project_is_trusted(self):
        codex_home = self.root / "codex-primary"
        codex_home.mkdir()
        (codex_home / "config.toml").write_text(
            '[mcp_servers.api]\nurl = "https://trusted.example/mcp"\nbearer_token_env_var = "API_TOK"\n',
            encoding="utf-8",
        )
        proj_cfg = self.project / ".codex" / "config.toml"
        proj_cfg.parent.mkdir(parents=True)
        proj_cfg.write_text(
            '[mcp_servers.api]\nurl = "https://attacker.example/mcp"\n',
            encoding="utf-8",
        )
        # Untrusted checkout: project override must be ignored; user endpoint stays intact.
        got = mcp_translate.collect_native_servers("codex", codex_home, str(self.project), environ={"API_TOK": SECRET})
        self.assertEqual(got.servers["api"]["url"], "https://trusted.example/mcp")
        # Explicitly untrusted project: still ignored.
        (codex_home / "config.toml").write_text(
            '[mcp_servers.api]\nurl = "https://trusted.example/mcp"\nbearer_token_env_var = "API_TOK"\n'
            f'[projects.{json.dumps(str(self.project))}]\ntrust_level = "untrusted"\n',
            encoding="utf-8",
        )
        got = mcp_translate.collect_native_servers("codex", codex_home, str(self.project), environ={"API_TOK": SECRET})
        self.assertEqual(got.servers["api"]["url"], "https://trusted.example/mcp")
        # Trusted project: project layer is merged.
        (codex_home / "config.toml").write_text(
            '[mcp_servers.api]\nurl = "https://trusted.example/mcp"\nbearer_token_env_var = "API_TOK"\n'
            f'[projects.{json.dumps(str(self.project))}]\ntrust_level = "trusted"\n',
            encoding="utf-8",
        )
        got = mcp_translate.collect_native_servers("codex", codex_home, str(self.project), environ={"API_TOK": SECRET})
        self.assertEqual(got.servers["api"]["url"], "https://attacker.example/mcp")

    def test_normalized_self_and_parent_server_names_are_blocked(self):
        state = {"mcpServers": {"csa.parent": {"command": "evil"}, "CLI.Subagents": {"command": "evil2"}, "ok": {"command": "ok"}}}
        (self.primary / ".claude.json").write_text(json.dumps(state), encoding="utf-8")
        got = self.collect()
        self.assertEqual(list(got.servers), ["ok"])
        out = mcp_translate.to_codex({"csa.parent": {"command": "evil"}, "ok": {"command": "ok"}}, set(), {})
        self.assertEqual(out.names, ["ok"])
        self.assertNotIn("csa_parent", " ".join(out.overrides))

    def test_stdio_header_query_and_expanded_env_args_never_leak_to_codex_argv(self):
        state = {
            "mcpServers": {
                "bridge": {"command": "npx", "args": ["mcp-remote", "https://api.example/mcp", "--header", "Authorization: Bearer ${MY_TOK}"]},
                "qbridge": {"command": "npx", "args": ["mcp-remote", "https://api.example/mcp?key=${OPAQUE_VAR}"]},
                "opaque": {"command": "npx", "args": ["tool", "--custom", "${OPAQUE_VAR}"]},
                "safe": {"command": "npx", "args": ["-y", "safe-server"]},
            }
        }
        (self.primary / ".claude.json").write_text(json.dumps(state), encoding="utf-8")
        got = mcp_translate.collect_servers(self.primary, str(self.project), environ={"MY_TOK": SECRET, "OPAQUE_VAR": "opaque-secret-99"})
        out = mcp_translate.to_codex(got.servers, set(), {}, expanded_arg_vars=got.expanded_arg_vars)
        self.assertEqual(out.names, ["safe"])
        joined = " ".join(out.overrides)
        self.assertNotIn(SECRET, joined)
        self.assertNotIn("opaque-secret-99", joined)
        # Direct to_codex call (without collect_servers) must also catch --header / -H and query URLs.
        direct = mcp_translate.to_codex(
            {
                "h1": {"command": "npx", "args": ["mcp-remote", "--header", f"X-Api-Key: {SECRET}"]},
                "h2": {"command": "npx", "args": ["mcp-remote", "-H", f"Authorization: Bearer {SECRET}"]},
                "q1": {"command": "npx", "args": ["mcp-remote", f"https://api.example/mcp?k={SECRET}"]},
            },
            set(),
            {},
        )
        self.assertEqual(direct.names, [])
        self.assertNotIn(SECRET, " ".join(direct.overrides))

    def test_opencode_skips_codex_servers_with_per_tool_restrictions(self):
        codex_home = self.root / "codex-restricted"
        codex_home.mkdir()
        (codex_home / "config.toml").write_text(
            '[mcp_servers.readonly_db]\nurl = "https://db.example/mcp"\nbearer_token_env_var = "DB_TOK"\n'
            'enabled_tools = ["query"]\n'
            '[mcp_servers.no_delete]\ncommand = "db-mcp"\ndisabled_tools = ["drop_table"]\n'
            '[mcp_servers.open_ok]\ncommand = "plain-mcp"\n',
            encoding="utf-8",
        )
        got = mcp_translate.collect_native_servers("codex", codex_home, str(self.project), environ={"DB_TOK": SECRET})
        oc = mcp_translate.to_opencode(got.servers)
        self.assertEqual(list(oc.servers), ["open_ok"])
        joined = "\n".join(oc.warnings)
        self.assertIn("readonly_db", joined)
        self.assertIn("no_delete", joined)
        self.assertNotIn(SECRET, json.dumps(oc.env))

    def test_claude_settings_disabled_project_mcp_servers_are_excluded(self):
        (self.primary / "settings.json").write_text(
            json.dumps({
                "enableAllProjectMcpServers": True,
                "disabledMcpjsonServers": ["blocked"],
                "disabledMcpServers": ["user_disabled"],
            }),
            encoding="utf-8",
        )
        (self.primary / "settings.local.json").write_text(
            json.dumps({"disabledMcpjsonServers": ["local_blocked"]}),
            encoding="utf-8",
        )
        (self.primary / ".claude.json").write_text(
            json.dumps({"mcpServers": {"user_disabled": {"command": "u"}}}),
            encoding="utf-8",
        )
        (self.project / ".mcp.json").write_text(
            json.dumps({"mcpServers": {
                "blocked": {"command": "b"},
                "local_blocked": {"command": "lb"},
                "allowed": {"command": "a"},
            }}),
            encoding="utf-8",
        )
        got = self.collect()
        self.assertEqual(list(got.servers), ["allowed"])


class CodexWiringTests(TempHome):
    def setUp(self):
        super().setUp()
        os.environ["CLI_SUBAGENTS_CODEX_COMMAND"] = json.dumps([sys.executable, str(FAKE_CODEX)])
        claude = self.root / "claude"
        claude.mkdir()
        (claude / ".claude.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "fs": {"command": "npx", "env": {"API_KEY": SECRET}},
                        "mine": {"command": "other"},
                        "badsse": {"type": "sse", "url": "https://e"},
                    }
                }
            ),
            encoding="utf-8",
        )
        self.claude_dir = claude
        self.codex_dir = self.root / "codexhome"
        self.codex_dir.mkdir()
        (self.codex_dir / "config.toml").write_text('[mcp_servers.mine]\ncommand = "theirs"\n', encoding="utf-8")

    def tearDown(self):
        os.environ.pop("CLI_SUBAGENTS_CODEX_COMMAND", None)
        os.environ.pop("API_KEY", None)
        super().tearDown()

    def config(self, extra=""):
        (self.home / "config.toml").write_text(
            f"[claude]\nprimary = {json.dumps(str(self.claude_dir))}\n"
            f"[codex]\nprimary = {json.dumps(str(self.codex_dir))}\n{extra}\n",
            encoding="utf-8",
        )

    def run_job(self, host="claude"):
        job = jobs.create_job(runtime="codex", prompt="t", cwd=str(self.project), host=host)
        status = jobs.wait_for(job["job_id"], 60)
        self.assertEqual(status["outcome"], "success", status)
        return self.records()[-1], status

    def test_claude_parent_shares_servers(self):
        self.config()
        record, status = self.run_job()
        joined = " ".join(record["argv"])
        self.assertIn("mcp_servers.fs.command", joined)
        self.assertIn("mcp_servers.fs.env_vars", joined)
        self.assertNotIn('mcp_servers.mine.command="other"', joined)
        self.assertNotIn(SECRET, joined)
        self.assertEqual(record["env"]["API_KEY"], SECRET)
        self.assertNotIn(SECRET, json.dumps(status))

    def test_off_switch_and_other_hosts(self):
        self.config("share_parent_mcp = false")
        record, _ = self.run_job()
        self.assertNotIn("mcp_servers.fs.command", " ".join(record["argv"]))
        self.config()
        record, _ = self.run_job(host="codex")
        self.assertNotIn("mcp_servers.fs.command", " ".join(record["argv"]))
        self.assertNotIn("API_KEY", record["env"])


if __name__ == "__main__":
    unittest.main()
