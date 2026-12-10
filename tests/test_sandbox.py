"""csa's MXC sandbox: policy, decisions, runner integration and the OpenCode view.

Everything runs against tests/fake_wxc.py and tests/fake_opencode.py; no real
MXC, OpenCode or agent CLI starts here.
"""

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from fake_wxc import split_windows
from helpers import TempHome
from test_opencode import OpenCodeHome

from cli_subagents import fsutil, jobs, messages, sandbox
from cli_subagents.config import SandboxSettings, dump_config, load_config
from cli_subagents.fsutil import read_json
from cli_subagents.sandbox import mxc, policy
from cli_subagents.sandbox.policy import PolicyError
from cli_subagents.sandbox.backends.mxc import Grants
from cli_subagents.sandbox.backends import mxc as mxc_backend

FAKE_WXC = Path(__file__).with_name("fake_wxc.py")
WXC_COMMAND = json.dumps([sys.executable, str(FAKE_WXC)])


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._temp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self._env = patch.dict(os.environ, {"CLI_SUBAGENTS_HOME": str(self.root / "csa")})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._temp.cleanup()

    def request(self, grants=None, env=None, argv=None):
        grants = grants or Grants(workspaces=[str(self.project)])
        return mxc_backend.request(argv or [sys.executable, "-c", "print(1)"], str(self.project),
                              env if env is not None else {"PATH": os.environ.get("PATH", "")}, grants)

    def test_request_shape(self):
        data = self.request()
        self.assertEqual((data["version"], data["containment"]), ("1.0.0", "processcontainer"))
        self.assertEqual(data["fallback"], {"allowDaclMutation": False})
        self.assertEqual(data["ui"], {"disable": False, "clipboard": "none", "injection": False})
        self.assertEqual(data["network"], {"egress": {"default": "allow"}, "ingress": {"default": "deny", "hostLoopback": "deny"}})
        self.assertNotIn("telemetry", data)
        self.assertEqual(data["process"]["timeout"], 0)
        self.assertTrue(data["process"]["inheritDefaultEnv"])
        self.assertEqual(data["process"]["cwd"], str(self.project))
        self.assertEqual(data["filesystem"]["readwritePaths"], [str(self.project)])
        roots = data["processContainer"]["filesystem"]["enumeratePaths"]
        self.assertEqual(roots, [str(Path(self.project.anchor))])
        # Never a read grant on a drive root: on BaseContainer it exposes the whole drive.
        for path in data["filesystem"]["readonlyPaths"]:
            self.assertNotEqual(Path(path), Path(Path(path).anchor))

    def test_command_line_round_trips_through_windows_splitting(self):
        argv = [sys.executable, "plain", "with space", 'quote"inside', "trailing\\", "a\\\\b c", "", "%PATH%&|<>"]
        data = self.request(argv=argv)
        self.assertEqual(split_windows(data["process"]["commandLine"]), [str(Path(sys.executable)), *argv[1:]])

    def test_relative_program_is_resolved_or_refused(self):
        folder = self.root / "bin"
        folder.mkdir()
        program = folder / ("tool.exe" if os.name == "nt" else "tool")
        program.write_text("", encoding="utf-8")
        program.chmod(0o755)
        data = self.request(argv=["tool", "--x"], env={"PATH": str(folder), "PATHEXT": ".EXE"})
        self.assertEqual(split_windows(data["process"]["commandLine"])[0].lower(), str(program).lower())
        with self.assertRaises(PolicyError):
            self.request(argv=["no-such-tool-anywhere"], env={"PATH": str(folder)})

    def test_dirname_program_resolves_against_command_cwd_not_host_cwd(self):
        # SBX-28: a program with a folder part ("bin/tool") is resolved from the
        # command's cwd, never from this process's cwd (where a decoy sits).
        folder = self.project / "bin"
        folder.mkdir()
        name = "tool.exe" if os.name == "nt" else "tool"
        program = folder / name
        program.write_text("fixture", encoding="utf-8")
        program.chmod(0o755)
        decoy = self.root / "decoy" / "bin" / name
        decoy.parent.mkdir(parents=True)
        decoy.write_text("decoy", encoding="utf-8")
        decoy.chmod(0o755)
        host_cwd = os.getcwd()
        os.chdir(decoy.parent.parent)
        try:
            data = self.request(argv=[f"bin/{name}", "--x"])
        finally:
            os.chdir(host_cwd)
        self.assertEqual(split_windows(data["process"]["commandLine"])[0].lower(), str(program).lower())

    @unittest.skipUnless(os.name == "nt", "PowerShell signature script is Windows-only")
    def test_signature_script_round_trips_a_non_ascii_path_as_utf8(self):
        # SBX-18: the script must set UTF-8 console output (and read UTF-8 input),
        # or a signed file under a non-ASCII folder comes back mangled and the
        # result defaults to "Unknown".
        from cli_subagents.sandbox.integrations.command import powershell

        self.assertIn("[Console]::OutputEncoding", mxc._SIGNATURE_SCRIPT)
        target = self.root / "café-☃.exe"
        target.write_bytes(Path(sys.executable).read_bytes())  # a real, unsigned PE
        done = subprocess.run(
            [powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-Command", mxc._SIGNATURE_SCRIPT],
            input=json.dumps([str(target)], ensure_ascii=False).encode("utf-8"),
            capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", errors="replace"))
        items = json.loads(done.stdout.decode("utf-8"))
        self.assertEqual(items[0]["path"], str(target))
        # A real PE is Valid (signed interpreter) or NotSigned (unsigned one);
        # either way the non-ASCII path reached Get-AuthenticodeSignature intact.
        self.assertIn(items[0]["status"], ("Valid", "NotSigned"))

    def _shadow_psmodulepath(self):
        """Folder holding a fake Microsoft.PowerShell.Security module.

        Its Get-AuthenticodeSignature always reports HashMismatch, so any
        code path that loads it via PSModulePath autoload is caught.
        """
        shadow = self.root / "shadow-modules" / "Microsoft.PowerShell.Security"
        shadow.mkdir(parents=True)
        (shadow / "Microsoft.PowerShell.Security.psm1").write_text(
            "function Get-AuthenticodeSignature { param([string]$LiteralPath) "
            "[pscustomobject]@{ Status = 'HashMismatch'; SignerCertificate = $null } }\n"
            "Export-ModuleMember -Function Get-AuthenticodeSignature\n",
            encoding="utf-8")
        (shadow / "Microsoft.PowerShell.Security.psd1").write_text(
            "@{\n"
            "  RootModule = 'Microsoft.PowerShell.Security.psm1'\n"
            "  ModuleVersion = '0.0.0.1'\n"
            "  GUID = '11111111-2222-3333-4444-555555555555'\n"
            "  FunctionsToExport = 'Get-AuthenticodeSignature'\n"
            "}\n",
            encoding="utf-8")
        return shadow.parent

    @unittest.skipUnless(os.name == "nt", "PowerShell signature script is Windows-only")
    def test_signature_script_ignores_shadowing_psmodulepath(self):
        # The script itself (not just signatures()' env strip) must load
        # Microsoft.PowerShell.Security by full $PSHOME path: this is the
        # exact path CI hit, where 5.1 autoloaded PowerShell 7's copy.
        from cli_subagents.sandbox.integrations.command import powershell

        target = self.root / "café-☃.exe"
        target.write_bytes(Path(sys.executable).read_bytes())  # a real PE
        env = {key: value for key, value in os.environ.items() if key.lower() != "psmodulepath"}
        env["PSModulePath"] = str(self._shadow_psmodulepath())
        done = subprocess.run(
            [powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-Command", mxc._SIGNATURE_SCRIPT],
            input=json.dumps([str(target)], ensure_ascii=False).encode("utf-8"),
            capture_output=True, timeout=60, env=env)
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", errors="replace"))
        items = json.loads(done.stdout.decode("utf-8"))
        self.assertEqual(items[0]["path"], str(target))
        self.assertIn(items[0]["status"], ("Valid", "NotSigned"))

    @unittest.skipUnless(os.name == "nt", "PowerShell signature script is Windows-only")
    def test_signatures_ignore_shadowing_psmodulepath(self):
        # A PSModulePath inherited from PowerShell 7 (or planted earlier) must
        # not shadow Windows PowerShell's own Microsoft.PowerShell.Security:
        # 5.1 autoload would fail to load it (CI) or run a fake command.
        target = self.root / "café-☃.exe"
        target.write_bytes(Path(sys.executable).read_bytes())  # a real PE
        with patch.dict(os.environ, {"PSModulePath": str(self._shadow_psmodulepath())}):
            result = mxc.signatures([target])
        self.assertEqual(list(result), [str(target)])
        self.assertIn(result[str(target)]["status"], ("Valid", "NotSigned"))

    def test_environment_entries(self):
        data = self.request(env={"PATH": "p", "TMPDIR": "/tmp", "=C:": "C:\\x", "GOOD": "a=b", "BAD\0": "x"})
        self.assertIn("PATH=p", data["process"]["env"])
        self.assertIn("GOOD=a=b", data["process"]["env"])
        self.assertFalse(any(entry.startswith(("TMPDIR=", "=C:", "BAD")) for entry in data["process"]["env"]))
        shown = mxc_backend.redacted(data)
        self.assertEqual(shown["process"]["env"], ["GOOD", "PATH"])
        self.assertEqual(data["process"]["env"][0].split("=", 1)[1] if data["process"]["env"] else "", "p")

    def test_workspace_protections(self):
        (self.project / ".git").mkdir()
        (self.project / ".vscode").mkdir()
        (self.project / "opencode.json").write_text("{}", encoding="utf-8")
        data = self.request()
        readonly = data["filesystem"]["readonlyPaths"]
        denied = data["filesystem"]["deniedPaths"]
        for name in (".git", ".vscode", "opencode.json"):
            self.assertIn(str(self.project / name), readonly)
        for name in (".claude", ".opencode", ".codex", ".agents", ".husky", "opencode.jsonc"):
            self.assertIn(str(self.project / name), denied)

    def test_worktree_git_file_grants_its_git_dirs_read_only(self):
        main = self.root / "main" / ".git"
        gitdir = main / "worktrees" / "wt"
        gitdir.mkdir(parents=True)
        (main / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (gitdir / "HEAD").write_text("ref: refs/heads/wt\n", encoding="utf-8")
        (gitdir / "gitdir").write_text(f"{self.project / '.git'}\n", encoding="utf-8")
        (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
        (self.project / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
        data = self.request()
        readonly = data["filesystem"]["readonlyPaths"]
        self.assertIn(str(self.project / ".git"), readonly)
        self.assertIn(str(gitdir.resolve()), readonly)
        self.assertIn(str(main.resolve()), readonly)

    def test_unverified_worktree_git_targets_are_never_granted(self):
        unrelated = self.root / "unrelated-host-data"
        unrelated.mkdir()
        (self.project / ".git").write_text(f"gitdir: {unrelated}\n", encoding="utf-8")
        data = self.request()
        self.assertNotIn(str(unrelated.resolve()), data["filesystem"]["readonlyPaths"])
        # Valid worktree back-pointer with a forged commondir pointing outside the repo.
        main = self.root / "main" / ".git"
        gitdir = main / "worktrees" / "wt"
        gitdir.mkdir(parents=True)
        (gitdir / "gitdir").write_text(f"{self.project / '.git'}\n", encoding="utf-8")
        (gitdir / "commondir").write_text(f"{unrelated}\n", encoding="utf-8")
        (self.project / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
        data = self.request()
        self.assertIn(str(gitdir.resolve()), data["filesystem"]["readonlyPaths"])
        self.assertNotIn(str(unrelated.resolve()), data["filesystem"]["readonlyPaths"])
    @unittest.skipUnless(sys.platform == "win32", "Windows UNC path rejection before resolution")
    def test_network_worktree_git_targets_are_never_resolved(self):
        (self.project / ".git").write_text("gitdir: //csa-fixture-host/share/repo\n", encoding="utf-8")
        real_orig = policy._real

        def guarded_real(value):
            if "csa-fixture-host" in str(value):
                raise AssertionError(f"resolved network gitdir: {value}")
            return real_orig(value)

        with patch.object(policy, "_real", side_effect=guarded_real):
            self.assertEqual(policy.git_dirs_of_worktree(self.project / ".git", workspace=str(self.project)), [])

    def test_enclosing_repository_git_dir(self):
        (self.root / ".git").mkdir()
        sub = self.project / "sub"
        sub.mkdir()
        self.assertEqual(policy.enclosing_git_dir(str(sub)), [str((self.root / ".git").resolve())])

    def test_refuses_to_make_profile_settings_or_csa_writable(self):
        home = Path.home().resolve()
        for path in (Path(home.anchor), home, home / ".claude", self.root / "csa", self.root / "csa" / "jobs"):
            with self.subTest(path=path):
                with self.assertRaises(PolicyError):
                    policy.check_workspace(str(path))
        agent = self.root / "agent-home"
        agent.mkdir()
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(agent)}):
            with self.assertRaises(PolicyError):
                policy.check_workspace(str(agent / "skills"))
        if os.name == "nt":
            with self.assertRaises(PolicyError):
                policy.check_workspace(str(home / "AppData"))
        self.assertEqual(policy.check_workspace(str(self.project)), str(self.project))

    def test_protected_metadata_directory_cannot_be_a_writable_workspace(self):
        for rel in (".git", ".git/hooks", ".claude", ".vscode", ".husky"):
            folder = self.project / rel
            folder.mkdir(parents=True, exist_ok=True)
            with self.subTest(rel=rel), self.assertRaises(PolicyError):
                policy.check_workspace(str(folder))

    def test_registered_account_homes_are_private_even_when_disabled(self):
        account_home = self.project / "profiles" / "qa"
        account_home.mkdir(parents=True)
        (self.root / "csa").mkdir(exist_ok=True)
        (self.root / "csa" / "config.toml").write_text(
            f'[codex]\n[[codex.accounts]]\nname = "qa"\nhome = {json.dumps(str(account_home))}\nenabled = false\n',
            encoding="utf-8",
        )
        self.assertIn(str(account_home.resolve()), policy.private_roots())
        with self.assertRaises(PolicyError):
            policy.check_workspace(str(self.project))
        with self.assertRaises(PolicyError):
            policy.check_workspace(str(account_home))
        other = self.root / "other-project"
        other.mkdir()
        built = policy.command_policy([str(other)], {})
        self.assertIn(str(account_home.resolve()), built.denied)

    def test_read_grants_inside_workspaces_are_dropped_except_pinned(self):
        inner = self.project / "venv" / "Scripts"
        inner.mkdir(parents=True)
        pinned = self.project / "src" / "cli_subagents"
        pinned.mkdir(parents=True)
        outside = self.root / "tools"
        outside.mkdir()
        data = self.request(Grants(workspaces=[str(self.project)], readonly=[str(inner), str(outside)], pinned=[str(pinned)]))
        readonly = data["filesystem"]["readonlyPaths"]
        self.assertNotIn(str(inner), readonly)
        self.assertIn(str(outside), readonly)
        self.assertIn(str(pinned), readonly)
        with self.assertRaises(PolicyError):
            self.request(Grants(workspaces=[str(self.project)], readonly=[str(Path(self.project.anchor))]))

    def test_toolchain_dirs_skip_home_ancestors_windows_and_agent_homes(self):
        home = Path.home().resolve()
        tools = self.root / "tools"
        tools.mkdir()
        agent = self.root / "agent"
        (agent / "bin").mkdir(parents=True)
        path = os.pathsep.join([str(tools), str(home), str(Path(home.anchor)), str(self.root / "missing"), str(agent / "bin")])
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(agent)}):
            found = policy.toolchain_dirs({"PATH": path})
        self.assertIn(str(tools), found)
        for blocked in (str(home), str(Path(home.anchor)), str(self.root / "missing"), str(agent / "bin")):
            self.assertNotIn(blocked, found)
        if os.name == "nt":
            windows = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
            self.assertNotIn(str(windows), policy.toolchain_dirs({"PATH": str(windows)}))

    def test_credential_folders_are_hidden_unless_granted(self):
        data = self.request()
        self.assertIn(str((Path.home() / ".ssh").resolve()), data["filesystem"]["deniedPaths"])

    def test_xdg_git_credentials_and_custom_cargo_credentials_are_denied(self):
        xdg = self.root / "xdg-config"
        git_dir = xdg / "git"
        git_dir.mkdir(parents=True)
        (git_dir / "config").write_text("[user]\nname = Test\n", encoding="utf-8")
        (git_dir / "credentials").write_text("https://user:token@example.com\n", encoding="utf-8")
        cargo = self.root / "custom-cargo"
        cargo.mkdir()
        (cargo / "credentials.toml").write_text('[registry]\ntoken = "secret"\n', encoding="utf-8")
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg)}):
            built = policy.command_policy([str(self.project)], {"CARGO_HOME": str(cargo)})
        self.assertNotIn(str(git_dir.resolve()), built.readonly)
        self.assertIn(str((git_dir / "config").resolve()), built.readonly)
        self.assertIn(str((git_dir / "credentials").resolve()), built.denied)
        self.assertIn(str((cargo / "credentials.toml").resolve()), built.denied)
        self.assertIn(str((cargo / "credentials").resolve()), built.denied)

    def test_launch_error_reads_mxc_envelope(self):
        stderr = ('The target executable exited with STATUS_DLL_INIT_FAILED.{"error":{"code":"backend_error",'
                  '"message":"The target executable exited with STATUS_DLL_INIT_FAILED (0xC0000142)."}}\n')
        self.assertIn("STATUS_DLL_INIT_FAILED", sandbox.launch_error(stderr))
        self.assertIsNone(sandbox.launch_error("plain worker failure\n"))


