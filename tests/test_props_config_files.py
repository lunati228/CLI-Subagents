"""Properties of the files csa rewrites for the user: config.toml and the JSON settings of the host CLIs.

Rule: whatever a file holds, csa's rewrite keeps every setting that isn't its own, loads again, survives an
interruption at any step, and a second run changes nothing.
"""

import dataclasses
import json
import os
import unittest
from unittest.mock import patch

from helpers import TempHome
from prop import prop
from cli_subagents import codex_context, config as config_module, context, setup
from cli_subagents.config import (
    REVIEW_EFFORTS, Account, ClaudeSandboxSettings, Config, ModelRule, QuotaPool, ReviewerEntry, RuntimeConfig, SandboxSettings,
    SpendCap, load_config, save_config,
)

CONTROL = ("\x00", "\x1b", "\x7f")  # TOML and JSON escape these differently
# Characters no file name may hold. Everything else, "$", "%" and "~" included, is a legal folder name.
NOT_IN_NAMES = '<>:"/\\|?*\r\n\t' if os.name == "nt" else "/"


class Crash(BaseException):
    """The process died: no later file operation happens, cleanup handlers included."""


class CrashAt:
    """Let `after` file operations through, then fail every later one."""

    NAMES = ("open", "replace", "rename", "unlink", "fsync")

    def __init__(self, after: int):
        self.left = after
        self.crashed = False
        self._patches = [patch.object(os, name, self._wrap(getattr(os, name))) for name in self.NAMES]

    def _wrap(self, real):
        def run(*args, **kwargs):
            if self.left <= 0:
                self.crashed = True
                raise Crash
            self.left -= 1
            return real(*args, **kwargs)
        return run

    def __enter__(self):
        for item in self._patches:
            item.start()
        return self

    def __exit__(self, kind, value, trace):
        for item in self._patches:
            item.stop()
        return kind is Crash


def some_text(g):
    """Text that survives csa's trimming of surrounding white space."""

    text = g.text() + (g.choice(CONTROL) if g.boolean(0.2) else "") + g.word()
    return text.strip() or "x"


def folder(g, root):
    name = (g.choice(("", "$", "$$", "%", "%%", "$HOME", "%TEMP%", "~", "it's ")) + g.text(NOT_IN_NAMES)).strip(" .")
    return root / (name + g.word())


def maybe(g, draw, unset=None):
    return draw() if g.boolean(0.4) else unset


def reviewers(g):
    found = []
    for _ in range(g.integer(0, 3)):
        kind = g.choice(("claude", "agy", "codex"))
        found.append(ReviewerEntry(kind, maybe(g, lambda: some_text(g)), maybe(g, lambda: some_text(g)),
                                   maybe(g, lambda: g.integer(10, 900)),
                                   None if kind == "agy" else maybe(g, lambda: g.choice(REVIEW_EFFORTS))))
    return found


def account(g, runtime, name, root):
    money = lambda: round(g.number(0.01, 5000), g.integer(0, 9)) or 1.0  # noqa: E731
    values = {
        "name": name, "home": folder(g, root), "enabled": g.boolean(), "fallback": g.boolean(),
        "plan": maybe(g, g.word), "max_jobs": maybe(g, lambda: g.integer(1, 9)), "max_effort": maybe(g, g.word),
        "models": maybe(g, lambda: g.list(lambda: some_text(g), 1, 3)), "explicit_only": g.boolean(),
        "soft_model_limits": g.boolean(),
        "kind": maybe(g, lambda: g.choice(config_module.ACCOUNT_KINDS)), "label": maybe(g, lambda: some_text(g)),
        "section": maybe(g, lambda: some_text(g)), "proxy": maybe(g, lambda: some_text(g)),
        "on_limit": maybe(g, lambda: some_text(g)), "on_limit_timeout": maybe(g, lambda: g.integer(1, 900)),
        "on_limit_retries": maybe(g, lambda: g.integer(0, 9)),
        "aliases": [f"{name}-old{index}" for index in range(g.integer(0, 2))],
    }
    if runtime == "claude":
        several = g.boolean()
        values |= {
            "spend_cap_usd": None if several else maybe(g, money),
            "spend_caps": g.list(lambda: SpendCap(money(), f"{g.integer(1, 90)}{g.choice('hd')}"), 0, 3) if several else [],
            "spend_period": g.choice(config_module.SPEND_PERIODS),
            "spend_since": maybe(g, lambda: g.choice(("2031-02-03", "2031-02-03T04:05:06Z"))),
            "soft_spend_caps": g.choice((False, True)),
            "openrouter_weekly_cap_usd": maybe(g, money), "job_budget_usd": maybe(g, money),
        }
    return Account(**values)


