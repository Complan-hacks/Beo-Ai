"""
SQLite-Backed Background Watch & Natural-Language Trigger Engine for Beo (Prompt 9).

Supports:
- "Watch folder <path> for new files" -> detects created files, chimes, spawns GlanceCard.
- "Tell me when <process> finishes" -> watches active process by name/PID, chimes & spawns GlanceCard.
- Natural-language recurring weekday/daily schedules ("Every weekday at 8 AM summarize my calendar")
  routed cleanly into `scheduler_jobs` / `watch_routines` in SQLite WAL.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

_ROOT_DIR = Path(__file__).resolve().parent.parent
_DEFAULT_DB_PATH = str(_ROOT_DIR / "DATA" / "beo_memory.db")


class WatchEngine:
    """Thread-safe SQLite watcher & cron routine manager."""

    def __init__(
        self,
        db_path: Optional[str] = None,
        on_trigger_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        self.db_path = db_path or os.getenv("BEO_MEMORY_DB", _DEFAULT_DB_PATH)
        self._on_trigger_cb = on_trigger_cb
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
            self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS watch_routines (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,           -- folder | process | cron_weekday
                    target TEXT NOT NULL,
                    action_text TEXT DEFAULT '',
                    state_json TEXT DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'active',  -- active | triggered | cancelled
                    created_at TEXT NOT NULL,
                    triggered_at TEXT DEFAULT ''
                );
                """
            )
            self._conn.commit()

    def watch_folder(self, folder_path: str, existing_files: Optional[List[str]] = None) -> int:
        p = Path(os.path.expandvars(os.path.expanduser(folder_path.strip().strip("\"'")))).resolve()
        if existing_files is not None:
            snapshot = sorted(existing_files)
        elif p.exists() and p.is_dir():
            snapshot = sorted(e.name for e in os.scandir(p))
        else:
            snapshot = []
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO watch_routines (kind, target, action_text, state_json, status, created_at)
                VALUES ('folder', ?, 'Notify on new files', ?, 'active', ?)
                """,
                (str(p), json.dumps({"files": snapshot}), now),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def watch_process(self, process_hint: str) -> int:
        hint = (process_hint or "").strip()
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO watch_routines (kind, target, action_text, state_json, status, created_at)
                VALUES ('process', ?, 'Notify on completion', ?, 'active', ?)
                """,
                (hint, json.dumps({"was_running": False}), now),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    @staticmethod
    def _is_process_running(hint: str) -> bool:
        try:
            import psutil
            low = hint.lower()
            for proc in psutil.process_iter(["pid", "name", "cmdline"]):
                info = proc.info
                if str(info.get("pid", "")) == low:
                    return True
                name = str(info.get("name") or "").lower()
                cmdline = " ".join(info.get("cmdline") or []).lower()
                if low in name or (len(low) >= 4 and low in cmdline):
                    return True
        except Exception:
            pass
        return False

    def _emit_trigger(self, watch_id: int, title: str, detail: str) -> None:
        payload = {"id": watch_id, "title": title, "detail": detail}
        if self._on_trigger_cb:
            try:
                self._on_trigger_cb(payload)
            except Exception:
                pass
        try:
            from SpeechToText.voice_pipeline import emit_endpoint_chime
            emit_endpoint_chime()
        except Exception:
            pass
        try:
            from Brain.hud_events import get_hud_bus
            get_hud_bus().upsert_card(
                card_type="glance",
                card_id=f"watch_{watch_id}",
                title=title,
                payload={
                    "header": {"title": title, "subtitle": datetime.now().strftime("%I:%M %p")},
                    "badge_row": [{"label": "Watch Triggered", "tone": "emerald"}],
                    "bullet_list": [detail],
                },
            )
            get_hud_bus().set_ticker(f"[Watch #{watch_id}] {detail[:72]}")
        except Exception:
            pass

    def poll_once(
        self,
        folder_list_fn: Optional[Callable[[str], List[str]]] = None,
        process_check_fn: Optional[Callable[[str], bool]] = None,
    ) -> List[Dict[str, Any]]:
        """Evaluate active watches once; returns list of triggered notifications."""
        triggered: List[Dict[str, Any]] = []
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            rows = self._conn.execute("SELECT * FROM watch_routines WHERE status = 'active'").fetchall()

        for row in rows:
            wid = int(row["id"])
            kind = row["kind"]
            target = row["target"]
            try:
                st = json.loads(row["state_json"] or "{}")
            except Exception:
                st = {}

            if kind == "folder":
                if folder_list_fn:
                    current = sorted(folder_list_fn(target))
                elif os.path.isdir(target):
                    current = sorted(e.name for e in os.scandir(target))
                else:
                    continue
                prev = set(st.get("files") or [])
                added = [f for f in current if f not in prev]
                if added:
                    with self._lock:
                        self._conn.execute(
                            "UPDATE watch_routines SET state_json = ?, triggered_at = ? WHERE id = ?",
                            (json.dumps({"files": current}), now, wid),
                        )
                        self._conn.commit()
                    detail = f"New file(s) in {Path(target).name}: {', '.join(added[:5])}"
                    self._emit_trigger(wid, "Folder Watch Update", detail)
                    triggered.append({"id": wid, "kind": "folder", "added": added, "detail": detail})

            elif kind == "process":
                running = (process_check_fn or self._is_process_running)(target)
                was_running = bool(st.get("was_running"))
                if running and not was_running:
                    with self._lock:
                        self._conn.execute(
                            "UPDATE watch_routines SET state_json = ? WHERE id = ?",
                            (json.dumps({"was_running": True}), wid),
                        )
                        self._conn.commit()
                elif not running and was_running:
                    with self._lock:
                        self._conn.execute(
                            "UPDATE watch_routines SET status = 'triggered', triggered_at = ? WHERE id = ?",
                            (now, wid),
                        )
                        self._conn.commit()
                    detail = f"Process '{target}' finished."
                    self._emit_trigger(wid, "Build / Process Finished", detail)
                    triggered.append({"id": wid, "kind": "process", "target": target, "detail": detail})

        return triggered

    def list_watches(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM watch_routines ORDER BY id DESC LIMIT 20").fetchall()
            return [dict(r) for r in rows]

    def parse_and_schedule(self, text: str) -> Optional[Dict[str, Any]]:
        low = re.sub(r"^(?:hey\s+)?(?:beo|buddha|jarvis)[,\s]+", "", (text or "").strip().lower()).strip()

        m_fld = re.match(r"^watch\s+(?:folder\s+|directory\s+)?(.+?)(?:\s+for\s+new\s+files)?$", low)
        if m_fld and ("watch" in low and ("folder" in low or "\\" in m_fld.group(1) or "/" in m_fld.group(1) or "new file" in low)):
            target = m_fld.group(1).strip()
            wid = self.watch_folder(target)
            return {"status": "success", "intent": "WATCH_FOLDER", "watch_id": wid, "response": f"Watching folder {target} for new files."}

        m_proc = re.match(r"^(?:tell|notify)\s+me\s+when\s+(?:this\s+|the\s+)?(.+?)\s+(?:finishes|completes|is\s+done|exits)$", low)
        if m_proc:
            proc_hint = m_proc.group(1).strip()
            wid = self.watch_process(proc_hint)
            return {"status": "success", "intent": "WATCH_PROCESS", "watch_id": wid, "response": f"Watching '{proc_hint}' and will chime when it finishes."}

        # "every weekday at 8 am summarize my calendar"
        m_wd = re.match(r"^every\s+weekday\s+at\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)\s+(.+)$", low)
        if m_wd:
            time_raw, task_txt = m_wd.group(1).strip(), m_wd.group(2).strip()
            from Brain.scheduler import _parse_hhmm, get_scheduler
            hr, mn = _parse_hhmm(time_raw)
            now = datetime.now()
            candidate = now.replace(hour=hr, minute=mn, second=0, microsecond=0)
            while candidate <= now or candidate.weekday() >= 5:
                candidate += timedelta(days=1)
            sched = get_scheduler()
            with sched._lock:
                cur = sched._conn.execute(
                    """
                    INSERT INTO scheduler_jobs (title, kind, cron_expr, interval_minutes, next_run_at, enabled, created_at)
                    VALUES (?, 'cron', ?, 0, ?, 1, ?)
                    """,
                    (task_txt, f"weekdays;time={hr:02d}:{mn:02d}", candidate.isoformat(timespec="seconds"), now.isoformat(timespec="seconds")),
                )
                sched._conn.commit()
                jid = int(cur.lastrowid)
            return {
                "status": "success",
                "intent": "WATCH_WEEKDAY_CRON",
                "job_id": jid,
                "response": f"Scheduled '{task_txt}' every weekday at {hr:02d}:{mn:02d}.",
            }
        return None

    def start(self, interval: float = 4.0) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def _loop():
            while not self._stop.is_set():
                try:
                    self.poll_once()
                except Exception:
                    pass
                self._stop.wait(interval)

        self._thread = threading.Thread(target=_loop, daemon=True, name="beo-watch-engine")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def close(self) -> None:
        self.stop()
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


_watch_engine: Optional[WatchEngine] = None
_watch_lock = threading.Lock()


def get_watch_engine() -> WatchEngine:
    global _watch_engine
    with _watch_lock:
        if _watch_engine is None:
            _watch_engine = WatchEngine()
        return _watch_engine
