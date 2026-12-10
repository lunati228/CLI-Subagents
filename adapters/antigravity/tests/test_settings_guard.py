import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import settings_guard
from settings_guard import enforce_bridge_settings


class SettingsGuardTests(unittest.TestCase):
    def test_preserves_settings_disables_overages_and_adds_exact_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            workspace = root / "project"
            workspace.mkdir()
            settings = root / "settings.json"
            settings.write_text(
                json.dumps(
                    {
                        "enableTelemetry": False,
                        "useG1Credits": True,
                        "trustedWorkspaces": [str(root / "existing")],
                        "permissions": {"deny": ["command(rm -rf)"]},
                    }
                ),
                encoding="utf-8",
            )
            result = enforce_bridge_settings(settings, workspace)
            value = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(
                result,
                {
                    "overages_changed": True,
                    "workspace_added": True,
                    "workspace_write_added": True,
                },
            )
            self.assertIs(value["useG1Credits"], False)
            self.assertIn(str(workspace), value["trustedWorkspaces"])
            self.assertEqual(value["permissions"]["deny"], ["command(rm -rf)"])
            self.assertIn(
                f"write_file({workspace.as_posix()})",
                value["permissions"]["allow"],
            )

    def test_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            workspace = root / "project"
            workspace.mkdir()
            settings = root / "settings.json"
            settings.write_text(
                json.dumps(
                    {"useG1Credits": False, "trustedWorkspaces": [str(workspace)]}
                ),
                encoding="utf-8",
            )
            before = settings.read_bytes()
            result = enforce_bridge_settings(settings, workspace)
            self.assertEqual(
                result,
                {
                    "overages_changed": False,
                    "workspace_added": False,
                    "workspace_write_added": True,
                },
            )
            self.assertNotEqual(settings.read_bytes(), before)
            second_before = settings.read_bytes()
            second = enforce_bridge_settings(settings, workspace)
            self.assertEqual(
                second,
                {
                    "overages_changed": False,
                    "workspace_added": False,
                    "workspace_write_added": False,
                },
            )
            self.assertEqual(settings.read_bytes(), second_before)

    def test_replacement_temp_created_private(self):
        # AGY-27: temp must be os.open-created with 0o600, not write_text defaults.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            workspace = root / "project"
            workspace.mkdir()
            settings = root / "settings.json"
            settings.write_text(json.dumps({"useG1Credits": True}), encoding="utf-8")
            modes = []
            real_open = os.open

            def spy_open(path, flags, mode=0o777, **kwargs):
                modes.append((Path(path).name, mode))
                return real_open(path, flags, mode, **kwargs)

            with patch.object(settings_guard.os, "open", side_effect=spy_open):
                enforce_bridge_settings(settings, workspace)
            temp_prefix = f".{settings.name}."
            temp_modes = [mode for name, mode in modes if name.startswith(temp_prefix) and name.endswith(".tmp")]
            self.assertTrue(temp_modes, modes)
            self.assertTrue(all(mode == 0o600 for mode in temp_modes))

    @unittest.skipIf(os.name == "nt", "POSIX mode preservation only")
    def test_replacement_preserves_destination_mode_posix(self):
        # AGY-27: POSIX replacement keeps the destination file's mode.
        import stat

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            workspace = root / "project"
            workspace.mkdir()
            settings = root / "settings.json"
            settings.write_text(json.dumps({"useG1Credits": True}), encoding="utf-8")
            os.chmod(settings, 0o640)
            enforce_bridge_settings(settings, workspace)
            self.assertEqual(stat.S_IMODE(settings.stat().st_mode), 0o640)


if __name__ == "__main__":
    unittest.main()