def runtime_config(g, name, root):
    codex, gated, agy = name == "codex", name in config_module.GATED_RUNTIMES, name == "antigravity"
    chain = gated and g.boolean()
    values = {
        "runtime": name, "primary": folder(g, root), "binary": maybe(g, lambda: some_text(g)),
        "include_primary": g.boolean(), "failover": g.choice(config_module.FAILOVER_MODES),
        "account_order": g.choice(("usage", "first_reset")) if name == "claude" else "usage",
        "max_jobs_per_account": g.integer(1, 9), "connectors": g.choice(("account", "off")),
        "edit_permission_mode": some_text(g), "default_model": maybe(g, lambda: some_text(g)),
        "cooldown_minutes": g.integer(1, 900), "queue_minutes": g.integer(1, 90),
        "proxy": maybe(g, lambda: some_text(g)), "on_limit": maybe(g, lambda: some_text(g)),
        "on_limit_timeout": g.integer(1, 900), "on_limit_retries": g.integer(0, 9), "on_limit_for_errors": g.boolean(),
        "resume_cache_minutes": g.integer(0, 90) if agy else 60,
        "opus_resume_cache_minutes": g.integer(0, 90) if agy else 5,
        "capacity_retries": g.integer(0, 9), "capacity_retry_seconds": g.integer(1, 90),
        "auto_continue_with_helpers": g.boolean(), "auto_continue_max_turns": g.integer(0, 40),
        "windows_sandbox": g.choice(config_module.WINDOWS_SANDBOX_MODES) if codex else "unelevated",
        "reasoning_summary": g.choice(config_module.REASONING_SUMMARY_MODES) if codex else "detailed",
        "share_parent_mcp": name == "claude" or g.boolean(),
        "reviewers": reviewers(g) if chain else None,
        "reviewer": g.choice(("", *config_module.REVIEWERS)) if gated and not chain else "",
        "reviewer_model": maybe(g, lambda: some_text(g)) if gated and not chain else None,
        "reviewer_account": maybe(g, lambda: some_text(g)) if gated and not chain else None,
        "sandbox": not agy or g.boolean(), "plan": maybe(g, g.word),
        "primary_max_jobs": maybe(g, lambda: g.integer(1, 9)), "primary_max_effort": maybe(g, g.word),
        "primary_models": maybe(g, lambda: g.list(lambda: some_text(g), 1, 3)), "max_jobs": maybe(g, lambda: g.integer(1, 9)),
        "primary_soft_model_limits": g.boolean(),
        "primary_name": g.choice(("primary", f"main.{g.word()}")),
        "primary_aliases": [f"main-old{index}" for index in range(g.integer(0, 2))],
        "usage_ceiling": g.choice((0.95, 1.0, 1e-05, round(g.number(0.01, 1), 3))),
        "usage_ceiling_windows": maybe(g, lambda: tuple(g.list(lambda: some_text(g), 1, 3))),
        "when_full": g.choice(config_module.WHEN_FULL_MODES),
        "max_jobs_by_room": g.choice(([], [[0, 1]], [[50.5, 4], [1e-05, 2], [0, 0]])),
        "pools": [QuotaPool(f"pool{index}", g.list(lambda: some_text(g), 1, 3),
                            *(maybe(g, lambda: g.integer(1, 9)) for _ in range(4))) for index in range(g.integer(0, 2))],
        "web_search": maybe(g, lambda: g.choice(config_module.WEB_SEARCH_MODES)) if codex else None,
        "worker_context": (codex or agy) and g.boolean(),
        "network_access": not codex or g.boolean(), "enabled": g.boolean(),
        "accounts": [] if name == "opencode" else [account(g, name, f"a{index}.{g.word()}", root)
                                                    for index in range(g.integer(0, 3))],
    }
    return RuntimeConfig(**values)


def model_rule(g):
    efforts = maybe(g, lambda: sorted({g.choice(REVIEW_EFFORTS) for _ in range(g.integer(0, 3))}))
    default = maybe(g, lambda: g.choice(REVIEW_EFFORTS if efforts is None else efforts)) if efforts != [] else None
    line = lambda: ("".join(char for char in g.text() if ord(char) >= 32) + g.word()).strip()  # noqa: E731
    return ModelRule(models=g.list(lambda: some_text(g), 1, 3), efforts=efforts, default=default, instead=maybe(g, line),
                     helpers=g.boolean())


