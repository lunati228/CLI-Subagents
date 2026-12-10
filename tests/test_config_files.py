"""Reading files users edit by hand (config.toml, settings.json)."""

import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from cli_subagents import config as cfg
from cli_subagents import setup
from cli_subagents.config import load_config, save_config
from cli_subagents.fsutil import read_json

BOM = b"\xef\xbb\xbf"


class TempFolder(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()


class ByteOrderMarkTests(TempFolder):
    """PowerShell 5.1 (`Set-Content -Encoding utf8`, `Out-File`) saves UTF-8 with a byte order mark."""

    def test_config_toml_with_a_byte_order_mark_loads(self):
        path = self.root / "config.toml"
        path.write_bytes(BOM + b'job_retention_days = 3\n\n[claude]\nmax_jobs_per_account = 2\n')
        config = load_config(path)
        self.assertEqual(config.job_retention_days, 3)
        self.assertEqual(config.runtime("claude").max_jobs_per_account, 2)

    def test_read_json_accepts_a_byte_order_mark(self):
        path = self.root / "settings.json"
        path.write_bytes(BOM + json.dumps({"env": {"A": "1"}}).encode("utf-8"))
        self.assertEqual(read_json(path, {}), {"env": {"A": "1"}})

    def test_settings_route_keeps_a_settings_file_with_a_byte_order_mark(self):
        primary = self.root / "claude"
        primary.mkdir()
        (primary / "settings.json").write_bytes(BOM + json.dumps({"model": "opus"}).encode("utf-8"))
        report = setup.Report()
        setup._declare_in_settings(primary, report, why=None)
        self.assertEqual(report.failed, [])
        data = json.loads((primary / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(data["model"], "opus")
        self.assertIs(data["enabledPlugins"][setup.PLUGIN_ID], True)
        self.assertTrue(setup._settings_declare_plugin(primary))


class SaveConfigTests(TempFolder):
    def test_paths_and_names_outside_the_basic_plane_survive_a_save(self):
        # json.dumps escapes U+1F600 as a pair of surrogate escapes and leaves U+007F raw; TOML rejects both.
        path = self.root / "config.toml"
        home = str(self.root / "Jörg 😀" / "max-2")
        quote = lambda text: json.dumps(text, ensure_ascii=False)
        path.write_text(
            "[sandbox.claude]\nmode = \"powershell\"\n"
            f"additional_dirs = [{quote(str(self.root / 'проект 😀'))}]\n\n"
            "[claude]\n"
            f"primary = {quote(str(self.root / 'claude 😀'))}\n"
            'primary_models = ["model\\u007F\\U00020000"]\n\n'
            "[[claude.accounts]]\nname = \"max-2\"\n"
            f"home = {quote(home)}\n",
            encoding="utf-8",
        )
        model = "model\x7f\U00020000"
        config = load_config(path)
        save_config(config, path)
        again = load_config(path)
        self.assertEqual(again, config)
        self.assertEqual(str(again.runtime("claude").accounts[0].home), home)
        self.assertEqual(again.runtime("claude").primary_models, [model])

    def backups(self, path):
        return sorted(item.name for item in path.parent.iterdir() if item.name.startswith("config.toml.") and item.name.endswith(".bak"))

    def test_a_save_keeps_the_replaced_file_with_its_comments_as_a_timestamped_backup(self):
        path = self.root / "config.toml"
        original = b"# my notes\njob_retention_days = 3\nmy_own_key = 1\n\n[claude]\nmax_jobs_per_account = 2\n"
        path.write_bytes(original)
        config = load_config(path)
        config.job_retention_days = 4
        save_config(config, path)
        names = self.backups(path)
        self.assertEqual(len(names), 1, names)
        self.assertRegex(names[0], r"^config\.toml\.\d{8}-\d{6}-\d{6}\.bak$")
        self.assertEqual((self.root / names[0]).read_bytes(), original)
        self.assertNotIn(b"# my notes", path.read_bytes())
        self.assertEqual(load_config(path).job_retention_days, 4)

    def test_only_the_newest_backups_are_kept_and_unchanged_saves_add_none(self):
        from cli_subagents import config as config_module

        path = self.root / "config.toml"
        save_config(load_config(path), path)  # no file yet: nothing to back up
        self.assertEqual(self.backups(path), [])
        unrelated = self.root / "config.toml.mine.bak"
        unrelated.write_text("keep me", encoding="utf-8")
        written = []
        for days in range(1, config_module.CONFIG_BACKUPS + 4):
            config = load_config(path)
            config.job_retention_days = days
            save_config(config, path)
            written.append(path.read_bytes())
            save_config(load_config(path), path)  # the same text again
        names = [name for name in self.backups(path) if name != unrelated.name]
        self.assertEqual(len(names), config_module.CONFIG_BACKUPS, names)
        # The newest backup holds the file before the last change.
        self.assertEqual((self.root / names[-1]).read_bytes(), written[-2])
        self.assertTrue(unrelated.exists())


if __name__ == "__main__":
    unittest.main()


class FlagTests(TempFolder):
    def test_quoted_booleans_are_refused_instead_of_meaning_true(self):
        # bool("false") is True: a quoted value used to keep a disabled account in use.
        for section, line in (("[[claude.accounts]]\nname = \"a1\"\n", 'enabled = "false"'),
                              ("[[claude.accounts]]\nname = \"a1\"\n", 'fallback = "false"'),
                              ("[claude]\n", 'share_parent_mcp = "false"'),
                              ("[codex]\n", 'include_primary = "false"'),
                              ("[antigravity]\n", 'sandbox = "false"')):
            with self.subTest(line=line):
                path = self.root / "config.toml"
                path.write_text(section + line + "\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "true or false"):
                    load_config(path)

    def test_real_booleans_still_load(self):
        path = self.root / "config.toml"
        path.write_text('[claude]\nshare_parent_mcp = false\n\n[[claude.accounts]]\nname = "a1"\nenabled = false\n'
                        'fallback = true\n', encoding="utf-8")
        config = load_config(path)
        [account] = config.runtime("claude").accounts
        self.assertEqual((account.enabled, account.fallback), (False, True))
        self.assertFalse(config.runtime("claude").share_parent_mcp)


class Issue2ConfigTests(TempFolder):
    """CLI-17/22/23/24 regressions (docs/research/2026-12-09-issue2-core-cli)."""

    def write_config(self, text):
        path = self.root / "config.toml"
        path.write_text(text, encoding="utf-8")
        return path

    def test_reviewer_model_and_account_keep_their_case(self):
        # CLI-23: "Work"/"MyModel" survived _opt_text's lowercasing before, breaking the account lookup.
        account_home = str(self.root / "work-home")
        path = self.write_config(
            '[[review.reviewers]]\nprovider = "claude"\nmodel = "MyModel"\naccount = "Work"\neffort = "HIGH"\n\n'
            f'[[claude.accounts]]\nname = "Work"\nhome = {json.dumps(account_home)}\n')
        config = load_config(path)
        [entry] = config.reviewers
        self.assertEqual((entry.model, entry.account, entry.effort), ("MyModel", "Work", "high"))
        self.assertEqual(config.runtime("claude").find(entry.account).name, "Work")

    def test_agy_alias_with_effort_is_refused_at_load(self):
        # CLI-24: the serializer writes provider "antigravity", so an "agy" entry with effort must
        # be refused at load with the same error, not accepted and then unreloadable.
        for provider in ("agy", "antigravity"):
            with self.subTest(provider=provider):
                path = self.write_config(
                    f'[[review.reviewers]]\nprovider = "{provider}"\nmodel = "gemini-4-hydrogen-low"\neffort = "medium"\n')
                with self.assertRaisesRegex(ValueError, "model ID"):
                    load_config(path)

    def test_an_agy_reviewer_without_effort_round_trips_through_save(self):
        path = self.write_config(
            '[[review.reviewers]]\nprovider = "agy"\nmodel = "gemini-4-hydrogen-medium"\n')
        config = load_config(path)
        save_config(config, path)
        again = load_config(path)
        self.assertEqual(again, config)
        [entry] = again.reviewers
        self.assertEqual((entry.kind, entry.model, entry.effort), ("agy", "gemini-4-hydrogen-medium", None))
        self.assertIn('provider = "antigravity"', path.read_text(encoding="utf-8"))

    def test_a_relative_home_is_resolved_once_against_the_invoking_folder(self):
        # CLI-22: a relative CLI_SUBAGENTS_HOME binds to the folder the command started in,
        # not to whatever folder a later call happens to run in.
        folder_a, folder_b = self.root / "a", self.root / "b"
        folder_a.mkdir()
        folder_b.mkdir()
        self.addCleanup(os.chdir, os.getcwd())
        with patch.dict(os.environ, {"CLI_SUBAGENTS_HOME": "state-cli22-rel"}):
            os.chdir(folder_a)
            first = cfg.home()
            self.assertTrue(first.is_absolute())
            self.assertEqual(first, (folder_a / "state-cli22-rel").resolve())
            os.chdir(folder_b)
            self.assertEqual(cfg.home(), first)
            self.assertEqual(cfg.jobs_dir(), first / "jobs")
            self.assertTrue(cfg.jobs_dir().is_absolute())
            # Different spellings of the same relative folder share the one pin.
            os.environ["CLI_SUBAGENTS_HOME"] = "./state-cli22-rel"
            self.assertEqual(cfg.home(), first)

    def test_the_same_account_folder_under_two_runtimes_warns_at_load(self):
        # M1: a colliding hand-edited config must load (with a loud warning) so the repair
        # commands (`csa accounts list/remove`) stay usable; registration still refuses (test_setup).
        folder = self.root / "shared17"
        folder.mkdir()
        quoted = json.dumps(str(folder))
        path = self.write_config(
            f'[[claude.accounts]]\nname = "a"\nhome = {quoted}\n\n'
            f'[[codex.accounts]]\nname = "b"\nhome = {quoted}\n')
        err = io.StringIO()
        with redirect_stderr(err):
            config = load_config(path)
        self.assertTrue(any("also used by [claude] account 'a'" in w and "one folder can't be registered under two runtimes" in w
                            for w in config.warnings), config.warnings)
        self.assertIn("warning", err.getvalue().lower())
        self.assertEqual(config.runtime("claude").find("a").name, "a")
        self.assertEqual(config.runtime("codex").find("b").name, "b")

    def test_two_primaries_with_the_same_folder_warn_at_load(self):
        # CLI-17/M1: primaries are folders too; warn at load instead of bricking every command.
        folder = json.dumps(str(self.root / "one-primary"))
        path = self.write_config(f"[claude]\nprimary = {folder}\n\n[codex]\nprimary = {folder}\n")
        err = io.StringIO()
        with redirect_stderr(err):
            config = load_config(path)
        self.assertTrue(any("[codex] primary" in w and "also used as the primary folder of [claude]" in w
                            for w in config.warnings), config.warnings)
        self.assertIn("warning", err.getvalue().lower())

    def test_an_extra_account_on_another_runtimes_primary_warns_at_load(self):
        folder = self.root / "codex-primary"
        quoted = json.dumps(str(folder))
        path = self.write_config(
            f"[codex]\nprimary = {quoted}\n\n[[claude.accounts]]\nname = \"a\"\nhome = {quoted}\n")
        err = io.StringIO()
        with redirect_stderr(err):
            config = load_config(path)
        self.assertTrue(any("also used by the [codex] primary folder" in w for w in config.warnings), config.warnings)
        self.assertEqual(config.runtime("claude").find("a").name, "a")

    def test_an_extra_account_on_its_own_primary_warns_at_load(self):
        folder = self.root / "own-primary"
        quoted = json.dumps(str(folder))
        path = self.write_config(
            f"[claude]\nprimary = {quoted}\n\n[[claude.accounts]]\nname = \"a\"\nhome = {quoted}\n")
        err = io.StringIO()
        with redirect_stderr(err):
            config = load_config(path)
        self.assertTrue(any("also used by the [claude] primary folder" in w for w in config.warnings), config.warnings)
        self.assertEqual(config.runtime("claude").find("a").name, "a")

    def test_save_then_load_with_colliding_env_primaries_does_not_brick(self):
        # M1: save_config writes primaries explicitly, so env-derived colliding primaries become
        # explicit after a save; the reload must warn, not raise.
        shared = str(self.root / "env-shared")
        path = self.root / "config.toml"
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": shared, "CODEX_HOME": shared}):
            config = load_config(path)
            save_config(config, path)
            err = io.StringIO()
            with redirect_stderr(err):
                again = load_config(path)
        self.assertTrue(again.warnings, err.getvalue())
        self.assertEqual(str(again.runtime("claude").primary), shared)
        # Warnings are derived (compare=False): warnings appearing after save don't break round-trip equality.
        self.assertEqual(config, again)

    def test_a_junction_alias_of_an_account_folder_warns_at_load(self):
        # CLI-17: hand-edited TOML can alias a folder through a junction; compare resolved paths.
        folder = self.root / "real17"
        folder.mkdir()
        link = self.root / "link17"
        made = False
        if os.name == "nt":
            try:
                import _winapi

                _winapi.CreateJunction(str(folder), str(link))
                made = True
            except OSError:
                made = False
        if not made:
            try:
                os.symlink(folder, link, target_is_directory=True)
            except OSError:
                self.skipTest("this system refuses folder links here")
        self.assertEqual(link.resolve(), folder.resolve())
        path = self.write_config(
            f'[[claude.accounts]]\nname = "a"\nhome = {json.dumps(str(folder))}\n\n'
            f'[[codex.accounts]]\nname = "b"\nhome = {json.dumps(str(link))}\n')
        # M1 (prescribed): load warns instead of raising; resolved-path comparison still applies.
        err = io.StringIO()
        with redirect_stderr(err):
            config = load_config(path)
        self.assertTrue(any("also used by [claude] account 'a'" in w for w in config.warnings), config.warnings)
        self.assertIn("also used by [claude] account 'a'", err.getvalue())

    def test_distinct_account_folders_under_two_runtimes_load(self):
        claude_home = self.root / "claude-acct"
        codex_home = self.root / "codex-acct"
        path = self.write_config(
            f'[[claude.accounts]]\nname = "a"\nhome = {json.dumps(str(claude_home))}\n\n'
            f'[[codex.accounts]]\nname = "b"\nhome = {json.dumps(str(codex_home))}\n')
        config = load_config(path)
        self.assertEqual(config.runtime("claude").accounts[0].name, "a")
        self.assertEqual(config.runtime("codex").accounts[0].name, "b")
