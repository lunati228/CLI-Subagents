"""Claude's global skills in the effective home agy actually launches with."""

import json
import os
from pathlib import Path

from test_antigravity import AgyHome

from cli_subagents import context, hosts, jobs, sync
from cli_subagents.agy_review.rules import decide
from cli_subagents.config import load_config
from cli_subagents.runtimes.antigravity import AntigravityRuntime
from cli_subagents.runtimes.base import JobSpec


class SharedSkills(AgyHome):
    def setUp(self):
        super().setUp()
        self.gemini = self.user_home / ".gemini"
        self.write_agy_config(extra='reviewer = "off"')
        self.config = self.runtime_config()
        self.runtime = AntigravityRuntime()
        self.spec = JobSpec("sample", "antigravity", "task", str(self.project), access="read")
        self.extra = self.config.find("a1")
        self.destination = self.extra.home / ".gemini/config/skills.json"
        self.skills = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "skills"
        for name in ("sample", "private", "manual", "collision"):
            folder = self.skills / name
            folder.mkdir(parents=True)
            manual = "disable-model-invocation: true\n" if name == "manual" else ""
            (folder / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: read the fixture\n{manual}---\n[answer](references/value.txt)\n",
                encoding="utf-8",
            )
        self.reference = self.skills / "sample/references/value.txt"
        self.reference.parent.mkdir()
        self.reference.write_text("answer-736", encoding="utf-8")
        (self.gemini / "config/skills/collision").mkdir(parents=True)
        context.install(load_config(), ("antigravity",))
        self.source = self.gemini / "config/skills.json"
        self.entry = {"path": str(self.skills), "exclude": ["private", "manual", "collision"]}
        self.write_source()

    def write_source(self):
        data = {"entries": [{"path": str(self.root / "other")}, self.entry], "imports": [{"path": "other.json"}]}
        self.source.write_text(json.dumps(data), encoding="utf-8")

    def read_reference(self, entry):
        skills = Path(entry["path"]).expanduser()
        skill = skills / "sample/SKILL.md"
        link = skill.read_text(encoding="utf-8").split("[answer](")[1].split(")")[0]
        return (skill.parent / link).read_text(encoding="utf-8")

    def test_primary_and_extra_attempts_share_the_direct_reference_without_other_entries(self):
        self.spec.parent = hosts.host_context("claude", self.spec.cwd)
        context.refresh(load_config())
        direct = self.read_reference(self.entry)
        self.assertEqual(direct, "answer-736")
        for account in (self.config.primary_account(), self.extra):
            with self.subTest(account=account.name), self.runtime.prepare_attempt(self.config, account, self.spec) as setup:
                launch = self.runtime.launch(self.config, account, self.spec, "task", setup)
                home = Path(launch.env["HOME"])
                self.assertEqual(home, Path(launch.env["USERPROFILE"]))
                self.assertNotEqual(home, self.user_home)
                self.assertNotEqual(home, self.extra.home)
                path = home / ".gemini/config/skills.json"
                self.assertTrue(path.is_file())
                self.assertFalse(path.samefile(self.source))
                manifest = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(manifest, {"entries": [{"path": str(self.skills), "exclude": ["collision", "manual", "private"]}]})
                self.assertEqual(self.read_reference(manifest["entries"][0]), direct)
                review = json.loads(Path(launch.env["AGY_REVIEW_CONTEXT"]).read_text(encoding="utf-8"))

                def action(tool, value):
                    return decide({"name": tool, "args": {"path": str(value)}}, {}, review).action

                self.assertEqual(action("read_file", self.reference), "approve")
                self.assertNotEqual(action("write_file", self.reference), "approve")
                self.assertNotEqual(action("read_file", self.skills / "private/SKILL.md"), "approve")
                self.assertEqual(action("read_file", self.reference.parent / ".env"), "deny")

    def prepare(self):
        return self.runtime.prepare(self.config, self.extra, self.spec)

    def test_home_skill_collision_keeps_the_native_reference(self):
        user = self.user_home / ".agents/skills/sample"
        user.mkdir(parents=True)
        (user / "SKILL.md").write_text("native")
        context.refresh(load_config())
        with self.runtime.prepare_attempt(self.config, self.extra, self.spec) as setup:
            worker = Path(setup["worker_home"])
            self.assertEqual((worker / ".agents/skills/sample/SKILL.md").read_text(), "native")
            entry, = json.loads((worker / ".gemini/config/skills.json").read_text())["entries"]
            self.assertIn("sample", entry["exclude"])
            self.assertIn("private", entry["exclude"])

    def test_custom_source_restrictions_survive_refresh(self):
        self.entry["include_only"] = ["sample"]
        self.write_source()
        original = self.source.read_bytes()
        context.refresh(load_config())
        self.assertEqual(self.source.read_bytes(), original)
        self.prepare()
        self.assertFalse(self.destination.exists())

    def test_interactive_tilde_refresh_and_opt_out(self):
        self.entry["path"] = "~/.claude/skills"
        self.skills.parent.rename(self.user_home / ".claude")
        self.skills = self.user_home / ".claude/skills"
        (self.gemini / "GEMINI.md").write_text(context.render_block(self.skills.parent), encoding="utf-8")
        self.entry["exclude"] = ["private"]
        self.write_source()
        self.prepare()
        self.assertTrue(self.destination.is_file())
        entry, = json.loads(self.destination.read_text(encoding="utf-8"))["entries"]
        self.assertEqual(entry["path"], str(self.skills))
        self.assertEqual(entry["exclude"], ["collision", "manual", "private"])
        self.assertEqual(self.read_reference(entry), "answer-736")
        with self.runtime.prepare_attempt(self.config, self.extra, self.spec) as setup:
            worker = Path(setup["worker_home"]) / ".gemini/config/skills.json"
            self.assertEqual(worker.read_bytes(), self.destination.read_bytes())
        self.assertFalse(self.prepare()["conflicts"])
        self.entry["exclude"] = ["sample", "private"]
        self.write_source()
        self.prepare()
        self.assertIn("sample", json.loads(self.destination.read_text(encoding="utf-8"))["entries"][0]["exclude"])
        self.source.unlink()
        self.prepare()
        self.assertFalse(self.destination.exists())

    def test_foreign_and_edited_files_survive_refresh_and_removal(self):
        self.destination.parent.mkdir(parents=True)
        own = '{"entries":[{"path":"local"}]}'
        self.destination.write_text(own, encoding="utf-8")
        self.assertTrue(any("skills.json" in line for line in self.prepare()["conflicts"]))
        self.assertEqual(self.destination.read_text(encoding="utf-8"), own)
        self.destination.unlink()
        self.prepare()
        self.assertTrue(self.destination.is_file())
        self.destination.write_text(own, encoding="utf-8")
        self.assertTrue(self.prepare()["conflicts"])
        self.source.unlink()
        self.assertTrue(self.prepare()["conflicts"])
        self.assertEqual(self.destination.read_text(encoding="utf-8"), own)

    def test_no_guessing_from_unmanaged_or_malformed_entries(self):
        for body in ("[", '{"entries":[]}', '{"entries":[{"path":"~/other"}]}',
                     json.dumps({"entries": [{**self.entry, "include_only": ["sample"]}]})):
            with self.subTest(body=body):
                self.source.write_text(body, encoding="utf-8")
                self.prepare()
                self.assertFalse(self.destination.exists())

    def test_fake_job_reference_reads_are_allowed_by_the_worker_hook_but_writes_are_denied(self):
        calls = [
            {"name": "read_file", "args": {"path": str(self.reference)}},
            {"name": "write_file", "args": {"path": str(self.reference)}},
            {"name": "read_file", "args": {"path": str(self.reference.parent / ".env")}},
        ]
        status = self.run_job(access="read", prompt="FAKE_AGY_TOOLS: " + json.dumps(calls))
        self.assertEqual(status["outcome"], "success", status)
        result = jobs.read_result(status["job_id"])["result"].splitlines()
        self.assertEqual(result[-3:], ["read_file: auto_approve", "write_file: deny", "read_file: deny"])

    def test_generated_files_validate_names_and_do_not_link_or_modify_source(self):
        plan = sync.SyncPlan(files=("skills.json",))
        source = self.source.read_bytes()
        dest = self.extra.home / "skills.json"
        for name in ("../escape", "/absolute", "sub/file", "drive:relative", "a\\b", sync.MANIFEST):
            with self.subTest(name=name), self.assertRaises(ValueError):
                sync.sync(self.source.parent, dest.parent, plan, sync.new_report(), generated={name: b"value"})
        for value in (b"filtered", b"", b"updated", None):
            with self.subTest(value=value):
                for _ in range(2):
                    report = sync.new_report()
                    sync.sync(self.source.parent, dest.parent, plan, report, generated={"skills.json": value})
                    self.assertFalse(report["conflicts"])
                    if value is not None:
                        self.assertFalse(dest.samefile(self.source))
                        self.assertEqual(dest.read_bytes(), value)
                    else:
                        self.assertFalse(dest.exists())
                    self.assertEqual(self.source.read_bytes(), source)

    def test_replacing_a_managed_file_with_identical_user_content_transfers_ownership(self):
        self.prepare()
        other = self.root / "replacement"
        other.write_bytes(self.destination.read_bytes())
        other.replace(self.destination)
        self.source.unlink()
        self.assertTrue(self.prepare()["conflicts"])
        self.assertTrue(self.destination.is_file())

    def test_generated_override_does_not_claim_user_files(self):
        path = self.extra.home / "skills.json"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"same")
        for data in (b"same", b"different", None):
            report = sync.new_report()
            sync.sync(self.source.parent, path.parent, sync.SyncPlan(), report, generated={"skills.json": data})
            self.assertEqual(path.read_bytes(), b"same")
