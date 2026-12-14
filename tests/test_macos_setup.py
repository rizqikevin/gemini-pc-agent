"""macOS Bash 3.2 startup and diagnostic regressions, without changing host services."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import doctor


class MacOSSetupTests(unittest.TestCase):
    def test_setup_selects_versioned_python_before_old_system_python(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bindir = root / "bin"
            bindir.mkdir()
            (bindir / "python3.12").symlink_to(sys.executable)
            old_python = bindir / "python3"
            old_python.write_text("#!/bin/sh\nexit 77\n")
            old_python.chmod(0o755)
            script = root / "setup.sh"
            prefix = (ROOT / "setup.sh").read_text().split("# 2. Create isolated .venv", 1)[0]
            script.write_text(prefix)
            env = dict(os.environ, PATH=f"{bindir}:/usr/bin:/bin")
            env.pop("GPA_PYTHON", None)
            proc = subprocess.run(["/bin/bash", str(script)], env=env, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(str(bindir / "python3.12"), proc.stdout)
            self.assertFalse((root / ".venv").exists())

    def test_start_status_runs_in_system_bash_without_mapfile(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shutil.copy2(ROOT / "start.sh", root / "start.sh")
            (root / ".venv/bin").mkdir(parents=True)
            (root / ".venv/bin/python").symlink_to(sys.executable)
            config = {
                "server": {"port": 1}, "admin": {"port": 2, "enabled": False},
                "tunnel": {"mode": "none", "expose": "private"}, "auth": {"mode": "oauth"},
            }
            (root / "config.py").write_text(
                f"import json\ndef load(): return json.loads({json.dumps(config)!r})\n"
                "def get_node_name(): return 'MacOSPCAgent'\n"
            )
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            before = sorted(str(p.relative_to(root)) for p in root.rglob("*"))
            proc = subprocess.run(["/bin/bash", str(root / "start.sh"), "--status"],
                                  env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("NodeName: MacOSPCAgent", proc.stdout)
            self.assertIn("Mode: none (private)", proc.stdout)
            self.assertNotIn("mapfile: command not found", proc.stderr)
            self.assertEqual(before, sorted(str(p.relative_to(root)) for p in root.rglob("*")))

    @unittest.skipUnless(sys.platform == "darwin", "macOS --linger rejection")
    def test_linger_rejected_before_modifying_autostart(self):
        proc = subprocess.run(["/bin/bash", str(ROOT / "install-autostart.sh"), "--enable", "--linger"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("--linger is Linux-only", proc.stderr)

    def test_doctor_explains_missing_permissions_without_prompting(self):
        caps = {"os_family": "macos", "os_label": "macOS", "display_server": "macos",
                "has_display": True, "permissions": {"accessibility": False, "screen_recording": False}}
        checks = {c["name"]: c for c in doctor._check_gui(caps_probe=lambda: caps)}
        for key in ("macos_accessibility", "macos_screen_recording"):
            self.assertEqual(checks[key]["status"], "WARN")
            self.assertIn("System Settings", checks[key]["detail"])
        caps["permissions"] = {"accessibility": True, "screen_recording": True}
        checks = {c["name"]: c for c in doctor._check_gui(caps_probe=lambda: caps)}
        self.assertEqual(checks["macos_accessibility"]["status"], "PASS")
        self.assertEqual(checks["macos_screen_recording"]["status"], "PASS")


if __name__ == "__main__":
    unittest.main()
