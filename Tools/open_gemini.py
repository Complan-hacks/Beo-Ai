"""
Dedicated Gemini / Configurable AI App Launcher for BUDDHA.

Priority order:
1. Installed desktop / Chrome / Edge PWA app (Start Menu shortcuts + Get-StartApps)
2. Google Chrome (Registry App Paths -> Program Files / LocalAppData) at https://gemini.google.com/app
3. Default system browser (os.startfile / webbrowser.open fallback)

Never auto-types or auto-sends into a web page: when a prompt is provided,
saves the prior clipboard to UndoStack, places the prompt on the clipboard,
and instructs the user to paste with Ctrl+V.
"""

from __future__ import annotations

import ctypes
import os
import re
import subprocess
import time
import webbrowser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


_AI_APP_CATALOG: Dict[str, Dict[str, Any]] = {
    "gemini": {
        "label": "Gemini",
        "keywords": ["gemini", "google gemini"],
        "url": "https://gemini.google.com/app",
    },
    "chatgpt": {
        "label": "ChatGPT",
        "keywords": ["chatgpt", "openai"],
        "url": "https://chatgpt.com",
    },
    "perplexity": {
        "label": "Perplexity",
        "keywords": ["perplexity"],
        "url": "https://www.perplexity.ai",
    },
}

_IGNORED_WINDOW_MARKERS = (
    "visual studio",
    "antigravity",
    "powershell",
    "command prompt",
    "cmd.exe",
    ".py",
    "pytest",
    "unittest",
)


def get_ai_app_config() -> Dict[str, Any]:
    """Read BEO_AI_APP (or BUDDHA_AI_APP fallback) and fallback order from .env."""
    target = (os.getenv("BEO_AI_APP") or os.getenv("BUDDHA_AI_APP") or "gemini").strip().lower()
    if target in ("claude", "ai", "default", ""):
        target = "gemini"
    url_env = (os.getenv("BEO_AI_URL") or os.getenv("BUDDHA_AI_URL") or "").strip()
    spec = dict(_AI_APP_CATALOG.get(target) or {
        "label": target.title(),
        "keywords": [target],
        "url": url_env or "https://gemini.google.com/app",
    })
    if url_env:
        spec["url"] = url_env
    raw_fb = (os.getenv("BEO_AI_FALLBACKS") or os.getenv("BUDDHA_AI_FALLBACKS") or "chrome,browser").strip()
    fallbacks = [x.strip().lower() for x in raw_fb.split(",") if x.strip()]
    spec["target"] = target
    spec["fallbacks"] = fallbacks or ["chrome", "browser"]
    return spec


def _get_visible_window_titles() -> List[str]:
    """Return titles of visible desktop windows using Win32 EnumWindows (zero extra deps)."""
    titles: List[str] = []
    if os.name == "nt":
        try:
            user32 = ctypes.windll.user32
            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def _cb(hwnd, _lparam):
                if user32.IsWindowVisible(hwnd):
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buf = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, buf, length + 1)
                        if buf.value:
                            titles.append(buf.value)
                return True

            user32.EnumWindows(WNDENUMPROC(_cb), 0)
            if titles:
                return titles
        except Exception:
            pass
    try:
        import pygetwindow as gw  # type: ignore

        for w in gw.getAllWindows():
            t = getattr(w, "title", "")
            if t and getattr(w, "visible", True):
                titles.append(t)
    except Exception:
        pass
    return titles


def _find_matching_window(keyword: str) -> Optional[str]:
    """Return matching non-IDE window title containing `keyword`, else None."""
    kw = (keyword or "gemini").lower()
    for title in _get_visible_window_titles():
        tl = title.lower()
        if kw in tl and not any(bad in tl for bad in _IGNORED_WINDOW_MARKERS):
            return title
    return None


def wait_for_window(
    title_keyword: str = "Gemini",
    timeout: float = 8.0,
    poll_interval: float = 0.4,
) -> Optional[str]:
    """Poll up to `timeout` seconds for a visible window matching `title_keyword`."""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        found = _find_matching_window(title_keyword)
        if found:
            return found
        if time.monotonic() >= deadline:
            return None
        time.sleep(min(poll_interval, max(0.05, deadline - time.monotonic())))