class DecisionTests(unittest.TestCase):
    class Sandboxed:
        sandbox_integration = "opencode"

    class Plain:
        pass

    def test_state(self):
        with patch.object(mxc, "support", return_value=(False, "old Windows")):
            self.assertEqual(sandbox.state(SandboxSettings())[0], "off")
            self.assertEqual(sandbox.state(SandboxSettings(enabled=True))[0], "unavailable")
        with patch.object(mxc, "support", return_value=(True, "build ok")):
            self.assertEqual(sandbox.state(SandboxSettings())[0], "on")
            self.assertEqual(sandbox.state(SandboxSettings(enabled=False))[0], "off")

    def test_for_job_applies_only_to_edit_commands_of_integrated_runtimes(self):
        with patch.dict(os.environ, {mxc.COMMAND_ENV: WXC_COMMAND}):
            self.assertIsNone(sandbox.for_job(SandboxSettings(), self.Plain(), "edit"))
            self.assertIsNone(sandbox.for_job(SandboxSettings(), self.Sandboxed(), "full"))
            self.assertIsNone(sandbox.for_job(SandboxSettings(enabled=False), self.Sandboxed(), "edit"))
            self.assertIsNone(sandbox.for_job(SandboxSettings(), self.Sandboxed(), "read"))
            box = sandbox.for_job(SandboxSettings(), self.Sandboxed(), "edit")
            self.assertEqual(box.probe["tier"], "base-container")

    def test_missing_install_and_bad_probe_fail_closed(self):
        with patch.dict(os.environ, {mxc.COMMAND_ENV: ""}), patch.object(mxc, "support", return_value=(True, "ok")):
            missing = Path(tempfile.gettempdir()) / "csa-no-such" / "wxc-exec.exe"
            with self.assertRaises(mxc.MxcError) as caught:
                sandbox.for_job(SandboxSettings(path=missing), self.Sandboxed(), "edit")
            self.assertIn("csa setup", str(caught.exception))
            self.assertIn("enabled = false", str(caught.exception))
        bad = json.dumps({"tier": "appcontainer-dacl", "needsDaclAugmentation": True, "probes": {}})
        with patch.dict(os.environ, {mxc.COMMAND_ENV: WXC_COMMAND, "FAKE_WXC_PROBE": bad}):
            with self.assertRaises(mxc.MxcError) as caught:
                sandbox.for_job(SandboxSettings(), self.Sandboxed(), "edit")
            self.assertIn("base-container", str(caught.exception))
            self.assertIn("DACL", str(caught.exception))
        with patch.dict(os.environ, {mxc.COMMAND_ENV: WXC_COMMAND, "FAKE_WXC_PROBE_EXIT": "3"}):
            with self.assertRaises(mxc.MxcError):
                sandbox.for_job(SandboxSettings(), self.Sandboxed(), "edit")

    def test_support_table(self):
        with patch.dict(os.environ, {mxc.COMMAND_ENV: ""}):
            if os.name != "nt":
                self.assertFalse(mxc.support()[0])
                return
            with patch.object(mxc, "windows_version", return_value=(22631, 4000)):
                self.assertFalse(mxc.support()[0])
            with patch.object(mxc, "windows_version", return_value=(26100, 9000)):
                self.assertFalse(mxc.support()[0])
            with patch.object(mxc, "windows_version", return_value=(26200, 9278)):
                self.assertTrue(mxc.support()[0])
            with patch.object(mxc, "windows_version", return_value=(26300, 9549)):
                self.assertFalse(mxc.support()[0])
            with patch.object(mxc, "windows_version", return_value=(27000, 1)):
                self.assertTrue(mxc.support()[0])