def any_config(g, root):
    shared = maybe(g, lambda: reviewers(g))
    runtimes = {name: runtime_config(g, name, root) for name in config_module.RUNTIMES}
    for name in config_module.GATED_RUNTIMES:
        runtimes[name].shared_reviewers = shared
    sandbox = SandboxSettings(maybe(g, g.boolean), maybe(g, lambda: folder(g, root)),
                              ClaudeSandboxSettings(g.choice(("off", "powershell", "block-bash")),
                                                    g.list(lambda: folder(g, root), 0, 2), g.integer(1, 86400)))
    return Config(runtimes, g.integer(1, 90), g.integer(0, 5), maybe(g, lambda: g.integer(1, 90)), sandbox, shared,
                  [model_rule(g) for _ in range(g.integer(0, 3))], maybe(g, lambda: folder(g, root)))


class ConfigTomlProperties(TempHome):
    """d03e00a (paths with emoji), 39c5275 (byte order mark), 33fc24c, 650acef CLI-23/24 (reviewer case and
    provider), 81e8474 (backup before a rewrite), and every setting a later release added to the loader."""

    @prop(cases=150)
    def test_every_setting_survives_a_save_and_a_load(self, g):
        wanted = any_config(g, self.root)
        path = self.home / "config.toml"
        path.unlink(missing_ok=True)
        with patch("sys.stderr"):  # two drawn folders may collide, which only warns
            save_config(wanted)
            if g.boolean(0.3):
                path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
            loaded = load_config()
            self.assertEqual(loaded, wanted)
            save_config(loaded)
            self.assertEqual(load_config(), wanted)

    def test_the_generator_sets_every_field(self):
        """A setting added later must join the property above, or a missing dump line would go unseen."""

        class Recorder:
            def __init__(self, kind):
                self.kind, self.seen = kind, set()

            def __call__(self, *args, **values):
                self.seen |= set(values)
                return self.kind(*args, **values)

        from prop import Gen

        for kind, derived in ((RuntimeConfig, {"shared_reviewers"}), (Account, {"is_primary"}), (ModelRule, set())):
            recorder = Recorder(kind)
            with patch(f"{__name__}.{kind.__name__}", recorder):
                for seed in range(20):
                    any_config(Gen(seed, 5), self.root)
            self.assertEqual({field.name for field in dataclasses.fields(kind)} - derived - recorder.seen, set())

    @prop(cases=40)
    def test_an_interrupted_save_leaves_the_old_or_the_new_config(self, g):
        old, new = any_config(g, self.root), any_config(g, self.root)
        path = self.home / "config.toml"
        path.unlink(missing_ok=True)
        with patch("sys.stderr"):
            save_config(old)
            before = path.read_bytes() + b"# a comment of the user's\n"
            path.write_bytes(before)
            with CrashAt(g.integer(0, 9)) as crash:
                save_config(new)
            if crash.crashed and path.read_bytes() == before:
                return
            self.assertEqual(load_config(), new)
            self.assertIn(before, [item.read_bytes() for item in self.home.glob("config.toml.*.bak")])


def any_json(g, depth=2):
    kind = g.integer(0, 6 if depth else 4)
    if kind < 2:
        return g.text() + (g.choice(CONTROL) if g.boolean(0.2) else "")
    if kind == 2:
        return g.integer(-9, 9**20)
    if kind == 3:
        return g.number(-1, 1)
    if kind == 4:
        return g.choice((True, False, None))
    if kind == 5:
        return g.list(lambda: any_json(g, depth - 1), 0, 3)
    return {g.text(): any_json(g, depth - 1) for _ in range(g.integer(0, 3))}


