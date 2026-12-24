"""RT-27/28/29/31: disabled reviewers, per-entry chain failures, Codex effort, OpenCode env refs."""

import json
import os
import unittest
from unittest.mock import patch

from test_opencode import OpenCodeHome

from cli_subagents.agy_review import reviewer
from cli_subagents.config import ReviewerEntry
from cli_subagents.runtimes import reviewers as chain_setup

E = ReviewerEntry


class DisabledReviewerTests(OpenCodeHome):
    def add_codex_accounts(self):
        on_home = self.root / "codex-on-home"
        off_home = self.root / "codex-off-home"
        on_home.mkdir()
        off_home.mkdir()
        with (self.home / "config.toml").open("a", encoding="utf-8") as config:
            config.write('\n[[codex.accounts]]\nname = "codex-on"\n'
                         f'home = {json.dumps(str(on_home))}\n'
                         '\n[[codex.accounts]]\nname = "codex-off"\n'
                         f'home = {json.dumps(str(off_home))}\nenabled = false\n')
        return on_home, off_home

    def test_disabled_named_codex_reviewer_is_skipped_and_reported(self):
        self.add_codex_accounts()
        self.config.reviewers = [E("codex", "gpt-6-luna", "codex-off"), E("codex", "gpt-6-luna", "codex-on")]
        warnings: list[str] = []
        chain = chain_setup.build_chain(self.config, self.home / "jobs" / "b6-rt27", warnings)
        self.assertEqual([entry.get("account") for entry in chain], ["codex-on"])
        self.assertTrue(any("codex-off" in warning and "disabled" in warning for warning in warnings), warnings)
        lines = chain_setup.describe_chain(self.config)
        self.assertTrue(any("codex-off" in line and "skipped" in line and "disabled" in line for line in lines), lines)
        self.assertTrue(any("codex-on" in line and line.rstrip().endswith("ready") for line in lines), lines)

    def test_disabled_named_claude_reviewer_is_skipped(self):
        off_home = self.root / "claude-off-home"
        off_home.mkdir()
        with (self.home / "config.toml").open("a", encoding="utf-8") as config:
            config.write('\n[[claude.accounts]]\nname = "claude-off"\n'
                         f'home = {json.dumps(str(off_home))}\nenabled = false\n')
        self.config.reviewers = [E("claude", "haiku", "claude-off"), E("claude", "haiku")]
        warnings: list[str] = []
        chain = chain_setup.build_chain(self.config, self.home / "jobs" / "b6-rt27-claude", warnings)
        self.assertEqual([entry["kind"] for entry in chain], ["claude"])
        self.assertNotIn("account", chain[0])
        lines = "\n".join(chain_setup.describe_chain(self.config))
        self.assertIn("claude-off", lines)
        self.assertIn("disabled", lines)


class ChainFailureTests(OpenCodeHome):
    def test_permission_error_on_second_entry_keeps_first(self):
        (self.root / "parent-codex").mkdir(exist_ok=True)
        self.config.reviewers = [E("codex", "gpt-6-luna", "primary"), E("codex", "gpt-6-luna", "primary")]
        original = chain_setup._resolve
        calls = {"count": 0}

        def flaky(entry, base, **kwargs):
            calls["count"] += 1
            if calls["count"] == 2:
                raise PermissionError("reviewer folder is read-only")
            return original(entry, base, **kwargs)

        warnings: list[str] = []
        with patch.object(chain_setup, "_resolve", flaky):
            chain = chain_setup.build_chain(self.config, self.home / "jobs" / "b6-rt28", warnings)
        self.assertEqual(len(chain), 1)
        self.assertEqual(chain[0]["kind"], "codex")
        self.assertTrue(any("read-only" in warning for warning in warnings), warnings)

    def test_non_oserror_from_one_entry_still_propagates(self):
        (self.root / "parent-codex").mkdir(exist_ok=True)
        self.config.reviewers = [E("codex", "gpt-6-luna", "primary")]

        def broken(entry, base, **kwargs):
            raise ValueError("programming error")

        with patch.object(chain_setup, "_resolve", broken):
            with self.assertRaises(ValueError):
                chain_setup.build_chain(self.config, self.home / "jobs" / "b6-rt28-value", [])