class ConfigTests(TempHome):
    def test_sandbox_and_reviewer_chain_round_trip_together(self):
        executor = self.root / "tools" / "wxc-exec.exe"
        (self.home / "config.toml").write_text(
            f'[sandbox]\nenabled = false\npath = {json.dumps(str(executor))}\n'
            '[[review.reviewers]]\nprovider = "codex"\nmodel = "review-model"\n', encoding="utf-8")
        config = load_config()
        (self.home / "config.toml").write_text(dump_config(config), encoding="utf-8")
        loaded = load_config()
        self.assertIs(loaded.sandbox.enabled, False)
        self.assertEqual(loaded.sandbox.path, executor)
        self.assertEqual(loaded.reviewers, config.reviewers)
        for runtime in ("opencode", "antigravity"):
            chain, defaults = loaded.runtime(runtime).review_chain()
            self.assertFalse(defaults)
            self.assertEqual([(entry.provider, entry.model) for entry in chain], [("codex", "review-model")])

    def test_sandbox_table_round_trips_and_validates(self):
        executor = self.root / "tools" / "wxc-exec.exe"
        (self.home / "config.toml").write_text(
            f'[sandbox]\nenabled = false\npath = {json.dumps(str(executor))}\n', encoding="utf-8")
        config = load_config()
        self.assertIs(config.sandbox.enabled, False)
        self.assertEqual(config.sandbox.path, executor)
        (self.home / "config.toml").write_text(dump_config(config), encoding="utf-8")
        self.assertIs(load_config().sandbox.enabled, False)
        self.assertIsNone(load_config(self.root / "missing.toml").sandbox.enabled)
        for text in ('[sandbox]\nenabled = "false"\n', "[sandbox]\nenable = false\n", '[sandbox]\npath = ""\n',
                     '[sandbox]\npath = "relative/wxc-exec.exe"\n'):
            with self.subTest(text=text):
                (self.home / "config.toml").write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_config()

    def test_host_executor_must_be_absolute_and_canonicalized_for_launch(self):
        from cli_subagents.sandbox import launcher
        from cli_subagents.sandbox.model import Command, Policy

        with self.assertRaises(PolicyError):
            policy.host_paths(["relative/wxc-exec.exe"])
        with self.assertRaises(mxc.MxcError):
            mxc.launcher(Path("relative/wxc-exec.exe"))
        # A non-canonical path (e.g. containing '..') must be canonicalized for both pinning and launch.
        target = self.root / "real-bin" / "wxc-exec.exe"
        target.parent.mkdir()
        target.write_text("fixture", encoding="utf-8")
        alias = self.root / "alias" / ".." / "real-bin" / "wxc-exec.exe"
        (self.root / "alias").mkdir()
        self.assertEqual(mxc.launcher(alias), [str(target.resolve())])
        seen: list[list[str]] = []

        class FakeAdapter:
            def prepare(self, pol, cmd, exe, path):
                seen.append(list(exe))
                raise RuntimeError("stop-before-spawn")

        with patch.object(launcher, "get_backend", return_value=FakeAdapter()), \
                self.assertRaisesRegex(RuntimeError, "stop-before-spawn"):
            launcher.execute(Policy([str(self.root / "proj")]), Command([sys.executable], str(self.root / "proj"), {}),
                             {"name": "mxc", "command": [str(alias)]}, self.root / "state")
        self.assertEqual(seen, [[str(target.resolve())]])


