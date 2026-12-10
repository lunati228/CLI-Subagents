import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PluginHookTests(unittest.TestCase):
    def test_codex_resolves_an_empty_hooks_file_in_its_schema(self):
        manifest_path = ROOT / ".codex-plugin" / "plugin.json"
        if not manifest_path.exists():
            manifest_path = ROOT / ".claude-plugin" / "plugin.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        path = ROOT / manifest.get("hooks", "./hooks/hooks.json")
        # Codex's HooksFile denies unknown top-level fields. This plugin uses
        # the Claude-specific lifecycle handlers and has no Codex handlers.
        config = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(config, {"hooks": {}}, path)

    def test_claude_default_hooks_include_the_status_module_and_lifecycle_handlers(self):
        path = ROOT / "hooks" / "hooks.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(config["modules"], ["./csa-status/register.tsx"])
        self.assertTrue((path.parent / config["modules"][0]).is_file())
        self.assertLessEqual({"PostToolUse", "SessionStart"}, set(config["hooks"]))
        # The relay-inbox write hook went with the relay-start modes (X-4); nothing else may call it.
        self.assertNotIn("relay-write", path.read_text(encoding="utf-8"))
