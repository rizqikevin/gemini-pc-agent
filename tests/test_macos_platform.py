"""macOS adapter regressions; mutations are mocked, never applied to the desktop."""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import macos_native as mac
import platform_os as pos


class MacOSPlatformTests(unittest.TestCase):
    def test_display_has_native_session_and_no_x11_side_effects(self):
        with patch.object(pos, "IS_WINDOWS", False), patch.object(pos, "IS_MACOS", True), patch.object(mac, "has_desktop", return_value=True):
            self.assertEqual(pos.detect_display_env(), {"session_type": "macos", "display": "", "wayland_display": ""})
        with patch.object(pos, "IS_WINDOWS", False), patch.object(pos, "IS_MACOS", True), patch.object(mac, "has_desktop", return_value=False):
            self.assertEqual(pos.detect_display_env()["session_type"], "headless")

    def test_window_titles_are_arguments_not_executable_script(self):
        title = '" & do shell script "touch /tmp/not-executed" & "'
        with patch.object(mac, "permissions", return_value={"accessibility": True}), patch.object(mac.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="ok", stderr="")) as run:
            self.assertTrue(mac.window_action({"pid": 42, "title": title}, "close")[0])
            argv = run.call_args.args[0]
            self.assertEqual(argv[:3], ["/usr/bin/osascript", "-", "42"])
            self.assertEqual(argv[3], title)
            self.assertNotIn(title, run.call_args.kwargs["input"])
            self.assertNotIn("shell", run.call_args.kwargs)

    def test_window_action_denies_missing_permission_without_osascript(self):
        with patch.object(mac, "permissions", return_value={"accessibility": False}), patch.object(mac.subprocess, "run") as run:
            ok, message = mac.window_action({"pid": 42, "title": "test"}, "focus")
            self.assertFalse(ok)
            self.assertIn("Accessibility", message)
            run.assert_not_called()

    def test_missing_screen_permission_fails_before_capture(self):
        with patch.object(mac, "permissions", return_value={"screen_recording": False}):
            with self.assertRaisesRegex(RuntimeError, "Screen Recording"):
                mac.screenshot()

    def test_launch_agent_preserves_path_characters_and_disable_is_non_destructive(self):
        with tempfile.TemporaryDirectory(prefix="mac port & ") as tmp:
            base = Path(tmp) / "project with spaces"
            base.mkdir()
            plist = Path(tmp) / "LaunchAgents" / "agent.plist"
            with patch.object(pos, "IS_MACOS", True), patch.object(pos, "_macos_autostart_path", return_value=plist), patch.object(pos.subprocess, "run") as run:
                result = pos.set_autostart(base, True)
                self.assertTrue(result["ok"])
                data = plistlib.loads(plist.read_bytes())
                self.assertEqual(data["ProgramArguments"], ["/bin/bash", str(base.resolve() / "start.sh")])
                self.assertTrue(data["RunAtLoad"])
                self.assertTrue(data["AbandonProcessGroup"])
                self.assertEqual(data["LimitLoadToSessionType"], "Aqua")
                self.assertTrue(pos.set_autostart(base, False)["ok"])
                self.assertFalse(plist.exists())
                run.assert_not_called()

    def test_open_application_passes_untrusted_name_as_one_arg(self):
        with patch.object(mac.subprocess, "run", return_value=SimpleNamespace(returncode=0, stderr="")) as run:
            self.assertTrue(mac.open_application('App "quoted"; echo unsafe')[0])
            self.assertEqual(run.call_args.args[0], ["/usr/bin/open", "-a", 'App "quoted"; echo unsafe'])

    def test_osascript_timeout_is_reported(self):
        with patch.object(mac.subprocess, "run", side_effect=subprocess.TimeoutExpired("osascript", 15)):
            ok, msg = mac.run_applescript("return 1")
            self.assertFalse(ok)
            self.assertIn("timed out", msg)

    def test_macos_sensitive_paths(self):
        with patch.object(pos, "IS_MACOS", True):
            denied = pos.default_path_denylist()
            self.assertIn("/System", denied)
            self.assertIn(str(Path.home() / "Library/Keychains"), denied)

    @unittest.skipUnless(sys.platform == "darwin", "macOS runtime only")
    def test_native_read_only_telemetry(self):
        self.assertGreater(mac.memory_info()["ram_total_gb"], 0)
        self.assertTrue(0 <= mac.cpu_percent() <= 100)
        self.assertTrue(mac.list_processes("", 10))
        self.assertEqual(set(mac.permissions()), {"accessibility", "screen_recording"})


if __name__ == "__main__":
    unittest.main()