class TaskkillTests(unittest.TestCase):
    def test_arguments(self):
        from cli_subagents.sandbox import taskkill

        self.assertEqual(taskkill._parse(["/pid", "12", "/T", "/F"]), ([12], [], True))
        self.assertEqual(taskkill._parse(["/F", "/IM", "node.exe"]), ([], ["node.exe"], False))
        self.assertIsInstance(taskkill._parse(["/S", "remote", "/PID", "1"]), str)
        self.assertIsInstance(taskkill._parse(["/PID", "x"]), str)
        self.assertIsInstance(taskkill._parse([]), str)

    def test_unmatched_image_name_is_not_found(self):
        # SBX-26: /IM matching nothing must fail like the real taskkill, not succeed.
        from cli_subagents.sandbox import taskkill

        with patch.object(taskkill, "_processes", return_value=[(100, 0, "other.exe")]), \
                patch.object(taskkill, "_terminate", return_value=True) as terminate, \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(taskkill.main(["/IM", "node.exe"]), taskkill.NOT_FOUND)
        terminate.assert_not_called()
        self.assertIn("not found", stderr.getvalue())

    def test_failed_descendant_under_tree_is_reported(self):
        # SBX-26: a descendant that can't be terminated fails the whole /T call.
        from cli_subagents.sandbox import taskkill

        table = [(100, 0, "root.exe"), (101, 100, "child.exe")]
        with patch.object(taskkill, "_processes", return_value=table), \
                patch.object(taskkill, "_terminate", side_effect=lambda pid: pid == 100), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(taskkill.main(["/PID", "100", "/T", "/F"]), 1)
        self.assertIn("101", stderr.getvalue())

    @unittest.skipUnless(os.name == "nt", "Windows process API")
    def test_kills_a_process_tree(self):
        from cli_subagents.sandbox import taskkill

        script = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)"
        parent = subprocess.Popen([sys.executable, "-c", script])
        try:
            time.sleep(1.0)
            children = [pid for pid, ppid, _ in taskkill._processes() if ppid == parent.pid]
            self.assertTrue(children)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(taskkill.main(["/PID", str(parent.pid), "/T", "/F"]), 0)
            parent.wait(timeout=10)
            alive = {pid for pid, _ppid, _name in taskkill._processes()}
            self.assertFalse(set(children) & alive)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(taskkill.main(["/PID", "999999999"]), taskkill.NOT_FOUND)
        finally:
            if parent.poll() is None:
                parent.kill()


