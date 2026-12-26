"""Codex SessionStart and native skill links, with temporary homes only."""

import json
import os
import subprocess
import sys

from helpers import TempHome

from cli_subagents import context, fsutil
from cli_subagents.config import load_config


class CodexContextTests(TempHome):
    def setUp(self):
        super().setUp()
        self.config = load_config()
        self.claude = context.claude_dir(self.config)
        self.agents = context.target_file(self.config, "codex")
        self.codex = self.agents.parent
        self.codex.mkdir()
        self.hooks = self.codex / "hooks.json"
        self.workspace = self.user_home / "team"
        self.repo = self.workspace / "some.app"
        (self.repo / ".git").mkdir(parents=True)
        self.write(self.claude / "CLAUDE.md", "global instructions")

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def hook(self, payload):
        result = subprocess.run([sys.executable, "-m", "cli_subagents", "context", "hook"],
                                input=payload, capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_compact_reloads_instructions_then_nearest_indexes_only(self):
        self.write(self.claude / "rules/a.md", "global rule")
        self.write(self.workspace / "CLAUDE.md", "workspace rules")
        self.write(self.repo / "CLAUDE.md", "@AGENTS.md\nproject rules")
        self.write(self.repo / "AGENTS.md", "native instructions")
        self.write(self.repo / ".claude/CLAUDE.md", "nested instructions")
        self.write(self.repo / "CLAUDE.local.md", "local instructions")
        self.write(self.repo / ".claude/rules/b.md", "project rule B")
        self.write(self.repo / ".claude/rules/test.txt", "scratch")
        self.write(self.repo / "plan.md", "private plan")
        projects = self.claude / "projects"
        near = projects / context.memory_slug(self.repo) / "memory"
        outer = projects / context.memory_slug(self.workspace) / "memory"
        self.write(near / "MEMORY.md", "near index\n" + "\n" * 198 + "line 200\nnot loaded")
        self.write(near / "topic.md", "private note")
        self.write(outer / "MEMORY.md", "outer index")
        sub = self.repo / "sub"
        sub.mkdir()
        payload = {"cwd": str(sub), "source": "compact", "transcript_path": str(self.repo / "plan.md")}
        output = json.loads(self.hook(json.dumps(payload)))["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "SessionStart")
        body = output["additionalContext"]
        expected = ["global instructions", "global rule", "workspace rules", "project rules",
                    "nested instructions", "local instructions", "project rule B", str(near),
                    "near index", "line 200", str(outer), "outer index", "on demand"]
        offsets = [body.index(text) for text in expected]
        self.assertEqual(offsets, sorted(offsets))
        self.assertEqual(body.count("near index"), 1)
        for absent in ("native instructions", "private note", "not loaded", "private plan", "scratch"):
            self.assertNotIn(absent, body)
        self.assertNotIn("@AGENTS.md", body)

    def test_workspace_import_depends_on_codex_project_root(self):
        self.write(self.workspace / "CLAUDE.md", "before\n@./AGENTS.md\nafter")
        self.write(self.workspace / "AGENTS.md", "outer policy")
        self.write(self.repo / "CLAUDE.md", "@../AGENTS.md\n@AGENTS.md")
        self.write(self.repo / "AGENTS.md", "inner policy")
        self.assertNotIn("outer policy", self.hook(json.dumps({"cwd": str(self.workspace)})))
        payload = json.dumps({"cwd": str(self.repo)})
        body = json.loads(self.hook(payload))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("before\nouter policy\nafter", body)
        self.assertEqual(body.count("outer policy"), 1)
        self.assertNotIn("inner policy", body)
        self.write(self.workspace / ".root", "")
        self.write(self.codex / "config.toml", 'project_root_markers = [".root"]')
        self.assertNotIn("outer policy", self.hook(payload))
        self.write(self.codex / "config.toml", "project_root_markers = []")
        self.assertIn("outer policy", self.hook(payload))
        self.write(self.repo / "AGENTS.override.md", "override")
        self.assertNotIn("inner policy", self.hook(payload))  # never reintroduce a shadowed AGENTS.md

    def test_imports_are_relative_or_home_based_and_one_level_only(self):
        self.write(self.repo / ".claude/CLAUDE.md", "@../rules.md\n@~/personal.md\n@CLAUDE.md\n@absent.md")
        self.write(self.repo / "rules.md", "imported rules\n@nested.md")
        self.write(self.repo / "nested.md", "second level")
        self.write(self.user_home / "personal.md", "home rules")
        body = self.hook(json.dumps({"cwd": str(self.repo)}))
        self.assertIn("imported rules", body)
        self.assertIn("home rules", body)
        self.assertNotIn("second level", body)

    def test_import_examples_and_memory_topics_are_not_expanded(self):
        self.write(self.claude / "CLAUDE.md", "```md\n@example.md\n```\n@projects/repo/memory/topic.md")
        self.write(self.claude / "example.md", "code sample only")
        self.write(self.claude / "projects/repo/memory/topic.md", "private topic")
        body = self.hook(json.dumps({"cwd": str(self.repo)}))
        self.assertIn("@example.md", body)
        self.assertNotIn("code sample only", body)
        self.assertNotIn("private topic", body)

    def test_workers_and_bad_input_are_silent(self):
        for payload in ("not json", "[]", "{}", '{"cwd":42}'):
            self.assertEqual(self.hook(payload), "")
        os.environ["CLI_SUBAGENTS_JOB_ID"] = "worker"
        self.assertEqual(self.hook(json.dumps({"cwd": str(self.repo)})), "")

    def test_hook_merge_refresh_and_remove_preserve_foreign_handlers(self):
        foreign = {"type": "command", "command": "my-start"}
        original = {"description": "mine", "hooks": {"Stop": [], "SessionStart": [{"hooks": [foreign]}]}}
        raw = json.dumps(original).encode()
        self.hooks.write_bytes(raw)
        context.install(self.config, ("codex",))
        data = fsutil.read_json(self.hooks)
        groups = data["hooks"]["SessionStart"]
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[1]["matcher"], "startup|resume|compact")
        handler = groups[1]["hooks"][0]
        self.assertIn("context", handler["command"])
        self.assertEqual(handler["additionalContextLimit"], 120000)
        if os.name == "nt":
            self.assertIn("commandWindows", handler)
        self.assertTrue(any("SessionStart" in line and "current" in line for line in context.status(self.config)))
        handler["additionalContextLimit"] = 1
        groups[1]["hooks"].append(foreign)
        fsutil.write_json(self.hooks, data)
        context.refresh(self.config)
        self.assertEqual(context.refresh(self.config), [])
        refreshed = fsutil.read_json(self.hooks)["hooks"]["SessionStart"]
        self.assertEqual(refreshed[-1]["hooks"][0]["additionalContextLimit"], 120000)
        context.remove(self.config, ("codex",))
        original["hooks"]["SessionStart"].append({"matcher": "startup|resume|compact", "hooks": [foreign]})
        self.assertEqual(fsutil.read_json(self.hooks), original)
        self.assertEqual(self.hooks.with_name("hooks.json" + context.BACKUP).read_bytes(), raw)
        self.assertEqual(context.refresh(self.config), [])

    def test_dry_run_old_block_upgrade_and_broken_hooks_file(self):
        lines = context.install(self.config, ("codex",), dry_run=True)
        self.assertIn("hooks.json", " ".join(lines))
        self.assertFalse(any(self.codex.iterdir()))
        block = context.render_block(self.claude)
        for part in (f"version {context.CONTEXT_VERSION};", "after every compaction", "parent folder", "SessionStart"):
            self.assertIn(part, block)
        self.write(self.agents, block.replace(f"version {context.CONTEXT_VERSION};", "version 2;"))
        context.refresh_quietly(self.config)
        self.assertTrue(self.hooks.exists())
        for invalid in ("{", '{"hooks":{"SessionStart":{}}}'):
            self.write(self.hooks, invalid)
            context.refresh_quietly(self.config)
            self.assertEqual(self.hooks.read_text(), invalid)

    def test_job_from_another_install_cannot_repoint_trusted_hook(self):
        from unittest.mock import patch
        from cli_subagents import codex_context

        context.install(self.config)
        original = self.hooks.read_bytes()
        with patch.object(codex_context, "__file__", str(self.root / "other-install/codex_context.py")):
            context.refresh_quietly(self.config)
            self.assertTrue(self.hooks.read_bytes() == original)
            context.install(self.config, ("codex",))
            self.assertIn("other-install", self.hooks.read_text())

    def test_native_skill_links_never_claim_existing_or_replaced_paths(self):
        source = self.claude / "skills"
        dest = self.codex / "skills"
        for name in ("linked", "mine", "existing", "retarget"):
            self.write(source / name / "SKILL.md", name)
        (source / "not-a-skill").mkdir()
        self.write(dest / "mine/SKILL.md", "mine already")
        fsutil.make_dir_link(source / "existing", dest / "existing")
        context.install(self.config, ("codex",), dry_run=True)
        self.assertFalse((dest / "linked").exists())
        context.install(self.config, ("codex",))
        self.assertTrue(fsutil.is_link(dest / "linked"))
        self.assertFalse((dest / "not-a-skill").exists())
        self.write(source / "new/SKILL.md", "new")
        context.refresh(self.config)
        self.assertTrue(fsutil.is_link(dest / "new"))
        fsutil.remove_link(dest / "retarget")
        fsutil.make_dir_link(source / "mine", dest / "retarget")
        context.remove(self.config, ("codex",))
        for name in ("new", "linked"):
            self.assertFalse(os.path.lexists(dest / name))
            self.assertTrue((source / name / "SKILL.md").exists())
        self.assertEqual((dest / "mine/SKILL.md").read_text(), "mine already")
        self.assertTrue(fsutil.is_link(dest / "existing"))
        self.assertTrue((dest / "retarget").samefile(source / "mine"))

    def test_removed_source_leaves_no_dangling_link(self):
        skill = self.claude / "skills/temporary"
        self.write(skill / "SKILL.md", "temporary")
        context.install(self.config, ("codex",))
        skill.rename(skill.with_name("renamed"))
        context.refresh(self.config)
        self.assertFalse(os.path.lexists(self.codex / "skills/temporary"))
        self.assertTrue(fsutil.is_link(self.codex / "skills/renamed"))
