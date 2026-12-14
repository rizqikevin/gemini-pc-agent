"""Native macOS adapters. Imports are lazy so Windows/Linux need no Apple packages.

Permission probes never request consent. Window mutations use fixed AppleScript
source and positional arguments, never interpolated application/window names.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
from pathlib import Path
from typing import Any


def permissions() -> dict[str, bool]:
    result = {"accessibility": False, "screen_recording": False}
    try:
        ax = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        ax.AXIsProcessTrusted.argtypes = []
        ax.AXIsProcessTrusted.restype = ctypes.c_bool
        result["accessibility"] = bool(ax.AXIsProcessTrusted())
    except (OSError, AttributeError):
        pass
    try:
        import Quartz
        result["screen_recording"] = bool(Quartz.CGPreflightScreenCaptureAccess())
    except (ImportError, AttributeError):
        pass
    return result


def has_desktop() -> bool:
    try:
        import Quartz
        session = Quartz.CGSessionCopyCurrentDictionary()
        return bool(session and session.get(Quartz.kCGSessionOnConsoleKey, False))
    except (ImportError, AttributeError):
        try:
            return os.stat("/dev/console").st_uid not in (0, 1)
        except OSError:
            return False


def cpu_percent() -> float:
    import psutil
    return round(psutil.cpu_percent(interval=None), 1)


def memory_info() -> dict[str, Any]:
    import psutil
    mem = psutil.virtual_memory()
    return {"ram_pct": round(mem.percent), "ram_total_gb": round(mem.total / 1024**3, 2),
            "ram_free_gb": round(mem.available / 1024**3, 2)}


def list_processes(name_filter: str, limit: int) -> list[dict[str, Any]]:
    import psutil
    result = []
    needle = name_filter.strip().lower()
    for proc in psutil.process_iter(["pid", "name", "memory_info", "cmdline"], ad_value=None):
        try:
            info = proc.info
            name = info.get("name") or ""
            cmd = " ".join(info.get("cmdline") or []) or name
            if needle and needle not in name.lower() and needle not in cmd.lower():
                continue
            mem = info.get("memory_info")
            result.append({"pid": info["pid"], "name": name, "mem_kb": mem.rss // 1024 if mem else 0, "cmd": cmd})
            if len(result) >= max(1, min(int(limit), 200)):
                break
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return result


def list_windows() -> list[dict[str, Any]]:
    import Quartz
    result = []
    # Including off-screen windows allows a minimized window to be restored.
    windows = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionAll, Quartz.kCGNullWindowID) or []
    for w in windows:
        if int(w.get(Quartz.kCGWindowLayer, 0)) != 0:
            continue
        title = str(w.get(Quartz.kCGWindowName, "") or "").strip()
        if not title:
            continue
        bounds = w.get(Quartz.kCGWindowBounds, {})
        app = str(w.get(Quartz.kCGWindowOwnerName, "") or "")
        result.append({"id": str(w[Quartz.kCGWindowNumber]), "pid": int(w[Quartz.kCGWindowOwnerPID]),
                       "title": title, "app": app, "left": int(bounds.get("X", 0)),
                       "top": int(bounds.get("Y", 0)), "width": int(bounds.get("Width", 0)),
                       "height": int(bounds.get("Height", 0))})
    return result


def run_applescript(source: str, *args: str) -> tuple[bool, str]:
    try:
        result = subprocess.run(["/usr/bin/osascript", "-", *map(str, args)], input=source,
                                capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    if result.returncode:
        return False, ((result.stderr or result.stdout).strip() +
                       " Enable Accessibility and Automation > System Events for the launching app in System Settings > Privacy & Security.")
    return True, result.stdout.strip()


_WINDOW_SCRIPT = '''on run argv
    set targetPid to (item 1 of argv) as integer
    set targetTitle to item 2 of argv
    set operation to item 3 of argv
    tell application "System Events"
        set p to first application process whose unix id is targetPid
        tell p
            set candidates to every window whose name is targetTitle
            if (count candidates) is not 1 then error "Window disappeared or title is ambiguous; list windows again."
            set w to item 1 of candidates
            if operation is "focus" then
                set value of attribute "AXMinimized" of w to false
                set frontmost to true
                perform action "AXRaise" of w
            else if operation is "close" then
                click (first button of w whose subrole is "AXCloseButton")
            else if operation is "resize" then
                set value of attribute "AXMinimized" of w to false
                set position of w to {(item 4 of argv) as integer, (item 5 of argv) as integer}
                set size of w to {(item 6 of argv) as integer, (item 7 of argv) as integer}
            else if operation is "minimize" then
                set value of attribute "AXMinimized" of w to true
            else if operation is "restore" then
                set value of attribute "AXMinimized" of w to false
                if exists attribute "AXFullScreen" of w then set value of attribute "AXFullScreen" of w to false
            else if operation is "maximize" then
                set value of attribute "AXMinimized" of w to false
                set value of attribute "AXFullScreen" of w to true
            else
                error "Unsupported window operation"
            end if
        end tell
    end tell
    return operation & " succeeded"
end run
'''


def window_action(window: dict[str, Any], operation: str, *values: int) -> tuple[bool, str]:
    if not permissions()["accessibility"]:
        return False, "macOS Accessibility permission required. Enable the launching app in System Settings > Privacy & Security > Accessibility, then restart the agent."
    return run_applescript(_WINDOW_SCRIPT, str(window["pid"]), window["title"], operation, *map(str, values))


def active_window_title() -> str:
    try:
        from AppKit import NSWorkspace
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        pid = app.processIdentifier() if app else None
        for window in list_windows():
            if window["pid"] == pid:
                return window["title"]
    except (ImportError, AttributeError):
        pass
    return ""


def list_monitors() -> list[tuple[int, int, int, int]]:
    import Quartz
    error, displays, count = Quartz.CGGetActiveDisplayList(32, None, None)
    if error:
        return []
    result = []
    for display in displays[:count]:
        rect = Quartz.CGDisplayBounds(display)
        x, y = int(rect.origin.x), int(rect.origin.y)
        result.append((x, y, x + int(rect.size.width), y + int(rect.size.height)))
    return result


def screenshot(bbox=None, all_screens=False):
    if not permissions()["screen_recording"]:
        raise RuntimeError("macOS Screen Recording permission required. Enable the launching app in System Settings > Privacy & Security > Screen Recording, then restart the agent.")
    from PIL import ImageGrab
    # Pillow uses macOS screencapture. Explicit bounding boxes use logical points,
    # avoiding the Retina 2x full-screen image / mouse coordinate mismatch.
    if bbox is None:
        monitors = list_monitors()
        if not monitors:
            raise RuntimeError("No active macOS display available")
        bbox = ((min(m[0] for m in monitors), min(m[1] for m in monitors),
                 max(m[2] for m in monitors), max(m[3] for m in monitors)) if all_screens else monitors[0])
    return ImageGrab.grab(bbox=bbox)


def open_application(target: str) -> tuple[bool, str]:
    # An explicit file/URL uses Launch Services; a bare application name uses -a.
    path = Path(target).expanduser()
    if path.exists() or "://" in target:
        argv = ["/usr/bin/open", "--", str(path) if path.exists() else target]
    else:
        argv = ["/usr/bin/open", "-a", target]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=10)
        return proc.returncode == 0, (proc.stderr.strip() or f"Opened {target}")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