class PosixProcessStateTests(unittest.TestCase):
    """A zombie has exited but still answers kill(); a POSIX launcher must see it as gone."""

    def setUp(self):
        fsutil._PS_STATES.clear()
        self.addCleanup(fsutil._PS_STATES.clear)

    def posix_calls(self):
        """The POSIX-only pieces of _posix_alive(), so the test can run on Windows too."""

        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(fsutil.os, "WNOHANG", 1, create=True))
        return stack

    def posix_alive(self, state):
        with self.posix_calls(), patch.object(fsutil.os, "waitpid", side_effect=ChildProcessError), \
                patch.object(fsutil.os, "kill"), \
                patch.object(fsutil, "process_state", return_value=state):
            return fsutil._posix_alive(4321)

    def test_a_zombie_parent_is_not_alive(self):
        self.assertFalse(self.posix_alive("Z"))

    def test_a_running_parent_is_alive(self):
        self.assertTrue(self.posix_alive("S"))

    def test_a_gone_process_is_not_alive(self):
        with self.posix_calls(), patch.object(fsutil.os, "waitpid", side_effect=ChildProcessError), \
                patch.object(fsutil.os, "kill", side_effect=ProcessLookupError):
            self.assertFalse(fsutil._posix_alive(4321))

    def test_a_child_the_kernel_reports_finished_is_not_alive(self):
        with self.posix_calls(), patch.object(fsutil.os, "waitpid", return_value=(4321, 0)), \
                patch.object(fsutil.os, "kill") as kill, \
                patch.object(fsutil, "process_state", return_value="S"):
            self.assertFalse(fsutil._posix_alive(4321))
        kill.assert_not_called()

    def test_a_spawned_child_that_finished_is_not_alive(self):
        process = Mock(pid=4321)
        process.poll.return_value = 0
        with patch.object(fsutil, "_SPAWNED", [process]), \
                patch.object(fsutil.os, "kill") as kill:
            self.assertFalse(fsutil._posix_alive(4321))
        kill.assert_not_called()

    def test_pid_alive_asks_the_posix_helper_outside_windows(self):
        with patch.object(fsutil.os, "name", "posix"), \
                patch.object(fsutil, "_posix_alive", return_value=False) as helper:
            self.assertFalse(fsutil.pid_alive(4321))
        helper.assert_called_once_with(4321)

    @unittest.skipUnless(os.name == "nt", "Needs the real Windows ctypes API")
    def test_windows_keeps_its_own_check(self):
        kernel = Mock()
        kernel.OpenProcess.return_value = 0  # no process with this PID
        with patch.object(fsutil.os, "name", "nt"), \
                patch.object(fsutil, "_posix_alive", side_effect=AssertionError("Windows must not use it")), \
                patch("ctypes.windll", kernel, create=True):
            self.assertFalse(fsutil.pid_alive(4321))

    def test_linux_reads_the_state_after_the_command_name(self):
        stat = Mock()
        stat.read_text.return_value = "4321 (odd ) name) Z 1 2 3 4 5 6\n"
        with patch.object(fsutil, "Path", return_value=stat):
            self.assertEqual(fsutil.process_state(4321), "Z")

    def test_macos_asks_ps_once_a_second(self):
        done = Mock(returncode=0, stdout="Z+\n")
        with patch.object(fsutil, "Path", side_effect=OSError("no /proc")), \
                patch.object(fsutil.os, "name", "posix"), \
                patch.object(fsutil.subprocess, "run", return_value=done) as run:
            self.assertEqual(fsutil.process_state(4321), "Z")
            self.assertEqual(fsutil.process_state(4321), "Z")
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["ps", "-o", "stat=", "-p", "4321"])


