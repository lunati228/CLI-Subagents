"""Worker context through the CLI, MCP, and the effective account homes."""
import contextlib
import io
from itertools import product
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from helpers import TempHome
from prop import prop
from cli_subagents import cli, context, fsutil, jobs, tools
from cli_subagents.config import dump_config, load_config
from cli_subagents.runtimes.antigravity import AntigravityRuntime
from cli_subagents.runtimes.base import JobSpec


class WorkerContextTests(TempHome):
    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def setUp(self):
        super().setUp()
        self.claude = Path(os.environ["CLAUDE_CONFIG_DIR"])
        self.codex = Path(os.environ["CODEX_HOME"])
        self.gemini = self.user_home / ".gemini"
        self.cfg = self.home / "config.toml"
        self.write(self.cfg, 'max_depth = 2\n[codex]\nworker_context = true\n'
                   '[[codex.accounts]]\nname = "second"\nhome = ' + json.dumps(str(self.root / "second"))
                   + '\n[antigravity]\nworker_context = true\n')
        self.config = load_config()
        self.write(self.claude / "CLAUDE.md", "global-unique")
        self.write(self.project / "CLAUDE.md", "@AGENTS.md\nproject-unique\n@../private.md")
        self.write(self.project / "AGENTS.md", "native-unique")
        self.write(self.root / "private.md", "never-inline")
        self.write(self.project / ".git/HEAD", "ref: refs/heads/main\n")
        self.memory = self.claude / "projects" / context.memory_slug(self.project.resolve()) / "memory"
        self.write(self.memory / "MEMORY.md", "index-unique\n" * 200 + "never-inline")
        self.write(self.memory / "topic.md", "never-inline")
        self.skill = self.claude / "skills/probe"
        self.write(self.skill / "SKILL.md", "---\nname: probe\ndescription: read the probe\n---\n[answer](ref.md)")
        self.write(self.skill / "ref.md", "reference-unique")
        context.install(self.config)

    def verify(self, text):
        for marker in ("global-unique", "project-unique"):
            self.assertEqual(text.count(marker), 1, marker)
        self.assertEqual(text.count("index-unique"), 200)
        for marker in ("native-unique", "never-inline", "reference-unique"):
            self.assertNotIn(marker, text)

    def test_required_project_docs_follow_attempts_and_compaction(self):
        for runtime in ("codex", "claude"):
            with self.subTest(runtime=runtime):
                self.write(self.project / "plan.md", "required-plan-one")
                start = tools.call("subagent_start", {"access": "read", "prompt": "go", "runtime": runtime,
                                   "cwd": str(self.project), "read_first": ["plan.md", "plan.md"]})
                first = start["job_id"]
                self.assertEqual(jobs.wait_for(first, 60)["outcome"], "success")
                launch = self.records()[-1]
                self.assertEqual(launch["stdin"].count("required-plan-one"), 1)
                self.assertNotIn("required-plan-one", str(launch["argv"]))
                self.write(self.project / "plan.md", "required-plan-two")
                if runtime == "claude":
                    cmd = ["hook", "read-first", first]
                    settings = fsutil.read_json(jobs.job_dir(first) / "settings.json")
                    self.assertIn("read-first", str(settings["hooks"]["SessionStart"]))
                else:
                    cmd = ["context", "hook"]
                    self.assertEqual(launch["env"]["CLI_SUBAGENTS_READ_FIRST"], "1")
                hook = subprocess.run([sys.executable, "-m", "cli_subagents", *cmd],
                                      input=json.dumps({"cwd": str(self.project), "source": "compact"}),
                                      capture_output=True, text=True, env=launch["env"], timeout=20)
                self.assertIn("required-plan-two", hook.stdout, hook.stderr)
                resumed = tools.call("subagent_resume", {"job_id": first})["new_job"]["job_id"]
                self.assertEqual(jobs.wait_for(resumed, 60)["outcome"], "success")
                self.assertIn("required-plan-two", self.records()[-1]["stdin"])
                (self.project / "plan.md").unlink()
                with self.assertRaisesRegex(ValueError, "read_first"):
                    jobs.create_job(runtime=runtime, prompt="more", cwd=str(self.project), resume_job=resumed)

    def test_reject_unsafe_or_unreadable_documents(self):
        self.write(self.project / "big.md", "a" * 131073)
        self.write(self.project / "empty.md", "")
        for name in ("../private.md", str(self.root / "private.md"), "x.txt", "a:stream.md", "missing.md",
                     "big.md", "empty.md", "", "sub/../../private.md"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "read_first"):
                jobs.create_job(runtime="codex", prompt="read", cwd=str(self.project), read_first=[name])
        self.assertFalse(self.records())

    def test_secondary_hook_install_does_not_transfer_trust_or_user_hooks(self):
        second = self.root / "second"
        self.write(second / "config.toml", "# private home")
        self.write(second / "hooks.json", '{"hooks":{"Stop":[{"hooks":[{"command":"own-handler"}]}]}}')
        self.write(second / "AGENTS.md", "owned by user")
        args = ["context", "--target", "codex", "--account", "second"]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(args + ["--install", "--dry-run"]), 0)
            self.assertNotIn("SessionStart", fsutil.read_json(second / "hooks.json")["hooks"])
            for _ in range(2):
                self.assertEqual(cli.main(args + ["--install"]), 0)
            handlers = fsutil.read_json(second / "hooks.json")["hooks"]
            self.assertEqual(len(handlers["SessionStart"]), 1)
            self.assertIn("own-handler", str(handlers["Stop"]))
            self.assertEqual(cli.main(args + ["--status"]), 0)
            self.assertEqual(cli.main(args + ["--remove"]), 0)
        self.assertNotIn("SessionStart", fsutil.read_json(second / "hooks.json")["hooks"])
        self.assertEqual((second / "config.toml").read_text(), "# private home")
        self.assertEqual((second / "AGENTS.md").read_text(), "owned by user")
        self.assertFalse((second / "skills").exists())

    @prop(cases=80)
    def test_required_documents_appear_once_in_requested_order(self, g):
        names = g.list(lambda: g.choice(["plan.md", "research/notes.md", "a b.md"]), low=1, high=8)
        for name in set(names):
            self.write(self.project / name, "unique " + name)
        text = context.required_context(str(self.project), names)
        markers = ["unique " + name for name in dict.fromkeys(names)]
        self.assertEqual([line for line in text.splitlines() if line.startswith("unique ")], markers)

    def test_scopes_and_imports_are_not_flattened(self):
        self.write(self.claude / "CLAUDE.md", "@global-basics.md")
        self.write(self.claude / "global-basics.md", "global-unique")
        self.write(self.project / ".claude/rules/nested/web.md", "---\npaths: [site/**]\n---\nnever-inline")
        body = context.session_context(self.project, self.claude, {self.project / "AGENTS.md"}, worker=True)
        self.verify(body)
        self.assertIn("web.md", body)

    def test_omitted_resume_access_cannot_promote_a_read_job(self):
        first = tools.call("subagent_start", {"access": "read", "prompt": "read",
                           "cwd": str(self.project), "runtime": "codex", "strict_pins": True})["job_id"]
        self.assertEqual(jobs.wait_for(first, 60)["outcome"], "success")
        second = tools.call("subagent_start", {"resume_job": first, "prompt": "more",
                            "cwd": str(self.project), "runtime": "codex"})["job_id"]
        self.assertEqual(jobs.wait_for(second, 60)["outcome"], "success")
        self.assertEqual(jobs.read_spec(second).access, "read")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            cli.main(["start", "again", "--runtime", "codex", "--resume-job", first, "--cwd", str(self.project)])
        third = json.loads(output.getvalue())["job_id"]
        self.assertEqual(jobs.wait_for(third, 60)["outcome"], "success")
        self.assertEqual(jobs.read_spec(third).access, "read")
        self.assertIn("sandbox_mode=read-only", self.records()[-1]["argv"])

    def test_worker_hook_only_reinjects_on_opted_in_compaction(self):
        from cli_subagents import codex_context
        for enabled, event in product(("0", "1"), ("startup", "resume", "compact")):
            out = io.StringIO()
            payload = json.dumps({"source": event, "cwd": str(self.project)})
            with patch.dict(os.environ, {"CLI_SUBAGENTS_JOB_ID": "job", "CLI_SUBAGENTS_WORKER_CONTEXT": enabled}), \
                    patch("sys.stdin", io.StringIO(payload)), contextlib.redirect_stdout(out):
                codex_context.run_hook(self.claude)
            if enabled == "1" and event == "compact":
                self.verify(json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"])
            else:
                self.assertEqual(out.getvalue(), "")

    def test_codex_cli_then_mcp_resume(self):
        run = subprocess.run([sys.executable, "-m", "cli_subagents", "run", "--runtime", "codex",
                              "--cwd", str(self.project), "--access", "read", "probe-task"],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        first = self.records()[-1]
        self.verify(first["stdin"])
        self.assertNotIn("global-unique", str(first["argv"]))
        self.assertTrue(first["stdin"].endswith("probe-task"))
        other = Path(first["env"]["CODEX_HOME"])
        self.assertEqual(other, self.root / "second")
        self.assertEqual((other / "skills/probe/ref.md").read_text(), "reference-unique")
        self.assertFalse((other / "hooks.json").exists())
        previous = jobs.list_jobs()[0]["job_id"]
        self.write(self.claude / "CLAUDE.md", "global-unique\nnew-version")
        job = tools.call("subagent_start", {"runtime": "codex", "resume_job": previous,
                         "prompt": "continued", "access": "read", "cwd": str(self.project)}, client="claude-code")
        self.assertEqual(jobs.wait_for(job["job_id"], 60)["outcome"], "success")
        last = self.records()[-1]
        self.assertIn("resume", last["argv"])
        self.verify(last["stdin"])
        self.assertIn("new-version", last["stdin"])

    def test_antigravity_private_attempt(self):
        runtime = AntigravityRuntime()
        config = self.config.runtime("antigravity")
        original = (self.gemini / "GEMINI.md").read_bytes()
        for resume in (None, "conversation"):
            with self.subTest(resume=resume), patch.object(runtime, "worker_home", return_value=self.root / "other"):
                self.write(self.project / "plan.md", "required-project-plan")
                spec = JobSpec("probe-job", "antigravity", "task", str(self.project), access="read",
                               resume_session=resume, read_first=["plan.md"])
                with runtime.prepare_attempt(config, config.primary_account(), spec) as report:
                    private = Path(report["worker_home"]) / ".gemini/GEMINI.md"
                    self.assertFalse(private.samefile(self.gemini / "GEMINI.md"))
                    self.verify(private.read_text(encoding="utf-8"))
                    self.assertIn("required-project-plan", private.read_text(encoding="utf-8"))
                    self.assertEqual((self.gemini / "GEMINI.md").read_bytes(), original)
                self.assertFalse(private.exists())
        self.write(self.project / "plan.md", "A" * 24001)
        with patch.object(runtime, "worker_home", return_value=self.root / "other"), \
                self.assertRaisesRegex(ValueError, "24000"), runtime.prepare_attempt(config, config.primary_account(), spec):
            self.fail("never start an attempt with truncated required documents")

    def test_opt_in_and_matching_source_are_both_required(self):
        from cli_subagents.runtimes.codex import CodexRuntime
        config = self.config.runtime("codex")
        self.assertTrue(config.worker_context)
        self.assertIn("worker_context = true", dump_config(self.config))
        for enabled, installed, override, resume, depth in product((False, True), repeat=5):
            with self.subTest(enabled=enabled, installed=installed, override=override, resume=resume, depth=depth):
                config.worker_context = enabled
                self.write(self.codex / "AGENTS.md", context.render_block(self.claude) if installed else "my instructions")
                alt = self.codex / "AGENTS.override.md"
                if override:
                    self.write(alt, "use this instead")
                else:
                    alt.unlink(missing_ok=True)
                spec = JobSpec("probe-job", "codex", "task", str(self.project), access="read",
                               resume_session="session" if resume else None, depth=1 + int(depth))
                launch = CodexRuntime().launch(config, config.primary_account(), spec, "task", {})
                self.assertEqual("global-unique" in launch.stdin, enabled and installed and not override)
                self.assertNotIn("never-inline", launch.stdin)
        self.write(self.cfg, '[codex]\nworker_context = "false"\n')
        with self.assertRaisesRegex(ValueError, "worker_context"):
            load_config()

    def test_user_skills_and_overrides(self):
        from cli_subagents.hosts import host_context
        self.write(self.project / "AGENTS.override.md", "preferred")
        self.write(self.user_home / ".agents/skills/probe/SKILL.md", "own version")
        context.refresh(self.config)
        self.assertFalse(os.path.lexists(self.codex / "skills/probe"))
        self.assertIn("probe", fsutil.read_json(self.gemini / "config/skills.json")["entries"][0]["exclude"])
        parent = host_context("codex", str(self.project))
        self.assertIn(str(self.project / "AGENTS.override.md"), parent["instructions"])
        self.assertNotIn(str(self.project / "AGENTS.md"), parent["instructions"])
