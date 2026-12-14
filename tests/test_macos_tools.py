"""macOS tool routing and safety tests; never mutate the live desktop."""
from __future__ import annotations

import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import capabilities
import platform_os as pos
from tools import power_sys, productivity


class ToolCollector:
    def __init__(self):
        self.tools = {}

    def tool(self, **_kwargs):
        def register(fn):
            self.tools[fn.__name__] = fn
            return fn
        return register


class MacOSToolTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.object(pos, "IS_WINDOWS", False).start()
        patch.object(pos, "IS_LINUX", False).start()
        patch.object(pos, "IS_MACOS", True).start()
        patch.object(power_sys.security, "audit_log").start()
        patch.object(power_sys, "_INHIBIT_PROC", None).start()
        self.collector = ToolCollector()
        power_sys.register(self.collector)

    def caps(self, *, permitted=True, display="macos"):
        return capabilities.detect_platform_capabilities(
            is_windows=False, is_linux=False, is_macos=True,
            display_env={"session_type": display},
            which_fn=lambda name: f"/usr/bin/{name}",
            has_module_fn=lambda name: True,
            macos_permissions={"accessibility": permitted, "screen_recording": permitted},
        )

    def test_permissions_gate_desktop_tools_without_hiding_core_tools(self):
        caps = self.caps(permitted=False)
        for tool in ("mouse_click", "take_screenshot", "focus_window"):
            ok, message = capabilities.is_tool_available(tool, caps)
            self.assertFalse(ok)
            self.assertIn("Privacy & Security", message)
        self.assertTrue(capabilities.is_tool_available("run_command", caps)[0])
        self.assertFalse(capabilities.is_tool_available("inspect_ui", caps)[0])
        self.assertEqual(caps["autostart_backend"], "launchd")

    def test_mac_desktop_available_only_with_session_and_permissions(self):
        caps = self.caps()
        for key in ("mouse_keyboard", "window_management", "screenshot", "clipboard"):
            self.assertTrue(caps[key], key)
            self.assertFalse(self.caps(display="headless")[key], key)
        self.assertEqual(caps["window_backend"], "quartz_applescript")

    def test_notification_text_is_data_not_applescript(self):
        title = '" & do shell script "touch /tmp/should-not-exist"'
        message = "multiline\nmessage"
        with patch.object(productivity.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertTrue(productivity.send_notification(title, message, "desktop")[0])
        argv = run.call_args.args[0]
        self.assertEqual(argv[-2:], [title, message])
        self.assertNotIn(title, argv[2])
        self.assertNotIn("shell", run.call_args.kwargs)

    def test_caffeinate_assertion_tracks_server_lifetime_and_is_reaped(self):
        proc = MagicMock()
        proc.poll.return_value = None
        with patch.object(power_sys.subprocess, "Popen", return_value=proc) as popen:
            self.assertIn("ENABLED", self.collector.tools["prevent_sleep"](True, True))
            argv = popen.call_args.args[0]
            self.assertEqual(argv[:3], ["/usr/bin/caffeinate", "-di", "-w"])
            self.assertEqual(argv[3], str(power_sys.os.getpid()))
            self.assertIn("DISABLED", self.collector.tools["prevent_sleep"](False))
        proc.terminate.assert_called_once()
        proc.wait.assert_called_once()
        self.assertIsNone(power_sys._INHIBIT_PROC)

    def test_battery_uses_pmset_and_handles_desktop(self):
        output = "Now drawing from 'Battery Power'\n -InternalBattery-0 81%; discharging; 4:10 remaining"
        with patch.object(power_sys.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=output)) as run:
            self.assertIn("81%", self.collector.tools["get_battery_info"]())
        self.assertEqual(run.call_args.args[0], ["/usr/bin/pmset", "-g", "batt"])
        with patch.object(power_sys.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="Now drawing from 'AC Power'")):
            self.assertIn("battery: none", self.collector.tools["get_battery_info"]())

    def test_volume_clamps_and_passes_action_as_argument(self):
        with patch.object(power_sys.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertIn("OK", self.collector.tools["set_volume"]("up", 10000))
            self.assertEqual(run.call_args.args[0][-2:], ["up", "100"])
            self.assertIn("ERROR", self.collector.tools["set_volume"]('up" & do shell script', 1))
            self.assertEqual(run.call_count, 1)

    def test_lock_does_not_attempt_gui_without_accessibility(self):
        with patch.object(pos, "macos_permissions", return_value={"accessibility": False}), patch.object(power_sys.subprocess, "run") as run:
            self.assertIn("Accessibility", self.collector.tools["lock_screen"]())
            run.assert_not_called()

    @unittest.skipUnless(sys.platform == "darwin", "AppleScript compiler requires macOS")
    def test_native_applescripts_compile_without_execution(self):
        scripts = []
        with patch.object(pos, "macos_permissions", return_value={"accessibility": True}), patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.collector.tools["set_volume"]("up", 5)
            scripts.append(run.call_args.args[0][2])
            self.collector.tools["lock_screen"]()
            scripts.append(run.call_args.args[0][2])
            productivity.send_macos_notification("test", "test")
            scripts.append(run.call_args.args[0][2])
        with tempfile.TemporaryDirectory() as directory:
            for index, script in enumerate(scripts):
                result = subprocess.run(["/usr/bin/osacompile", "-o", str(Path(directory) / f"test{index}.scpt"), "-"], input=script, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_mac_paste_uses_command_and_restores_clipboard(self):
        import server
        gui = MagicMock()
        with patch.object(server, "_require_session"), patch.object(server, "_require_pyautogui", return_value=gui), patch.object(server, "_log"), patch.object(server.time, "sleep"), patch.object(server.pyperclip, "paste", return_value="before"), patch.object(server.pyperclip, "copy") as copy:
            server.type_text("after")
        gui.hotkey.assert_called_once_with("command", "v")
        self.assertEqual([c.args[0] for c in copy.call_args_list], ["after", "before"])

    def test_double_click_uses_supported_pyautogui_arguments(self):
        import server
        gui = MagicMock()
        gui.position.return_value = (10, 20)
        with patch.object(server, "_require_session"), patch.object(server, "_require_pyautogui", return_value=gui), patch.object(server, "_log"):
            server.mouse_click(double=True)
        gui.click.assert_called_once_with(button="left", clicks=2, interval=0.08)

    def test_native_clipboard_image_uses_pillow(self):
        collector = ToolCollector()
        productivity.register(collector)
        image = MagicMock()
        with patch("PIL.ImageGrab.grabclipboard", return_value=image), patch.object(productivity, "SHOTS_DIR", MagicMock()):
            # Avoid FastMCP.Image file loading; verify native image dispatch instead.
            with patch.object(productivity, "Image", return_value="image-result"):
                self.assertEqual(collector.tools["clipboard_image"](), "image-result")
        image.save.assert_called_once()


if __name__ == "__main__":
    unittest.main()