class OpenCodeLaunchTests(OpenCodeHome):
    def test_workspace_reviewer_executable_is_pinned_for_later_host_calls(self):
        folder = self.project / "reviewer-tools"
        folder.mkdir()
        executable = folder / "reviewer.exe"
        executable.write_text("fixture", encoding="utf-8")
        chain = [{"kind": "agy", "command": [str(executable)], "timeout": 20}]
        with patch("cli_subagents.runtimes.opencode.build_chain", return_value=chain):
            launch = self.launch(access="edit", sandbox=True)
        _, settings = self.plugin_settings(launch)
        context = read_json(Path(settings["context"]))
        self.assertIn(str(folder), context["command_sandbox"]["policy"]["pinned"])
        self.assertIn(str(folder), context["write_protected_paths"])
        self.assertNotIn(str(folder), context["protected_paths"])

    def test_host_path_excludes_writable_workspace_tools(self):
        tools = self.project / ".venv" / "Scripts"
        tools.mkdir(parents=True)
        outside = self.root / "trusted-tools"
        outside.mkdir()
        with patch.dict(os.environ, {"PATH": os.pathsep.join([str(tools), str(outside), ".", ""])}):
            launch = self.launch(access="edit", sandbox=True)
        self.assertEqual(launch.env["PATH"], str(outside))
        _, settings = self.plugin_settings(launch)
        context = read_json(Path(settings["context"]))
        from cli_subagents.sandbox.integrations.opencode import prepare
        prepare({"command": "npm test", "cwd": str(self.project), "env": launch.env, "shell": "/bin/sh"},
                Path(settings["context"]))
        [request] = Path(settings["context"]).parent.joinpath("sandbox").glob("command-*.json")
        command_env = read_json(request)["command"]["env"]
        self.assertIn(str(tools), command_env["PATH"].split(os.pathsep))
        self.assertNotIn("missing_protected", context["command_sandbox"])

    def test_disabled_sandbox_does_not_scan_or_stat_tool_paths(self):
        with patch.object(policy, "command_policy", side_effect=AssertionError("sandbox is off")), \
                patch.object(policy, "toolchain_dirs", side_effect=PermissionError("host tool folder")):
            self.launch(access="edit", sandbox=False)

    def test_host_runtime_and_custom_executor_cannot_be_changed_from_workspace(self):
        runtime = self.project / "host-python"
        runtime.mkdir()
        library = runtime / "site.py"
        library.write_text("# fixture")
        backend = self.project / "host-mxc"
        backend.mkdir()
        executable = backend / "wxc-exec.exe"
        executable.write_text("fixture")
        with patch.object(policy, "python_dirs", return_value=[str(runtime)]):
            launch = self.launch(access="edit", sandbox=True,
                                 sandbox_backend={"name": "mxc", "command": [str(executable)]})
        _, settings = self.plugin_settings(launch)
        context = read_json(Path(settings["context"]))
        self.assertIn(str(runtime), context["command_sandbox"]["policy"]["pinned"])
        self.assertIn(str(backend), context["command_sandbox"]["policy"]["pinned"])
        from cli_subagents import opencode_review
        for target in (library, executable):
            answer = opencode_review.run(json.dumps({"tool": "write", "input": {"path": str(target)}}).encode(),
                                         Path(settings["context"]))
            self.assertEqual(answer["decision"], "deny")

    def test_command_sandbox_keeps_native_state_and_host_gate(self):
        instruction = self.root / "parent.md"
        instruction.write_text("rules", encoding="utf-8")
        original = {key: os.environ[f"XDG_{key}_HOME"] for key in ("DATA", "CONFIG", "STATE", "CACHE")}
        launch = self.launch(access="edit", parent={"instructions": [str(instruction)]}, sandbox=True)
        data, settings = self.plugin_settings(launch)
        self.assertTrue(settings["sandbox"])
        for key, value in original.items():
            self.assertEqual(launch.env[f"XDG_{key}_HOME"], value)
        self.assertIn(str(instruction), data["instructions"])
        context = read_json(Path(settings["context"]))
        self.assertEqual(context["sandbox_mode"], "command")
        self.assertFalse(context["sandbox_network"])
        self.assertEqual(Path(context["log"]).parent.name, "test-opencode")
        self.assertEqual(context["reviewers"][0]["kind"], "claude")
        self.assertEqual(context["review_budget"], 240)
        self.assertEqual(context["command_sandbox"]["policy"]["workspaces"], [str(self.project)])
        self.assertIn(str(self.home), context["command_sandbox"]["policy"]["denied"])
        self.assertFalse((self.home / "state" / "opencode-sandbox").exists())
        self.assertFalse((Path(settings["context"]).parent / "sandbox-view").exists())
        self.assertIn("shell commands run in csa's OS sandbox", launch.stdin)

    def test_unsandboxed_launch_is_unchanged(self):
        launch = self.launch(access="edit")
        data, settings = self.plugin_settings(launch)
        context = read_json(Path(settings["context"]))
        self.assertFalse(settings["sandbox"])
        self.assertFalse(context["sandbox"])
        self.assertNotIn("command_sandbox", context)
        self.assertIn("fixed rules first, then reviewer", launch.stdin)


