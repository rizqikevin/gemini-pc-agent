"""Real macOS startup/MCP/shutdown smoke test in an isolated checkout.

Uses ephemeral loopback ports and fake local tokens. Never exercises desktop
input, screen capture, autostart, public tunnels, or the user's configuration.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@unittest.skipUnless(sys.platform == "darwin", "Native macOS lifecycle test")
class MacOSRuntimeTests(unittest.TestCase):
    def test_local_start_mcp_tools_and_stop(self):
        # A path with spaces also verifies shell/plist argument handling.
        with tempfile.TemporaryDirectory(prefix="gpa mac runtime ") as directory:
            root = Path(directory).resolve()
            for pattern in ("*.py", "*.sh", "VERSION", "config.example.json"):
                for source in ROOT.glob(pattern):
                    shutil.copy2(source, root / source.name)
            for name in ("tools", "web"):
                shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
            (root / ".venv").symlink_to(Path(sys.prefix), target_is_directory=True)
            workspace = root / "workspace"
            workspace.mkdir()
            port = free_port()
            admin_port = free_port()
            while admin_port == port:
                admin_port = free_port()
            token = "gpa_macos_runtime_test_token_1234567890"
            (root / "secret-token.txt").write_text(token, encoding="utf-8")
            (root / "admin-token.txt").write_text("gpa_macos_test_admin_1234567890", encoding="utf-8")
            config = {
                "version": 2,
                "server": {"port": port},
                "admin": {"port": admin_port},
                "auth": {"mode": "token"},
                "tunnel": {"mode": "none", "target_port": port},
                "security": {
                    "default_policy": "deny", "require_approval": False,
                    "tool_policy": {name: "allow" for name in (
                        "agent_bootstrap", "get_system_info", "run_command", "read_file", "write_file"
                    )},
                    "access_scope": {"mode": "project", "allowed_projects": [str(workspace)]},
                },
            }
            (root / "config.json").write_text(json.dumps(config), encoding="utf-8")
            env = dict(os.environ)
            # No inherited live credentials or port overrides in subprocesses.
            for key in list(env):
                if key.startswith("GEMINI_AGENT_"):
                    del env[key]
            try:
                started = subprocess.run(
                    ["/bin/bash", str(root / "start.sh"), "--mode", "none"],
                    cwd=root, env=env, capture_output=True, text=True, timeout=60,
                )
                self.assertEqual(started.returncode, 0, started.stderr)
                state = json.loads((root / "logs/state.json").read_text())
                watchdog_pid = state["watchdog_pid"]
                self.assertEqual(os.getsid(watchdog_pid), watchdog_pid)
                base = f"http://127.0.0.1:{port}"
                health = httpx.get(base + "/health", timeout=10)
                self.assertEqual(health.status_code, 200)
                self.assertEqual(health.json()["server"], "MacOSPCAgent")
                self.assertEqual(health.json()["platform"], "macos")
                self.assertEqual(health.json()["auth"], "bearer-token")
                self.assertEqual(httpx.post(base + "/mcp", json={}, timeout=10).status_code, 401)
                self.assertEqual(httpx.get(f"http://127.0.0.1:{admin_port}/health", timeout=10).status_code, 200)
                self.assertEqual(httpx.get(f"http://127.0.0.1:{admin_port}/", timeout=10).status_code, 200)

                async def probe():
                    async with streamablehttp_client(base + "/mcp", headers={"Authorization": f"Bearer {token}"}) as streams:
                        async with ClientSession(streams[0], streams[1]) as session:
                            await session.initialize()
                            names = {tool.name for tool in (await session.list_tools()).tools}
                            self.assertIn("run_command", names)
                            self.assertNotIn("inspect_ui", names)
                            for name, args, expected in (
                                ("run_command", {"command": "printf macos_shell_ok", "cwd": str(workspace)}, "macos_shell_ok"),
                                ("write_file", {"path": str(workspace / "smoke.txt"), "content": "macos_file_ok"}, None),
                                ("read_file", {"path": str(workspace / "smoke.txt")}, "macos_file_ok"),
                                ("get_system_info", {}, None),
                                ("agent_bootstrap", {}, "macos"),
                            ):
                                result = await session.call_tool(name, args)
                                self.assertFalse(result.isError, str(result))
                                if expected:
                                    self.assertIn(expected, "\n".join(getattr(c, "text", "") for c in result.content))
                            self.assertEqual((workspace / "smoke.txt").read_text(), "macos_file_ok")
                asyncio.run(probe())
            finally:
                stopped = subprocess.run(
                    ["/bin/bash", str(root / "start.sh"), "--stop"],
                    cwd=root, env=env, capture_output=True, text=True, timeout=40,
                )
                self.assertEqual(stopped.returncode, 0, stopped.stderr)
                for service_port in (port, admin_port):
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        with socket.socket() as sock:
                            if sock.connect_ex(("127.0.0.1", service_port)) != 0:
                                break
                        time.sleep(0.1)
                    else:
                        self.fail(f"Owned service still listening after stop: {service_port}")


if __name__ == "__main__":
    unittest.main()
