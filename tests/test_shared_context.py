"""The shared-context block in Codex's and Antigravity's own files, and the per-job note beside it."""

import json
import os
from pathlib import Path
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import context
from cli_subagents.config import load_config
from cli_subagents.hosts import host_context, parent_note
from cli_subagents.runtimes.opencode import _validated_parent_context
from cli_subagents.setup import Report, run_update, setup_shared_context


class SharedContextTests(TempHome):
    def setUp(self):
        super().setUp()
        self.claude = self.root / "claude-config"
        (self.claude / "skills" / "humanizer").mkdir(parents=True)
        (self.claude / "skills" / "humanizer" / "SKILL.md").write_text("---\nname: humanizer\n---\n", encoding="utf-8")
        (self.claude / "CLAUDE.md").write_text("global rules", encoding="utf-8")
        self.codex = self.root / "codex-config"
        self.codex.mkdir()
        self.agents = self.codex / "AGENTS.md"
        self.gemini = self.user_home / ".gemini"
        self.config = load_config()

    def test_targets_follow_codex_home_and_claude_config_dir(self):
        self.assertEqual(context.target_file(self.config, "codex"), self.agents)
        self.assertEqual(context.target_file(self.config, "antigravity"), self.gemini / "GEMINI.md")
        block = context.render_block(context.claude_dir(self.config))
        self.assertIn(f"`{self.claude / 'CLAUDE.md'}`", block)
        self.assertIn(f"`{self.claude / 'rules'}`", block)
        self.assertIn(f"`{self.claude / 'skills'}`", block)
        self.assertIn(f"`{self.claude / 'projects'}{os.sep}<slug>", block)
        self.assertIn("`spawn_agent` in Codex or `invoke_subagent` in Antigravity", block)
        self.assertIn(f"version {context.CONTEXT_VERSION};", block)
        self.assertTrue(block.startswith(context.START) and block.endswith(context.END))

    def test_install_keeps_own_text_byte_for_byte_and_is_idempotent(self):
        own = b"# My Codex notes\r\n\r\nKeep this exactly.\r\n"
        self.agents.write_bytes(own)
        lines = context.install(self.config, ("codex",))
        self.assertTrue(lines[0].startswith("Installed shared context"), lines)
        self.assertTrue(any("text of your own" in line for line in lines), lines)
        data = self.agents.read_bytes()
        self.assertTrue(data.startswith(own))
        self.assertIn(b"\r\n", data[len(own):])  # the file's own line endings
        self.assertNotIn(b"\n", data[len(own):].replace(b"\r\n", b""))
        self.assertEqual(context.block_state(self.agents, context.render_block(self.claude)), "current")
        self.assertIn("unchanged", context.install(self.config, ("codex",))[0])
        self.assertEqual(self.agents.read_bytes(), data)

    def test_setup_context_install_and_update_keep_linked_account_instructions_current(self):
        for host in context.TARGETS:
            with self.subTest(host=host):
                source = context.target_file(self.config, host)
                source.parent.mkdir(parents=True, exist_ok=True)
                original = b"# Own notes\r\n"
                source.write_bytes(original)
                account = self.root / "homes" / host / "extra"
                account.mkdir(parents=True)
                linked = account / source.name
                try:
                    linked.hardlink_to(source)
                except (OSError, NotImplementedError) as exc:
                    self.skipTest(f"hard links unavailable: {exc}")

                report = Report()
                setup_shared_context(self.config, [host], report)
                self.assertFalse(report.failed, report)
                self.assertTrue(linked.samefile(source))
                self.assertEqual(linked.read_bytes(), source.read_bytes())
                backup = source.with_name(source.name + context.BACKUP)
                self.assertEqual(backup.read_bytes(), original)

                with patch.object(context, "CONTEXT_VERSION", context.CONTEXT_VERSION + 1):
                    context.install(self.config, (host,))
                    self.assertTrue(linked.samefile(source))
                    self.assertEqual(context.block_version(linked)[0], context.CONTEXT_VERSION)
                    before_update = source.read_bytes()

                with patch("cli_subagents.setup.update_plugin", return_value=True):
                    code, report = run_update(self.config, [host], package=False, sandbox=False)
                self.assertEqual(code, 0, report)
                self.assertTrue(linked.samefile(source))
                self.assertEqual(context.block_version(linked)[0], context.CONTEXT_VERSION)
                self.assertIn(before_update, [
                    path.read_bytes() for path in source.parent.glob(backup.name + "-*")
                ])
                self.assertEqual(backup.read_bytes(), original)

                context.remove(self.config, (host,))
                self.assertTrue(linked.samefile(source))
                self.assertIsNone(context.read_block(linked))

    def test_remove_leaves_own_text_and_other_manifest_entries(self):
        own = "# Mine\n\nStays.\n"
        self.agents.write_text(own, encoding="utf-8")
        context.install(self.config)
        manifest = self.gemini / "config" / "skills.json"
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["entries"].insert(0, {"path": str(self.root / "team-skills")})
        manifest.write_text(json.dumps(data), encoding="utf-8")
        context.remove(self.config)
        self.assertEqual(self.agents.read_text(encoding="utf-8").rstrip("\n"), own.rstrip("\n"))
        self.assertNotIn(context.START, (self.gemini / "GEMINI.md").read_text(encoding="utf-8"))
        self.assertEqual(json.loads(manifest.read_text(encoding="utf-8"))["entries"], [{"path": str(self.root / "team-skills")}])
        self.assertIn("nothing changed", context.remove(self.config, ("codex",))[0])

    def test_manifest_alone_is_removed_with_the_entry(self):
        context.install(self.config, ("antigravity",))
        manifest = self.gemini / "config" / "skills.json"
        self.assertTrue(manifest.is_file())
        context.remove(self.config, ("antigravity",))
        self.assertFalse(manifest.exists())

    def test_manifest_entry_leaves_out_clashing_names_and_non_skill_folders(self):
        (self.gemini / "antigravity-cli" / "skills" / "code-review").mkdir(parents=True)
        (self.claude / "skills" / "code-review").mkdir()
        (self.claude / "skills" / "code-review" / "SKILL.md").write_text("x", encoding="utf-8")
        (self.claude / "skills" / "synced" / "abc").mkdir(parents=True)
        context.install(self.config, ("antigravity",))
        manifest = json.loads((self.gemini / "config" / "skills.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["entries"], [{"path": str(self.claude / "skills"), "exclude": ["code-review", "synced"]}])

    def test_manual_skills_stay_in_claude_across_install_refresh_and_account_sync(self):
        from cli_subagents import codex_context, fsutil, sync
        from cli_subagents.runtimes.codex import SYNC_PLAN

        source = self.claude / "skills"
        dest = self.codex / "skills"
        extra = self.root / "secondary"
        manifest = context.manifest_file(self.config)

        def write(name, body):
            path = source / name / "SKILL.md"
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(body.encode("utf-8"))

        def check(manual, automatic):
            sync.sync(self.codex, extra, SYNC_PLAN, sync.new_report())
            links = fsutil.read_json(self.codex / codex_context.LINKS)
            excluded = fsutil.read_json(manifest)["entries"][0].get("exclude", [])
            for name in manual:
                self.assertIn(name, excluded)
                self.assertNotIn(name, links)
                self.assertTrue((source / name / "SKILL.md").is_file())
                for folder in (dest, extra / "skills"):
                    self.assertFalse(os.path.lexists(folder / name), folder / name)
            for name in automatic:
                self.assertNotIn(name, excluded)
                self.assertIn(name, links)
                for folder in (dest, extra / "skills"):
                    self.assertTrue((folder / name).samefile(source / name), folder / name)

        manual = "---\nname: by-hand\ndisable-model-invocation: true\n---\n"
        auto = "---\ndisable-model-invocation: false\n---\n"
        write("by-hand", manual)
        write("later", auto)
        write("comment", "\ufeff---\r\ndisable-model-invocation: True  # manual\r\n---\r\n")
        write("example", "---\ndescription: |\n  disable-model-invocation: true\n---\n" + manual)
        write("body", "A guide\n" + manual)
        context.install(self.config)
        automatic = {"example", "body", "humanizer"}
        check({"by-hand", "comment"}, automatic | {"later"})
        write("later", manual)
        write("by-hand", auto)
        context.refresh(self.config, dry_run=True)
        check({"by-hand", "comment"}, automatic | {"later"})
        context.refresh(self.config)
        check({"later", "comment"}, automatic | {"by-hand"})
        self.assertEqual(context.refresh(self.config), [])

    def test_manual_refresh_preserves_foreign_and_retargeted_links(self):
        from cli_subagents import fsutil

        source = self.claude / "skills"
        dest = self.codex / "skills"
        manual = "---\ndisable-model-invocation: true\n---\n"
        for name in ("foreign", "retarget", "managed"):
            (source / name).mkdir()
            (source / name / "SKILL.md").write_text("automatic", encoding="utf-8")
        fsutil.make_dir_link(source / "foreign", dest / "foreign", allow_copy=False)
        context.install(self.config)
        fsutil.remove_link(dest / "retarget")
        fsutil.make_dir_link(source / "humanizer", dest / "retarget", allow_copy=False)
        for name in ("foreign", "retarget", "managed"):
            (source / name / "SKILL.md").write_text(manual, encoding="utf-8")
        context.refresh(self.config)
        self.assertFalse(os.path.lexists(dest / "managed"))
        self.assertTrue((dest / "foreign").samefile(source / "foreign"))
        self.assertTrue((dest / "retarget").samefile(source / "humanizer"))

    def test_manual_rule_reaches_upgraded_blocks_and_cross_host_notes(self):
        old = context.render_block(self.claude).replace(f"version {context.CONTEXT_VERSION};", "version 3;")
        old = old.replace("disable-model-invocation", "old-marker")
        for host in context.TARGETS:
            path = context.target_file(self.config, host)
            path.parent.mkdir(exist_ok=True)
            path.write_text("owner text\n" + old, encoding="utf-8")
        context.refresh(self.config)
        parent = self._parent(self.project)
        for host in context.TARGETS:
            path = context.target_file(self.config, host)
            self.assertTrue(path.read_text(encoding="utf-8").startswith("owner text\n"))
            for text in (context.read_block(path), parent_note(parent, host)):
                self.assertIn("disable-model-invocation: true", text)
                self.assertIn("explicitly", text)

    def test_manifest_that_is_not_an_object_is_left_alone(self):
        manifest = self.gemini / "config" / "skills.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text("[1, 2]", encoding="utf-8")
        lines = context.install(self.config, ("antigravity",))
        self.assertTrue(any("Left" in line and "alone" in line for line in lines), lines)
        self.assertEqual(manifest.read_text(encoding="utf-8"), "[1, 2]")

    def test_refresh_rewrites_only_an_older_version_and_keeps_its_claude_folder(self):
        self.assertEqual(context.refresh(self.config), [])  # no block: nothing is added
        self.assertFalse(self.agents.exists())
        other = self.root / "other-claude"
        old = context.render_block(other).replace(
            f"version {context.CONTEXT_VERSION};", "version 0;").replace("Shared context", "Old wording")
        self.agents.write_text("own\n\n" + old + "\n", encoding="utf-8")
        changed = context.refresh(self.config)
        self.assertEqual(len(changed), 1, changed)
        text = self.agents.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("own\n\n"))
        self.assertIn(context.render_block(other), text)  # still names the folder the block named
        self.assertEqual(context.refresh(self.config), [])  # current version: a different folder doesn't count

    def test_job_start_refresh_is_skipped_inside_a_worker(self):
        old = context.render_block(self.claude).replace(f"version {context.CONTEXT_VERSION};", "version 0;")
        self.agents.write_text(old, encoding="utf-8")
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1"}):
            context.refresh_quietly(self.config)
        self.assertIn("version 0;", self.agents.read_text(encoding="utf-8"))
        context.refresh_quietly(self.config)
        self.assertIn(f"version {context.CONTEXT_VERSION};", self.agents.read_text(encoding="utf-8"))

    def test_setup_installs_for_the_given_hosts_only(self):
        report = Report()
        setup_shared_context(self.config, ["claude", "codex"], report)
        self.assertTrue(self.agents.is_file())
        self.assertFalse((self.gemini / "GEMINI.md").exists())
        self.assertTrue(any("Installed shared context" in line for line in report.done), report)
        dry = Report(dry_run=True)
        setup_shared_context(self.config, ["antigravity"], dry)
        self.assertFalse((self.gemini / "GEMINI.md").exists())
        self.assertTrue(dry.done and all(line.startswith("Would") for line in dry.done), dry)

    def test_slug_rule_matches_claude_code_folder_names(self):
        self.assertEqual(context.memory_slug(r"C:\GitHub\CLI-Subagents"), "C--GitHub-CLI-Subagents")
        self.assertEqual(context.memory_slug(r"C:\GitHub\Acme\.worktrees\acme-api-db-load"),
                         "C--GitHub-Acme--worktrees-acme-api-db-load")
        self.assertEqual(context.memory_slug("/home/me/my_app v2"), "-home-me-my-app-v2")

    def test_memory_folder_of_a_linked_worktree_is_the_main_checkouts(self):
        main = self.root / "repo"
        (main / ".git" / "worktrees" / "wt").mkdir(parents=True)
        (main / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        tree = self.root / "trees" / "wt"
        tree.mkdir(parents=True)
        entry = main / ".git" / "worktrees" / "wt"
        (tree / ".git").write_text(f"gitdir: {entry}\n", encoding="utf-8")
        (entry / "gitdir").write_text(f"{tree / '.git'}\n", encoding="utf-8")
        (entry / "commondir").write_text("../..\n", encoding="utf-8")
        memory = self.claude / "projects" / context.memory_slug(main.resolve()) / "memory"
        memory.mkdir(parents=True)
        (tree / "sub").mkdir()
        self.assertEqual(context.memory_dir(tree / "sub", self.claude), memory)
        self.assertEqual(context.memory_dir(main, self.claude), memory)
        self.assertIsNone(context.memory_dir(self.project, self.claude))  # no folder of its own yet

    def test_project_files_come_from_parent_folders_nearest_last(self):
        workspace = self.user_home / "work"
        repo = workspace / "repo"
        (repo / ".claude" / "rules").mkdir(parents=True)
        (workspace / "CLAUDE.md").write_text("workspace", encoding="utf-8")
        (repo / "CLAUDE.local.md").write_text("local", encoding="utf-8")
        (repo / ".claude" / "rules" / "a.md").write_text("rule", encoding="utf-8")
        (self.user_home / "CLAUDE.md").write_text("home", encoding="utf-8")
        (self.user_home / ".claude").mkdir()
        (self.user_home / ".claude" / "CLAUDE.md").write_text("default global", encoding="utf-8")
        memory = self.claude / "projects" / context.memory_slug(repo.resolve()) / "memory"
        memory.mkdir(parents=True)
        found = host_context("claude", str(repo), {"CLAUDE_CONFIG_DIR": str(self.claude)})
        resolved = lambda path: str(path.resolve())  # noqa: E731
        self.assertEqual(found["instructions"], [
            str(self.claude / "CLAUDE.md"), resolved(self.user_home / "CLAUDE.md"), resolved(workspace / "CLAUDE.md"),
            resolved(repo / "CLAUDE.local.md"), resolved(repo / ".claude" / "rules"),
        ])
        self.assertEqual(found["memory"], str(memory))
        # A .claude folder that is a Claude Code config folder (it has projects/) is never a project's.
        (workspace / ".claude" / "projects").mkdir(parents=True)
        (workspace / ".claude" / "CLAUDE.md").write_text("another config folder", encoding="utf-8")
        again = host_context("claude", str(repo), {"CLAUDE_CONFIG_DIR": str(self.claude)})
        self.assertEqual(again["instructions"], found["instructions"])
        # Outside the home folder nothing above it is read; the parent's own skills stay.
        self.assertEqual(found["skills"], [str(self.claude / "skills")])

    def test_codex_parents_stop_at_the_checkout_root(self):
        outer = self.user_home / "outer"
        repo = outer / "repo"
        (repo / ".git").mkdir(parents=True)
        (repo / "pkg").mkdir()
        (outer / "AGENTS.md").write_text("outside the repo", encoding="utf-8")
        (repo / "AGENTS.md").write_text("repo", encoding="utf-8")
        found = host_context("codex", str(repo / "pkg"), {"CODEX_HOME": str(self.codex)})
        self.assertEqual(found["instructions"], [str((repo / "AGENTS.md").resolve())])

    def _parent(self, project: Path) -> dict:
        (project / "CLAUDE.md").write_text("project", encoding="utf-8")
        return host_context("claude", str(project), {"CLAUDE_CONFIG_DIR": str(self.claude)})

    def test_job_note_drops_global_lines_the_block_already_names(self):
        self.project = self.user_home / "project"
        self.project.mkdir()
        parent = self._parent(self.project)
        memory = self.claude / "projects" / "x" / "memory"
        parent["memory"] = str(memory)
        full = parent_note(parent, "codex", self.agents)
        self.assertIn(str(self.claude / "CLAUDE.md"), full)  # no block yet
        context.install(self.config, ("codex",))
        short = parent_note(parent, "codex", self.agents)
        self.assertNotIn(str(self.claude / "CLAUDE.md"), short)
        self.assertNotIn(str(self.claude / "skills"), short)
        self.assertIn(str((self.project / "CLAUDE.md").resolve()), short)
        self.assertIn(str(memory), short)
        # A block from another version, or one naming another Claude folder, doesn't count.
        self.agents.write_text(context.render_block(self.claude).replace(
            f"version {context.CONTEXT_VERSION};", "version 0;"), encoding="utf-8")
        self.assertIn(str(self.claude / "CLAUDE.md"), parent_note(parent, "codex", self.agents))
        self.agents.write_text(context.render_block(self.root / "elsewhere"), encoding="utf-8")
        self.assertIn(str(self.claude / "CLAUDE.md"), parent_note(parent, "codex", self.agents))

    def test_job_note_is_empty_when_the_block_covers_everything(self):
        project = self.user_home / "empty-project"
        project.mkdir()
        parent = host_context("claude", str(project), {"CLAUDE_CONFIG_DIR": str(self.claude)})
        context.install(self.config, ("codex",))
        self.assertEqual(parent_note(parent, "codex", self.agents), "")
        self.assertNotEqual(parent_note(parent, "codex"), "")

    def test_opencode_accepts_parent_folder_files_inside_their_own_folder(self):
        workspace = self.user_home / "work"
        repo = workspace / "repo"
        repo.mkdir(parents=True)
        (workspace / "CLAUDE.md").write_text("workspace", encoding="utf-8")
        (workspace / "notes.md").write_text("not an instruction file", encoding="utf-8")
        parent = host_context("claude", str(repo), {"CLAUDE_CONFIG_DIR": str(self.claude)})
        parent["instructions"].append(str((workspace / "notes.md").resolve()))
        warnings: list[str] = []
        instructions, _, _ = _validated_parent_context(parent, [str(repo)], warnings)
        self.assertIn(str((workspace / "CLAUDE.md").resolve()), instructions)
        self.assertNotIn(str((workspace / "notes.md").resolve()), instructions)
        self.assertEqual(len(warnings), 1, warnings)


if __name__ == "__main__":
    import unittest

    unittest.main()