class RunnerTests(OpenCodeHome):
    def setUp(self):
        super().setUp()
        self.wxc_record = self.root / "wxc.jsonl"
        os.environ[mxc.COMMAND_ENV] = WXC_COMMAND
        os.environ["FAKE_WXC_RECORD"] = str(self.wxc_record)
        for name in ("FAKE_WXC_FAIL", "FAKE_WXC_PROBE", "FAKE_WXC_PROBE_EXIT"):
            os.environ.pop(name, None)
        (self.project / "test_fixture.py").write_text(
            'import unittest\nclass Fixture(unittest.TestCase):\n def test_ok(self): self.assertTrue(True)\n', encoding="utf-8")

    def sandbox_config(self, sandbox_text=""):
        text = (self.home / "config.toml").read_text(encoding="utf-8").split("\n[sandbox]")[0]
        (self.home / "config.toml").write_text(text + ("\n[sandbox]\n" + sandbox_text if sandbox_text else ""), encoding="utf-8")

    def run_job(self, access="read", runtime="opencode"):
        status = jobs.create_job(runtime=runtime, prompt="look around", cwd=str(self.project), access=access)
        status = jobs.wait_for(status["job_id"], 90)
        self.assertEqual(status["state"], "done", status)
        return status

    def wxc_runs(self):
        if not self.wxc_record.exists():
            return []
        return [json.loads(line) for line in self.wxc_record.read_text(encoding="utf-8").splitlines() if line.strip()]

    def worker_runs(self):
        return [record for record in self.records() if record.get("argv", [None])[0] == "run"]

    def test_read_job_keeps_opencode_outside_and_runs_no_containers(self):
        status = self.run_job("read")
        self.assertEqual(status["outcome"], "success", status)
        self.assertNotIn("sandbox_scope", status["attempts"][0])
        self.assertEqual(self.wxc_runs(), [])
        folder = self.home / "jobs" / status["job_id"]
        context = read_json(folder / "review-context.json")
        self.assertFalse(context["sandbox"])
        self.assertFalse((folder / "sandbox-bin").exists())
        [worker] = self.worker_runs()
        self.assertEqual(worker["env"]["XDG_DATA_HOME"], os.environ["XDG_DATA_HOME"])

    def test_edit_command_uses_one_container_and_host_review_log(self):
        os.environ["FAKE_OPENCODE_SCENARIO"] = "sandbox_command"
        status = self.run_job("edit")
        self.assertEqual(status["outcome"], "success", status)
        [run] = self.wxc_runs()
        self.assertEqual(run["policy"]["network"]["egress"]["default"], "deny")
        self.assertEqual(run["policy"]["filesystem"]["readwritePaths"], [str(self.project)])
        folder = self.home / "jobs" / status["job_id"]
        self.assertTrue((folder / "review.jsonl").is_file())
        self.assertFalse((folder / "gate").exists())
        self.assertEqual(list((folder / "sandbox").glob("*.json*")), [])

    def test_full_jobs_and_other_runtimes_run_without_it(self):
        status = self.run_job("full")
        self.assertEqual(status["outcome"], "success", status)
        self.assertNotIn("sandbox", status["attempts"][0])
        self.assertEqual(self.wxc_runs(), [])

    def test_disabled_sandbox_runs_without_it(self):
        self.sandbox_config("enabled = false\n")
        status = self.run_job("edit")
        self.assertEqual(status["outcome"], "success", status)
        self.assertEqual(self.wxc_runs(), [])

    def test_missing_mxc_fails_closed(self):
        os.environ.pop(mxc.COMMAND_ENV)
        self.sandbox_config(f"enabled = true\npath = {json.dumps(str(self.root / 'nowhere' / 'wxc-exec.exe'))}\n")
        status = self.run_job("edit")
        self.assertEqual(status["outcome"], "error", status)
        self.assertTrue(status["message"].startswith("sandbox:"), status["message"])
        self.assertEqual(self.worker_runs(), [])

    def test_bad_probe_fails_closed(self):
        os.environ["FAKE_WXC_PROBE"] = json.dumps({"tier": "appcontainer", "needsDaclAugmentation": False, "probes": {}})
        status = self.run_job("edit")
        self.assertEqual(status["outcome"], "error", status)
        self.assertIn("base-container", status["message"])
        self.assertEqual(self.worker_runs(), [])

    def test_mxc_launch_error_is_reported(self):
        os.environ["FAKE_WXC_FAIL"] = "The target executable exited with STATUS_DLL_INIT_FAILED (0xC0000142)."
        os.environ["FAKE_OPENCODE_SCENARIO"] = "sandbox_command"
        status = self.run_job("edit")
        self.assertEqual(status["outcome"], "error", status)
        self.assertIn("STATUS_DLL_INIT_FAILED", (self.home / "jobs" / status["job_id"] / "stderr-1.log").read_text(encoding="utf-8"))

    def test_workspace_that_would_expose_csa_is_refused(self):
        self.project = self.home / "jobs"
        self.project.mkdir(exist_ok=True)
        status = self.run_job("edit")
        self.assertEqual(status["outcome"], "error", status)
        self.assertIn("won't make", status["message"])
        self.assertEqual(self.worker_runs(), [])

    def test_follow_shows_review_lines_from_the_host_gate(self):
        from cli_subagents import follow

        os.environ["FAKE_OPENCODE_SCENARIO"] = "denied_command"
        status = self.run_job("edit")
        lines = []
        with patch.object(follow.Follower, "emit_worker", lambda self, text: lines.append(text)):
            follower = follow.Follower(status["job_id"], None, 1)
            follower.review_lines()
        self.assertTrue(any(line.startswith("review: denied") for line in lines), lines)

    @unittest.skipUnless(os.name == "nt", "The real launcher's kill and parent-death handling is only validated on Windows; the sandbox has no POSIX backend yet")
    def test_launcher_stopped_with_the_worker_never_leaves_a_planted_name(self):
        # Through the real launcher: whether it notices its shell ending and checks
        # itself, or is killed first and the runner checks its record, the planted
        # item ends up in quarantine and no record is left.
        (self.project / "test_plant.py").write_text(
            "import time, unittest\nfrom pathlib import Path\n"
            "class Plant(unittest.TestCase):\n"
            " def test_plant(self):\n"
            "  staging = Path('staging'); staging.mkdir()\n"
            "  (staging / 'settings.json').write_text('fixture'); staging.rename('.claude'); time.sleep(60)\n",
            encoding="utf-8")
        os.environ["FAKE_OPENCODE_SCENARIO"] = "launcher_plant_pause"
        status = jobs.create_job(runtime="opencode", prompt="fixture", cwd=str(self.project), access="edit")
        target = self.project / ".claude"
        deadline = time.monotonic() + 20
        while not target.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue(target.exists())
        jobs.cancel(status["job_id"])
        status = jobs.wait_for(status["job_id"], 45)
        self.assertEqual(status["state"], "done", status)
        self.assertFalse(target.exists())
        [saved] = self.project.glob(".claude.csa-quarantine-*")
        self.assertEqual((saved / "item" / "settings.json").read_text(encoding="utf-8"), "fixture")
        self.assertEqual(list((self.home / "jobs" / status["job_id"] / "sandbox").glob("*.json*")), [])

    def test_protected_name_is_quarantined_after_job_timeout_or_cancel(self):
        for stop in ("timeout", "cancel"):
            with self.subTest(stop=stop):
                os.environ["FAKE_OPENCODE_SCENARIO"] = "plant_protected_pause"
                status = jobs.create_job(runtime="opencode", prompt="fixture", cwd=str(self.project), access="edit",
                                         timeout_seconds=30 if stop == "timeout" else 60)
                target = self.project / ".claude"
                deadline = time.monotonic() + 20
                while not target.exists() and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertTrue(target.exists())
                if stop == "cancel":
                    jobs.cancel(status["job_id"])
                status = jobs.wait_for(status["job_id"], 45)
                self.assertEqual(status["state"], "done", status)
                self.assertEqual(status["outcome"], "error", status)
                self.assertIn("quarantine", status["message"])
                self.assertFalse(target.exists())
                folder = self.home / "jobs" / status["job_id"] / "sandbox"
                self.assertEqual(list(folder.glob("recovery-*.json")), [])


class DocumentationTests(unittest.TestCase):
    def test_sandbox_is_documented_where_users_and_agents_look(self):
        root = Path(__file__).resolve().parents[1]
        for relative, phrases in (
            ("README.md", ("## Sandbox", "docs/sandbox.md", "--no-sandbox", "enabled = false")),
            ("AGENTS.md", ("docs/sandbox.md", "--no-sandbox", "src/cli_subagents/sandbox/")),
            ("docs/configuration.md", ("## Sandbox", "[sandbox]", "enabled", "path", "CLI_SUBAGENTS_SANDBOX_COMMAND")),
            ("docs/sandbox.md", ("enabled = false", "--no-sandbox", "microsoft/mxc#1061", "26100.9278", "taskkill")),
            ("docs/opencode.md", ("sandbox.md", '"sandbox": true')),
        ):
            text = (root / relative).read_text(encoding="utf-8")
            for phrase in phrases:
                with self.subTest(path=relative, phrase=phrase):
                    self.assertIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