class CodexReviewerEffortTests(OpenCodeHome):
    def test_codex_argv_passes_the_effort_on(self):
        for effort in ("minimal", "low", "medium", "high", "xhigh", "max"):
            self.assertIn(f'model_reasoning_effort="{effort}"',
                          reviewer.codex_argv({"command": ["codex"], "effort": effort}))
        self.assertIn('model_reasoning_effort="low"', reviewer.codex_argv({"command": ["codex"]}))

    def test_build_chain_sends_max_only_when_the_model_offers_it(self):
        home = self.root / "parent-codex"
        home.mkdir(exist_ok=True)
        self.config.reviewers = [E("codex", "gpt-6-luna", "primary", None, "max")]
        for offered, expected in ((["low", "xhigh", "max"], "max"), (["low", "xhigh"], "xhigh"), (None, "xhigh")):
            with self.subTest(offered=offered):
                (home / "models_cache.json").unlink(missing_ok=True)
                if offered:
                    (home / "models_cache.json").write_text(json.dumps({"models": [{
                        "slug": "gpt-6-luna", "supported_reasoning_levels": [{"effort": level} for level in offered],
                    }]}), encoding="utf-8")
                warnings: list[str] = []
                chain = chain_setup.build_chain(self.config, self.home / "jobs" / "b6-rt31", warnings)
                self.assertEqual([entry["effort"] for entry in chain], [expected])
                self.assertEqual(any("effort lowered from max to xhigh" in warning for warning in warnings),
                                 expected != "max", warnings)


class OpenCodeEnvRefTests(OpenCodeHome):
    def write_provider_config(self, name, text):
        self.config.primary.mkdir(parents=True, exist_ok=True)
        (self.config.primary / name).write_text(text, encoding="utf-8")

    def test_referenced_provider_env_passes_unreferenced_stays_absent(self):
        self.write_provider_config("opencode.json", json.dumps({
            "provider": {"custom": {"options": {"apiKey": "{env:OPENAI_API_KEY}"}}},
            "mcp": {"servers": {"tool": {"environment": {"LEAK": "{env:ANTHROPIC_API_KEY}"}}}},
        }))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test", "ANTHROPIC_API_KEY": "nope",
                                      "CODEX_API_KEY": "also-nope", "OPENCODE_API_KEY": "oc-key"}):
            env = self.runtime.account_env(self.config, self.account)
        self.assertEqual(env.get("OPENAI_API_KEY"), "sk-test")
        # References outside the provider config, and scrubbed vars nobody referenced, stay absent.
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertNotIn("CODEX_API_KEY", env)
        self.assertEqual(env.get("OPENCODE_API_KEY"), "oc-key")

    def test_jsonc_provider_ref_and_missing_var(self):
        self.write_provider_config("opencode.jsonc", """// comment
{
  "provider": {
    "custom": {
      "options": {
        "apiKey": "{env:ANTHROPIC_API_KEY}",
        "baseURL": "{env:B6_MISSING_VAR_X}",
      },
    },
  },
}
""")
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "anthropic-test"}):
            os.environ.pop("B6_MISSING_VAR_X", None)
            env = self.runtime.account_env(self.config, self.account)
        self.assertEqual(env.get("ANTHROPIC_API_KEY"), "anthropic-test")
        self.assertNotIn("B6_MISSING_VAR_X", env)

    def test_ref_in_jsonc_host_config_content_passes(self):
        content = '{"provider": {"custom": {"options": {"apiKey": "{env:OPENAI_API_KEY}",},},},}'
        with patch.dict(os.environ, {"OPENCODE_CONFIG_CONTENT": content, "OPENAI_API_KEY": "sk-jsonc"}):
            env = self.runtime.account_env(self.config, self.account)
        self.assertEqual(env.get("OPENAI_API_KEY"), "sk-jsonc")

    def test_ref_in_host_config_content_provider_passes(self):
        content = json.dumps({"provider": {"custom": {"options": {"apiKey": "{env:CODEX_API_KEY}"}}}})
        with patch.dict(os.environ, {"OPENCODE_CONFIG_CONTENT": content, "CODEX_API_KEY": "content-value",
                                      "OPENAI_API_KEY": "nope"}):
            env = self.runtime.account_env(self.config, self.account)
        self.assertEqual(env.get("CODEX_API_KEY"), "content-value")
        self.assertNotIn("OPENAI_API_KEY", env)


if __name__ == "__main__":
    unittest.main()
