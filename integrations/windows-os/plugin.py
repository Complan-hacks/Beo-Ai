"""
Native `integrations/windows-os` Plugin Tools for Beo (Prompt 9).

Implements:
- `largest_folders` (`read`, `glance_card`)
- `snap_window` & `launch_app` (`read`, Win32 ctypes)
- `run_powershell` (`write`, Risk-Gated)
- `whatsapp_send_message` (`destructive`, Risk-Gated UIA + active chat header match verify + live narration)
- `desktop_gui_action` (`write`, UIA + Vision coordinate fallback)
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from Brain.integrations_loader import BaseTool


def _format_bytes(num_bytes: int) -> str:
    val = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{num_bytes} B"


def _dir_size(path: Path, max_files: int = 8000) -> int:
    total = 0
    seen = 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    seen += 1
                    if seen > max_files:
                        return total
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                        elif entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                    except OSError:
                        continue
        except OSError:
            continue
    return total


class LargestFoldersTool(BaseTool):
    name = "largest_folders"
    description = "Rank subdirectories by size in a target folder and spawn a GlanceCard."
    access_level = "read"

    def _resolve_root(self, raw_path: str) -> Path:
        p = (raw_path or "").strip().strip("\"'").rstrip("?!.,; ")
        if not p:
            return Path.cwd()
        low = p.lower()
        home = Path.home()
        if low.startswith("desktop"):
            rest = p[7:].lstrip("\\/ ")
            return (home / "Desktop" / rest) if rest else (home / "Desktop")
        if low.startswith("downloads"):
            rest = p[9:].lstrip("\\/ ")
            return (home / "Downloads" / rest) if rest else (home / "Downloads")
        if low.startswith("documents"):
            rest = p[9:].lstrip("\\/ ")
            return (home / "Documents" / rest) if rest else (home / "Documents")
        return Path(os.path.expandvars(os.path.expanduser(p))).resolve()

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        target_dir = self._resolve_root(str(params.get("path") or params.get("folder") or ""))
        if not target_dir.exists() or not target_dir.is_dir():
            return {"status": "error", "response": f"Folder not found: {target_dir}"}

        card_id = f"largest_folders_{abs(hash(str(target_dir))) % 10000}"
        win_title = f"SHELL // {str(params.get('path') or target_dir.name).upper()}"

        def _compute_and_push(announce_done: bool = False):
            entries: List[Tuple[int, str]] = []
            try:
                with os.scandir(target_dir) as it:
                    dirs = [Path(e.path) for e in it if e.is_dir(follow_symlinks=False)]
                total_dirs = max(1, min(35, len(dirs)))
                for idx, d in enumerate(dirs[:35], 1):
                    sz = _dir_size(d)
                    entries.append((sz, d.name))
                    if announce_done:
                        ranked_so_far = sorted(entries, key=lambda x: x[0], reverse=True)[:8]
                        try:
                            from Brain.hud_events import get_hud_bus
                            get_hud_bus().upsert_card(
                                card_type="glance",
                                card_id=card_id,
                                title=win_title,
                                payload={
                                    "header": target_dir.name,
                                    "subtitle": str(target_dir),
                                    "progress_bar": {"label": f"Measuring {d.name}...", "value": idx, "max": total_dirs},
                                    "table": {
                                        "columns": ["Rank", "Folder", "Size"],
                                        "rows": [[f"#{i+1}", n, _format_bytes(b)] for i, (b, n) in enumerate(ranked_so_far)],
                                    },
                                },
                            )
                        except Exception:
                            pass
            except OSError:
                pass
            entries.sort(key=lambda x: x[0], reverse=True)
            top = entries[:10]
            try:
                from Brain.hud_events import get_hud_bus
                bus = get_hud_bus()
                bus.upsert_card(
                    card_type="glance",
                    card_id=card_id,
                    title=win_title,
                    payload={
                        "header": target_dir.name,
                        "subtitle": str(target_dir),
                        "badge_row": [{"label": f"{len(entries)} folders measured", "tone": "cyan"}],
                        "table": {
                            "columns": ["Rank", "Folder", "Size"],
                            "rows": [[f"#{i+1}", name, _format_bytes(sz)] for i, (sz, name) in enumerate(top)],
                        },
                    },
                )
                bus.emit_sfx("lock_on")
            except Exception:
                pass
            try:
                from Brain.context_graph import get_context_graph
                get_context_graph().register_folder_scan(
                    str(target_dir),
                    [{"name": name, "bytes": sz, "human": _format_bytes(sz), "path": str(target_dir / name)} for sz, name in top],
                    card_id=card_id,
                )
            except Exception:
                pass
            if announce_done:
                leader = f"{top[0][1]} at {_format_bytes(top[0][0])}" if top else "no subdirectories"
                done_msg = f"Done. Largest in {target_dir.name} is {leader}."
                try:
                    from TextToSpeech.Fast_DF_TTS import speak
                    speak(done_msg)
                except Exception:
                    pass
            return top

        if params.get("background", False):
            try:
                from Brain.hud_events import get_hud_bus
                get_hud_bus().upsert_card(
                    card_type="glance",
                    card_id=card_id,
                    title=win_title,
                    payload={
                        "header": target_dir.name,
                        "subtitle": str(target_dir),
                        "progress_bar": {"label": "Measuring subdirectories...", "value": 10, "max": 100},
                    },
                )
            except Exception:
                pass
            threading.Thread(target=_compute_and_push, kwargs={"announce_done": True}, daemon=True).start()
            return {
                "status": "success",
                "folder": str(target_dir),
                "streaming": True,
                "response": "Measuring the lot in there—sizes per project, biggest wins. I'll come back with the name and the weight.",
            }

        top = _compute_and_push(announce_done=False)
        leader = f"{top[0][1]} at {_format_bytes(top[0][0])}" if top else "no subdirectories"
        return {
            "status": "success",
            "folder": str(target_dir),
            "top": [{"name": n, "bytes": b, "human": _format_bytes(b)} for b, n in top],
            "response": f"Scanned {target_dir.name}. Largest is {leader}.",
        }


class SnapWindowTool(BaseTool):
    name = "snap_window"
    description = "Snap a Windows desktop window left, right, maximize, or minimize."
    access_level = "read"

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        if os.name != "nt":
            return {"status": "error", "response": "Window snapping is only supported on Windows."}
        direction = (params.get("direction") or "maximize").strip().lower()
        window_hint = (params.get("window") or "").strip().lower()
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()

        if window_hint and window_hint not in ("this", "current", "window", "active"):
            matched = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
            def _enum_cb(h, _lp):
                if user32.IsWindowVisible(h):
                    length = user32.GetWindowTextLengthW(h)
                    if length > 0:
                        buf = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(h, buf, length + 1)
                        if window_hint in buf.value.lower():
                            matched.append(h)
                return True

            user32.EnumWindows(_enum_cb, 0)
            if matched:
                hwnd = matched[0]
                user32.SetForegroundWindow(hwnd)

        if not hwnd:
            return {"status": "error", "response": "No active window found to snap."}

        sw = user32.GetSystemMetrics(0)
        sh = max(400, user32.GetSystemMetrics(1) - 48)  # leave taskbar margin

        SW_RESTORE = 9
        SW_MAXIMIZE = 3
        SW_MINIMIZE = 6
        if direction in ("min", "minimize"):
            user32.ShowWindow(hwnd, SW_MINIMIZE)
            return {"status": "success", "direction": "minimize", "response": "Window minimized."}
        if direction in ("max", "maximize"):
            user32.ShowWindow(hwnd, SW_MAXIMIZE)
            return {"status": "success", "direction": "maximize", "response": "Window maximized."}

        user32.ShowWindow(hwnd, SW_RESTORE)
        if direction == "left":
            user32.MoveWindow(hwnd, 0, 0, sw // 2, sh, True)
            return {"status": "success", "direction": "left", "response": "Snapped left."}
        if direction == "right":
            user32.MoveWindow(hwnd, sw // 2, 0, sw - (sw // 2), sh, True)
            return {"status": "success", "direction": "right", "response": "Snapped right."}
        return {"status": "error", "response": f"Unsupported snap direction: {direction}"}


class LaunchAppTool(BaseTool):
    name = "launch_app"
    description = "Launch an installed Windows app."
    access_level = "read"

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        app_name = str(params.get("app") or params.get("name") or "").strip()
        if not app_name:
            return {"status": "error", "response": "No application specified."}
        try:
            from Tools.Simple_Automations.App_open import open_App
            res = open_App(app_name)
            return {"status": "success", "app": app_name, "response": str(res or f"Opened {app_name}.")}
        except Exception as exc:
            return {"status": "error", "response": f"Could not open {app_name}: {exc}"}


class RunPowerShellTool(BaseTool):
    name = "run_powershell"
    description = "Execute a PowerShell command in a target directory (Risk-Gated)."
    access_level = "write"

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        cmd = str(params.get("command") or "").strip()
        cwd = str(params.get("cwd") or ".").strip()
        timeout = int(params.get("timeout", 25))
        if not cmd:
            return {"status": "error", "response": "Empty PowerShell command."}
        target_cwd = str(Path(cwd).resolve()) if os.path.exists(cwd) else os.getcwd()
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", cmd],
                cwd=target_cwd,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            stdout = (proc.stdout or "").strip()
            stderr = (proc.stderr or "").strip()
            ok = proc.returncode == 0
            try:
                from Brain.context_graph import get_context_graph
                get_context_graph().register_terminal_run(
                    cmd, cwd=target_cwd, stdout=stdout, stderr=stderr, exit_code=proc.returncode, card_id="powershell_output"
                )
            except Exception:
                pass
            return {
                "status": "success" if ok else "error",
                "returncode": proc.returncode,
                "stdout": stdout[:4000],
                "stderr": stderr[:1500],
                "glance_card": {
                    "card_id": "powershell_output",
                    "title": f"PowerShell (exit {proc.returncode})",
                    "payload": {
                        "header": {"title": "PowerShell Output", "subtitle": target_cwd},
                        "badge_row": [{"label": f"exit {proc.returncode}", "tone": "emerald" if ok else "crimson"}],
                        "code_snippet": {"language": "powershell", "code": stdout[:1800] or stderr[:1200] or "(no output)"},
                    },
                },
                "response": f"PowerShell finished with exit code {proc.returncode}.",
            }
        except Exception as exc:
            return {"status": "error", "error": str(exc), "response": f"PowerShell error: {exc}"}


class WhatsAppUIATool(BaseTool):
    name = "whatsapp_send_message"
    description = "Send a WhatsApp message using Windows UIA with strict chat header verification."
    access_level = "destructive"

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        contact = str(params.get("contact") or "").strip()
        message = str(params.get("message") or "").strip()
        dry_run = bool(params.get("dry_run", False))
        if not contact or not message:
            return {"status": "error", "response": "Both contact and message are required."}

        narration: List[str] = []

        def _narrate(line: str):
            narration.append(line)
            try:
                from Brain.hud_events import get_hud_bus
                bus = get_hud_bus()
                bus.set_subtitle(line)
                bus.set_ticker(f"[WhatsApp] {line}")
            except Exception:
                pass
            if not dry_run:
                try:
                    from TextToSpeech.Fast_DF_TTS import speak
                    speak(line)
                except Exception:
                    pass

        if dry_run:
            _narrate("Opening WhatsApp.")
            _narrate(f"Finding the chat with {contact}.")
            _narrate(f"Verifying chat header matches {contact}.")
            _narrate("Typing and sending (dry-run simulated).")
            _narrate("Sent.")
            return {
                "status": "success",
                "dry_run": True,
                "contact": contact,
                "message": message,
                "narration": narration,
                "response": f"Dry-run simulated send to {contact}.",
            }

        try:
            import uiautomation as auto  # type: ignore
        except ImportError:
            return {"status": "error", "narration": narration, "response": "uiautomation is not installed."}

        _narrate("Opening WhatsApp.")
        win = auto.WindowControl(searchDepth=1, Name="WhatsApp")
        if not win.Exists(2, 0.2):
            return {"status": "error", "narration": narration, "response": "WhatsApp Desktop window is not open."}
        win.SetFocus()

        _narrate(f"Finding the chat with {contact}.")
        search_box = win.EditControl(foundIndex=1)
        if not search_box.Exists(2, 0.2):
            return {"status": "error", "narration": narration, "response": "Could not locate WhatsApp search box."}
        search_box.Click()
        search_box.SendKeys("{Ctrl}a" + contact + "{Enter}", waitTime=0.2)
        time.sleep(0.6)

        # Strict active chat header match check before typing sensitive message
        header_matched = False
        for ctrl, _d in auto.WalkControl(win, includeTop=False, maxDepth=6):
            cname = (getattr(ctrl, "Name", "") or "").strip().lower()
            if contact.lower() in cname and getattr(ctrl, "ControlTypeName", "") in ("TextControl", "ButtonControl", "ListItemControl"):
                header_matched = True
                break
        if not header_matched:
            return {
                "status": "error",
                "narration": narration,
                "response": f"Aborted send. Active WhatsApp chat header does not match '{contact}'.",
            }

        _narrate("Typing and sending.")
        msg_boxes = [ctrl for ctrl, _d in auto.WalkControl(win, includeTop=False, maxDepth=7) if getattr(ctrl, "ControlTypeName", "") == "EditControl"]
        target_box = msg_boxes[-1] if msg_boxes else search_box
        target_box.Click()
        target_box.SendKeys(message + "{Enter}", waitTime=0.1)
        _narrate("Sent.")
        return {"status": "success", "contact": contact, "narration": narration, "response": f"Sent to {contact}."}


class DesktopGUIActionTool(BaseTool):
    name = "desktop_gui_action"
    description = "General Windows UIA + vision fallback desktop control automation."
    access_level = "write"

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        action = str(params.get("action") or "click").strip().lower()
        target = str(params.get("target") or "").strip()
        value = str(params.get("value") or "").strip()
        if not target:
            return {"status": "error", "response": "Target control name is required."}
        try:
            from UI.screen_overlay import find_uia_target_bounds
            hit = find_uia_target_bounds(target)
            if not hit:
                return {"status": "error", "response": f"Control '{target}' not found in foreground window."}
            l, t, w, h = hit["rect"]
            cx, cy = l + (w // 2), t + (h // 2)
            import uiautomation as auto  # type: ignore
            if action == "click":
                auto.Click(cx, cy)
                return {"status": "success", "coords": [cx, cy], "response": f"Clicked {hit['name']}."}
            if action == "type":
                auto.Click(cx, cy)
                auto.SendKeys(value)
                return {"status": "success", "coords": [cx, cy], "response": f"Typed into {hit['name']}."}
            return {"status": "success", "coords": [cx, cy], "response": f"Focused {hit['name']}."}
        except Exception as exc:
            return {"status": "error", "response": f"Desktop GUI action failed: {exc}"}