def find_start_menu_shortcut(keywords: List[str]) -> Optional[str]:
    """Search Windows Start Menu & Desktop for .lnk/.url matching `keywords` (incl. Chrome/Edge PWAs)."""
    roots = [
        Path(os.getenv("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.getenv("PROGRAMDATA", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.path.expanduser("~")) / "Desktop",
    ]
    kws = [k.lower() for k in keywords if k]
    for root in roots:
        if not str(root) or not root.exists():
            continue
        try:
            for item in root.rglob("*"):
                if item.suffix.lower() not in (".lnk", ".url"):
                    continue
                stem = item.stem.lower()
                if any(k in stem for k in kws):
                    return str(item)
        except Exception:
            continue
    return None


def find_installed_start_app_id(keywords: List[str]) -> Optional[str]:
    """Query `Get-StartApps` for installed Store/UWP/PWA apps matching `keywords`."""
    if os.name != "nt":
        return None
    for kw in keywords:
        safe_kw = re.sub(r"[^A-Za-z0-9 ]", "", kw).strip()
        if not safe_kw:
            continue
        ps_cmd = (
            f"Get-StartApps | Where-Object {{ $_.Name -like '*{safe_kw}*' }} | "
            f"Select-Object -First 1 -ExpandProperty AppID"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=4,
            )
            app_id = (proc.stdout or "").strip()
            if proc.returncode == 0 and app_id:
                return app_id
        except Exception:
            continue
    return None


def _launch_installed_app(keywords: List[str]) -> bool:
    """Attempt to launch installed desktop/PWA app via Start Menu shortcut or Get-StartApps."""
    shortcut = find_start_menu_shortcut(keywords)
    if shortcut:
        try:
            os.startfile(shortcut)
            return True
        except Exception:
            pass

    app_id = find_installed_start_app_id(keywords)
    if app_id:
        try:
            subprocess.Popen(
                ["explorer.exe", f"shell:AppsFolder\\{app_id}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception:
            pass

    # If a dedicated window is already open (ignoring IDE windows), count as found
    for kw in keywords:
        if _find_matching_window(kw):
            return True
    return False


def find_chrome_executable() -> Optional[str]:
    """Locate chrome.exe via Windows Registry App Paths first, then standard install folders."""
    if os.name == "nt":
        try:
            import winreg

            reg_locations = [
                (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
            ]
            for hive, subkey in reg_locations:
                try:
                    with winreg.OpenKey(hive, subkey) as key:
                        val, _ = winreg.QueryValueEx(key, "")
                        if val and os.path.isfile(str(val).strip('"')):
                            return str(val).strip('"')
                        try:
                            dir_val, _ = winreg.QueryValueEx(key, "Path")
                            if dir_val:
                                joined = os.path.join(str(dir_val), "chrome.exe")
                                if os.path.isfile(joined):
                                    return joined
                        except OSError:
                            pass
                except OSError:
                    continue
        except Exception:
            pass

    standard_paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.join(os.getenv("LOCALAPPDATA", ""), r"Google\Chrome\Application\chrome.exe"),
    ]
    for path in standard_paths:
        if path and os.path.isfile(path):
            return path
    return None


def _launch_chrome_url(chrome_exe: str, url: str) -> None:
    subprocess.Popen(
        [chrome_exe, url],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _launch_default_browser(url: str) -> None:
    if os.name == "nt":
        try:
            os.startfile(url)
            return
        except Exception:
            pass
    webbrowser.open(url)


def _copy_prompt_with_undo(prompt: str) -> bool:
    """Save previous clipboard onto UndoStack (so 'undo that' restores it) and copy prompt."""
    try:
        import pyperclip
    except Exception:
        return False

    prev_clip = ""
    try:
        val = pyperclip.paste()
        prev_clip = val if isinstance(val, str) else ""
    except Exception:
        prev_clip = ""

    try:
        from Brain.guards import get_undo_stack
        get_undo_stack().push_clipboard(prev_clip)
    except Exception:
        pass

    try:
        pyperclip.copy(prompt)
        return True
    except Exception:
        return False


def open_gemini(
    prompt: Optional[str] = None,
    speak_fn: Optional[Callable[[str], Any]] = None,
    window_timeout: float = 8.0,
) -> Dict[str, Any]:
    """
    Open the configured AI app (Gemini by default) via:
      1. Installed app / Start Menu PWA / Get-StartApps
      2. Google Chrome -> https://gemini.google.com/app
      3. Default browser -> https://gemini.google.com/app

    Polls up to `window_timeout` seconds for the window title, puts any `prompt`
    on the clipboard (with UndoStack backup of previous clipboard), and never auto-sends.
    """
    cfg = get_ai_app_config()
    label = cfg["label"]
    keywords = cfg["keywords"]
    url = cfg["url"]
    fallbacks = cfg["fallbacks"]

    def _say(line: str) -> None:
        if not line:
            return
        if speak_fn is not None:
            try:
                speak_fn(line)
            except Exception:
                pass
        else:
            try:
                from TextToSpeech.Fast_DF_TTS import speak
                speak(line)
            except Exception:
                pass

    spoken_lines: List[str] = []
    path_used = ""

    # Step 1: Installed Gemini desktop app / PWA
    if _launch_installed_app(keywords):
        path_used = "app"
        line1 = f"Opening the {label} app."
        spoken_lines.append(line1)
        _say(line1)
    else:
        # Step 2: Chrome fallback (registry App Paths -> standard paths)
        chrome_exe = find_chrome_executable() if "chrome" in fallbacks else None
        if chrome_exe:
            _launch_chrome_url(chrome_exe, url)
            path_used = "chrome"
            line1 = f"{label} app isn't installed, opening it in Chrome."
            spoken_lines.append(line1)
            _say(line1)
        elif "browser" in fallbacks or not chrome_exe:
            # Step 3: Default system browser fallback
            _launch_default_browser(url)
            path_used = "browser"
            line1 = f"Chrome isn't installed, opening {label} in your default browser."
            spoken_lines.append(line1)
            _say(line1)

    # Step 5: Poll up to 8s for window title
    win_title = wait_for_window(title_keyword=label, timeout=window_timeout)
    window_found = bool(win_title)
    if window_found:
        line2 = f"{label} is open."
    else:
        line2 = f"Launched {label}, though I didn't see a {label} window appear within {int(window_timeout)} seconds."
    spoken_lines.append(line2)
    _say(line2)

    # Step 6: Copy prompt with UndoStack preservation (never auto-type/send)
    clipboard_saved = False
    clean_prompt = (prompt or "").strip()
    if clean_prompt:
        clipboard_saved = _copy_prompt_with_undo(clean_prompt)
        if clipboard_saved:
            line3 = "Paste it with Ctrl+V."
            spoken_lines.append(line3)
            _say(line3)

    return {
        "status": "success",
        "success": True,
        "app": cfg["target"],
        "url": url,
        "path_used": path_used,
        "window_found": window_found,
        "window_title": win_title,
        "clipboard_saved": clipboard_saved,
        "prompt": clean_prompt or None,
        "spoken_lines": spoken_lines,
        "response": " ".join(spoken_lines),
    }