class HostSettingsProperties(TempHome):
    """0709ec0 CLI-10 (concurrent edits), 37c267d CLI-5, 39c5275 (byte order mark), fa4c9db, 8f077ee, d946ef1:
    csa adds its own entries to files that belong to the user."""

    def hook_groups(self, g):
        return [{"hooks": [{"type": "command", "command": some_text(g)} for _ in range(g.integer(1, 2))],
                 **({"matcher": g.text()} if g.boolean() else {})} for _ in range(g.integer(1, 3))]

    def user_data(self, g):
        data = {f"key{index}{g.text()}": any_json(g) for index in range(g.integer(0, 4))}
        if g.boolean():
            data["hooks"] = {event: self.hook_groups(g)
                             for event in g.sample(("PreToolUse", "SessionStart", "SessionEnd", "Stop"))}
        return data

    def store(self, g, path, data):
        """Write the file as an editor would, sometimes behind a symlink (a dotfiles folder)."""

        for item in (path, self.root / "dotfiles" / path.name):
            item.unlink(missing_ok=True)
            item.parent.mkdir(parents=True, exist_ok=True)
        real = path
        if g.boolean(0.3):
            real = self.root / "dotfiles" / path.name
            try:
                path.symlink_to(real)
            except OSError:
                real = path  # Windows without the right to create symlinks
        raw = json.dumps(data, indent=g.choice((None, 2, 4)), ensure_ascii=g.boolean()).encode("utf-8")
        real.write_bytes((b"\xef\xbb\xbf" if g.boolean(0.3) else b"") + raw)
        return real

    def writers(self, config, claude, codex):
        """(file, turn on, turn off) for each user file csa merges into."""

        def sandbox(mode):
            config.sandbox.claude.mode = mode
            report = setup.Report()
            setup.sync_claude_sandbox_hooks(config, report)
            self.assertEqual(report.failed, [])

        return (
            (claude / "settings.json", lambda: sandbox("powershell"), lambda: sandbox("off")),
            (codex / "hooks.json", lambda: codex_context.update(codex, claude, True, False),
             lambda: codex_context.update(codex, claude, False, False)),
            (context.manifest_file(config), lambda: context.update_manifest(config, True),
             lambda: context.update_manifest(config, False)),
        )

    @prop(cases=60)
    def test_turning_csa_on_and_off_gives_the_users_settings_back(self, g):
        self.write_config(accounts=())
        config = load_config()
        claude, codex = config.runtime("claude").primary, config.runtime("codex").primary
        (claude / "skills").mkdir(exist_ok=True)
        path, on, off = g.choice(self.writers(config, claude, codex))
        data = self.user_data(g)
        if path.name == "skills.json":
            data["entries"] = [{"path": some_text(g)} for _ in range(g.integer(1, 3))]
        real = self.store(g, path, data)

        def read():
            return json.loads(real.read_bytes().decode("utf-8-sig"))

        on()
        installed = real.read_bytes()
        self.assertNotEqual(read(), data)
        self.assertEqual({key: value for key, value in read().items() if key not in ("hooks", "entries")},
                         {key: value for key, value in data.items() if key not in ("hooks", "entries")})
        on()
        self.assertEqual(real.read_bytes(), installed, "a second run rewrote the file")
        off()
        after = read()
        for value in (after, data):  # an empty container is no setting
            value["hooks"] = {event: groups for event, groups in value.get("hooks", {}).items() if groups}
        self.assertEqual(after, data)
        self.assertEqual(path.is_symlink(), real != path)

    @prop(cases=40)
    def test_an_edit_made_while_csa_merges_is_kept(self, g):
        self.write_config(accounts=())
        primary = load_config().runtime("claude").primary
        real = self.store(g, primary / "settings.json", self.user_data(g))
        edits, made = g.integer(1, 3), []

        def then_edit(step):
            """The user's editor saves the file right after csa did `step`."""

            def run(target):
                found = step(target)
                if len(made) < edits:
                    made.append(target)
                    data = json.loads(target.read_bytes().decode("utf-8-sig"))
                    target.write_text(json.dumps({**data, f"edit{len(made)}": True}), encoding="utf-8")
                return found
            return run

        step = g.choice(("_read_json_object", "_reserve_backup"))
        report = setup.Report()
        with patch.object(setup, step, then_edit(getattr(setup, step))):
            setup._declare_in_settings(primary, report, None)
        self.assertEqual(report.failed, [])
        final = json.loads(real.read_bytes())
        self.assertTrue(all(final.get(f"edit{index + 1}") for index in range(edits)), final)
        self.assertTrue(final["enabledPlugins"][setup.PLUGIN_ID])

    @prop(cases=40)
    def test_an_interrupted_merge_leaves_the_old_or_the_new_settings(self, g):
        self.write_config(accounts=())
        primary = load_config().runtime("claude").primary
        data = self.user_data(g)
        real = self.store(g, primary / "settings.json", data)
        with CrashAt(g.integer(0, 9)):
            setup._declare_in_settings(primary, setup.Report(), None)
        found = json.loads(real.read_bytes().decode("utf-8-sig"))
        for key in ("enabledPlugins", "extraKnownMarketplaces"):
            found.pop(key, None)
        self.assertEqual(found, data)


if __name__ == "__main__":
    unittest.main()
