"""
Embedded Autonomous Coding Agent via Windows ConPTY (`pywinpty`) for Beo (Prompt 10).

Spawns interactive coding/CLI sessions (`claude`, `aider`, `codex`, `powershell`, etc.)
in a project folder, streams live ANSI output to floating `xterm.js` `TerminalCard`s
over HUDEventBus WebSocket, and supports clean shutdown on exit.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

_ROOT_DIR = Path(__file__).resolve().parent.parent


class ConPTYSession:
    def __init__(self, session_id: str, command: str, cwd: str):
        self.session_id = session_id
        self.card_id = f"terminal_{session_id}"
        self.command = command
        self.cwd = cwd
        self.status = "running"
        self.buffer: str = ""
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._pty = None
        self._proc = None
        self._thread: Optional[threading.Thread] = None

    def append_output(self, chunk: str) -> None:
        if not chunk:
            return
        with self._lock:
            self.buffer = (self.buffer + chunk)[-24000:]
        try:
            from Brain.hud_events import get_hud_bus
            bus = get_hud_bus()
            bus.publish({"type": "terminal_output", "session_id": self.session_id, "card_id": self.card_id, "data": chunk})
            bus.publish({"type": "widget_update", "action": "append_log", "session_id": self.session_id, "card_id": self.card_id, "data": chunk})
        except Exception:
            pass

    def emit_card(self, minimized: bool = False) -> None:
        try:
            from Brain.hud_events import get_hud_bus
            get_hud_bus().upsert_card(
                card_type="terminal",
                card_id=self.card_id,
                title=f"ConPTY · {self.command[:36]}",
                minimized=minimized,
                payload={
                    "session_id": self.session_id,
                    "command": self.command,
                    "cwd": self.cwd,
                    "status": self.status,
                    "buffer": self.buffer[-8000:],
                },
            )
        except Exception:
            pass

    def write(self, data: str) -> bool:
        try:
            if self._pty is not None:
                self._pty.write(data)
                return True
            if self._proc is not None and self._proc.stdin:
                self._proc.stdin.write(data)
                self._proc.stdin.flush()
                return True
        except Exception:
            pass
        return False

    def resize(self, cols: int, rows: int) -> None:
        try:
            if self._pty is not None:
                self._pty.setwinsize(max(10, int(rows)), max(20, int(cols)))
        except Exception:
            pass

    def kill(self) -> None:
        self._stop.set()
        self.status = "stopped"
        try:
            if self._pty is not None:
                self._pty.close(force=True)
        except Exception:
            pass
        try:
            if self._proc is not None and self._proc.poll() is None:
                self._proc.terminate()
        except Exception:
            pass
        self.emit_card(minimized=False)


class ConPTYManager:
    """Manages concurrent Windows ConPTY sessions for coding agents & shell tasks."""

    def __init__(self):
        self._lock = threading.RLock()
        self._sessions: Dict[str, ConPTYSession] = {}

    def spawn_session(
        self,
        command: str = "powershell.exe -NoLogo",
        cwd: Optional[str] = None,
        cols: int = 100,
        rows: int = 28,
        minimized: bool = False,
    ) -> ConPTYSession:
        target_cwd = str(Path(cwd or _ROOT_DIR).resolve()) if os.path.exists(cwd or str(_ROOT_DIR)) else os.getcwd()
        sid = uuid.uuid4().hex[:8]
        sess = ConPTYSession(sid, command, target_cwd)
        with self._lock:
            self._sessions[sid] = sess

        sess.emit_card(minimized=minimized)

        def _pump():
            try:
                import sys as _sys
                from winpty import PtyProcess  # type: ignore
                spawn_cmd = command
                if spawn_cmd.startswith("python "):
                    spawn_cmd = f'"{_sys.executable}" ' + spawn_cmd[7:]
                pty = PtyProcess.spawn(spawn_cmd, cwd=target_cwd, dimensions=(rows, cols))
                sess._pty = pty
                while not sess._stop.is_set():
                    try:
                        chunk = pty.read(4096)
                        if chunk:
                            sess.append_output(chunk)
                        elif not pty.isalive():
                            break
                    except EOFError:
                        break
                    except Exception:
                        break
                sess.status = "done" if (getattr(pty, "exitstatus", 0) or 0) == 0 else "exited"
            except Exception:
                # Fallback subprocess pipe if ConPTY fails in constrained environment
                try:
                    proc = subprocess.Popen(
                        command,
                        shell=True,
                        cwd=target_cwd,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                    )
                    sess._proc = proc
                    assert proc.stdout is not None
                    for line in proc.stdout:
                        if sess._stop.is_set():
                            break
                        sess.append_output(line.rstrip("\n") + "\r\n")
                    rc = proc.wait()
                    sess.status = "done" if rc == 0 else f"exit:{rc}"
                except Exception as exc:
                    sess.append_output(f"\r\n[ConPTY error] {exc}\r\n")
                    sess.status = "error"
            finally:
                sess.emit_card(minimized=False)
                try:
                    from Brain.context_graph import get_context_graph
                    ec = 0 if sess.status == "done" else 1
                    get_context_graph().register_terminal_run(
                        sess.command, cwd=sess.cwd, stdout=sess.buffer[-2000:], stderr=sess.buffer[-1500:] if ec else "", exit_code=ec, card_id=sess.card_id
                    )
                except Exception:
                    pass
                try:
                    from Brain.hud_events import get_hud_bus
                    get_hud_bus().set_ticker(f"[ConPTY #{sid}] {sess.command[:36]} -> {sess.status}")
                except Exception:
                    pass

        t = threading.Thread(target=_pump, daemon=True, name=f"beo-conpty-{sid}")
        sess._thread = t
        t.start()
        return sess

    def get_session(self, session_id: str) -> Optional[ConPTYSession]:
        with self._lock:
            return self._sessions.get(session_id)

    def list_sessions(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                {
                    "session_id": s.session_id,
                    "card_id": s.card_id,
                    "command": s.command,
                    "cwd": s.cwd,
                    "status": s.status,
                }
                for s in self._sessions.values()
            ]

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for s in self._sessions.values() if s.status == "running")

    def kill_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
        for s in sessions:
            s.kill()


_conpty_mgr: Optional[ConPTYManager] = None
_conpty_lock = threading.Lock()


def get_conpty_manager() -> ConPTYManager:
    global _conpty_mgr
    with _conpty_lock:
        if _conpty_mgr is None:
            _conpty_mgr = ConPTYManager()
        return _conpty_mgr
