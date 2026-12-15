"""
Universal Session Entity Graph & Active Context Stack for Beo (Prompt: Stateless Fix).

Maintains unified session state across ALL domains (`email`, `chat`, `folder_scan`,
`terminal`, `camera_ar`, `viewer_3d`, `image_viewer`, `outreach`, `calendar`, `os_app`):
1. Active Focus Stack ordered by recency & user interaction.
2. Universal Typed Entity Registry (`thread`, `message`, `contact`, `attachment`, `image`,
   `document`, `link`, `directory`, `file`, `error_trace`, `command`, `ar_object`,
   `model_3d`, `ui_element`, `screen_crop`, `event`, `watcher`).
3. Rolling 15-turn dialogue & tool-execution history.
4. Live foreground Windows OS desktop application state (`GetForegroundWindow` + UIA).
"""

from __future__ import annotations

import ctypes
import os
import re
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
_EXT_IMAGE = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg")
_EXT_DOC = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".md", ".csv")


def _infer_attachment_kind(filename: str = "", mime_type: str = "") -> str:
    low_f = (filename or "").lower().strip()
    low_m = (mime_type or "").lower().strip()
    if low_m.startswith("image/") or low_f.endswith(_EXT_IMAGE):
        return "image"
    if low_m == "application/pdf" or low_f.endswith(_EXT_DOC):
        return "document"
    return "attachment"


@dataclass
class TypedEntity:
    entity_id: str
    kind: str
    label: str
    domain: str
    parent_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "kind": self.kind,
            "label": self.label,
            "domain": self.domain,
            "parent_id": self.parent_id,
            "metadata": dict(self.metadata),
            "timestamp": self.timestamp,
        }


@dataclass
class ActiveFocusEntry:
    widget_id: str
    widget_type: str
    domain: str
    title: str
    entity_ids: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "widget_id": self.widget_id,
            "widget_type": self.widget_type,
            "domain": self.domain,
            "title": self.title,
            "entity_ids": list(self.entity_ids),
            "metadata": dict(self.metadata),
            "timestamp": self.timestamp,
        }


class SessionContextGraph:
    """Thread-safe unified entity registry, focus stack, 15-turn history, and OS inspector."""

    def __init__(self, max_turns: int = 15, max_entities: int = 400) -> None:
        self._lock = threading.RLock()
        self._max_turns = max(1, int(max_turns))
        self._max_entities = max(50, int(max_entities))
        self._entities: Dict[str, TypedEntity] = {}
        self._entity_order: deque[str] = deque()
        self._focus_stack: List[ActiveFocusEntry] = []
        self._dialogue: deque[Dict[str, Any]] = deque(maxlen=self._max_turns)
        self._os_inspector_override: Optional[Callable[[], Dict[str, Any]]] = None

    def clear(self) -> None:
        with self._lock:
            self._entities.clear()
            self._entity_order.clear()
            self._focus_stack.clear()
            self._dialogue.clear()

    def set_os_inspector(self, fn: Optional[Callable[[], Dict[str, Any]]]) -> None:
        with self._lock:
            self._os_inspector_override = fn

    # ── Focus Stack Management ───────────────────────────────────────────

    def push_focus(
        self,
        widget_id: str,
        widget_type: str,
        domain: str,
        title: str = "",
        entity_ids: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ActiveFocusEntry:
        wid = str(widget_id or f"{widget_type}_{uuid.uuid4().hex[:6]}")
        entry = ActiveFocusEntry(
            widget_id=wid,
            widget_type=str(widget_type),
            domain=str(domain),
            title=str(title or widget_type),
            entity_ids=list(entity_ids or []),
            metadata=dict(metadata or {}),
            timestamp=time.time(),
        )
        with self._lock:
            self._focus_stack = [f for f in self._focus_stack if f.widget_id != wid]
            self._focus_stack.append(entry)
        return entry

    def touch_focus(self, widget_id: str) -> Optional[ActiveFocusEntry]:
        with self._lock:
            for idx, f in enumerate(self._focus_stack):
                if f.widget_id == widget_id:
                    item = self._focus_stack.pop(idx)
                    item.timestamp = time.time()
                    self._focus_stack.append(item)
                    return item
        return None

    def remove_focus(self, widget_id: str) -> None:
        with self._lock:
            self._focus_stack = [f for f in self._focus_stack if f.widget_id != widget_id]

    def get_active_focus(self) -> Optional[ActiveFocusEntry]:
        with self._lock:
            return self._focus_stack[-1] if self._focus_stack else None

    def get_focus_stack(self) -> List[ActiveFocusEntry]:
        with self._lock:
            return list(reversed(self._focus_stack))

    # ── Universal Typed Entity Registry ──────────────────────────────────

    def register_entity(
        self,
        kind: str,
        label: str,
        domain: str,
        parent_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        entity_id: Optional[str] = None,
    ) -> str:
        eid = entity_id or f"{kind}_{uuid.uuid4().hex[:8]}"
        ent = TypedEntity(
            entity_id=eid,
            kind=str(kind),
            label=str(label or eid),
            domain=str(domain),
            parent_id=parent_id,
            metadata=dict(metadata or {}),
            timestamp=time.time(),
        )
        with self._lock:
            if eid not in self._entities:
                self._entity_order.append(eid)
            self._entities[eid] = ent
            while len(self._entity_order) > self._max_entities:
                old_id = self._entity_order.popleft()
                self._entities.pop(old_id, None)
        return eid

    def get_entity(self, entity_id: str) -> Optional[TypedEntity]:
        with self._lock:
            return self._entities.get(entity_id)

    def children_of(self, parent_id: str, kind: Optional[str] = None) -> List[TypedEntity]:
        with self._lock:
            out = [
                e for e in self._entities.values()
                if e.parent_id == parent_id and (kind is None or e.kind == kind)
            ]
            out.sort(key=lambda e: e.timestamp, reverse=True)
            return out

    def recent_entities(
        self,
        limit: int = 40,
        kind: Optional[str] = None,
        domain: Optional[str] = None,
    ) -> List[TypedEntity]:
        with self._lock:
            items = list(self._entities.values())
        items.sort(key=lambda e: e.timestamp, reverse=True)
        out: List[TypedEntity] = []
        for e in items:
            if kind and e.kind != kind:
                continue
            if domain and e.domain != domain:
                continue
            out.append(e)
            if len(out) >= limit:
                break
        return out

    # ── Rolling 15-Turn Dialogue & Tool Execution History ────────────────

    def record_dialogue(
        self,
        user_text: str,
        assistant_text: str,
        tool_name: Optional[str] = None,
        entity_ids: Optional[List[str]] = None,
    ) -> None:
        with self._lock:
            self._dialogue.append(
                {
                    "user": str(user_text or ""),
                    "assistant": str(assistant_text or ""),
                    "tool": tool_name,
                    "entity_ids": list(entity_ids or []),
                    "timestamp": time.time(),
                }
            )

    def get_dialogue_history(self, limit_turns: int = 15) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._dialogue)[-max(1, int(limit_turns)) :]

    # ── Live Foreground Windows Desktop App Inspection ───────────────────

    def inspect_foreground_os(self) -> Dict[str, Any]:
        """Inspect active Windows app window title, process, and optional UIA focused/error text."""
        with self._lock:
            override = self._os_inspector_override
        if override is not None:
            try:
                return dict(override() or {})
            except Exception:
                return {}

        if os.name != "nt":
            return {}

        title = ""
        proc_name = ""
        hwnd = 0
        try:
            user32 = ctypes.windll.user32
            hwnd = int(user32.GetForegroundWindow() or 0)
            if hwnd:
                length = int(user32.GetWindowTextLengthW(hwnd) or 0)
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    title = buf.value.strip()
                pid = ctypes.c_ulong(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value:
                    import psutil
                    proc_name = psutil.Process(int(pid.value)).name()
        except Exception:
            pass

        # Ignore Beo's own HUD browser window as an "external" foreground app if titled BEO
        is_self_hud = "beo // rose spatial hud" in title.lower()
        selected_text = ""
        focused_name = ""
        links: List[str] = []
        if hwnd and not is_self_hud:
            try:
                import uiautomation as auto  # type: ignore
                ctrl = auto.GetFocusedControl()
                if ctrl:
                    focused_name = str(getattr(ctrl, "Name", "") or "")[:240]
                    try:
                        tp = ctrl.GetTextPattern()
                        if tp:
                            sel = tp.GetSelection()
                            if sel:
                                selected_text = " ".join(r.GetText(400) for r in sel if r)[:600]
                    except Exception:
                        pass
                    blob = f"{title} {focused_name} {selected_text}"
                    links = _URL_RE.findall(blob)[:5]
            except Exception:
                pass

        return {
            "hwnd": hwnd,
            "title": title,
            "process": proc_name,
            "is_self_hud": is_self_hud,
            "focused_name": focused_name,
            "selected_text": selected_text,
            "links": links,
        }

    # ── Domain Entity Registration Helpers ───────────────────────────────

    def register_email_batch(self, emails: List[Dict[str, Any]], card_id: str = "inbox_triage") -> List[str]:
        all_ids: List[str] = []
        for idx, em in enumerate(emails or []):
            if not isinstance(em, dict):
                continue
            sender = str(em.get("from") or em.get("sender") or "Unknown").strip()
            subject = str(em.get("subject") or "(no subject)").strip()
            snippet = str(em.get("snippet") or em.get("body") or "").strip()
            mid = str(em.get("id") or f"msg_{idx}_{uuid.uuid4().hex[:5]}")
            tid = self.register_entity(
                kind="thread",
                label=subject,
                domain="email",
                entity_id=f"email_{mid}",
                metadata={"id": mid, "from": sender, "subject": subject, "snippet": snippet[:400], "rank": idx + 1},
            )
            all_ids.append(tid)

            sender_clean = sender.split("<")[0].strip() or sender
            cid = self.register_entity(
                kind="contact",
                label=sender_clean,
                domain="email",
                parent_id=tid,
                metadata={"raw_from": sender, "email": sender},
            )
            all_ids.append(cid)

            for a_idx, att in enumerate(em.get("attachments") or []):
                if not isinstance(att, dict):
                    continue
                fname = str(att.get("filename") or att.get("name") or f"attachment_{a_idx + 1}")
                mime = str(att.get("mimeType") or att.get("mime_type") or "")
                akind = _infer_attachment_kind(fname, mime)
                aid = self.register_entity(
                    kind=akind,
                    label=fname,
                    domain="email",
                    parent_id=tid,
                    metadata={
                        "filename": fname,
                        "mime_type": mime,
                        "url": str(att.get("url") or ""),
                        "data_b64": str(att.get("data_b64") or att.get("data") or ""),
                        "message_id": mid,
                        "sender": sender_clean,
                        "subject": subject,
                    },
                )
                all_ids.append(aid)

            # Inline photo/link mentions in snippet or body
            body_text = str(em.get("body") or snippet)
            for u in _URL_RE.findall(body_text)[:5]:
                ukind = "image" if u.lower().split("?")[0].endswith(_EXT_IMAGE) else "link"
                lid = self.register_entity(
                    kind=ukind,
                    label=u.split("/")[-1] or u,
                    domain="email",
                    parent_id=tid,
                    metadata={"url": u, "message_id": mid, "sender": sender_clean, "subject": subject},
                )
                all_ids.append(lid)

        if all_ids:
            self.push_focus(
                widget_id=card_id,
                widget_type="email",
                domain="email",
                title="Inbox Triage",
                entity_ids=all_ids,
            )
        return all_ids

    def register_chat_batch(
        self,
        contact: str,
        messages: List[Dict[str, Any]],
        domain: str = "whatsapp",
        card_id: Optional[str] = None,
    ) -> List[str]:
        all_ids: List[str] = []
        cid = self.register_entity(kind="contact", label=contact, domain=domain, metadata={"contact": contact})
        all_ids.append(cid)
        for idx, msg in enumerate(messages or []):
            if not isinstance(msg, dict):
                continue
            txt = str(msg.get("text") or msg.get("body") or "").strip()
            mid = self.register_entity(
                kind="message",
                label=txt[:80] or f"message_{idx + 1}",
                domain=domain,
                parent_id=cid,
                metadata=dict(msg),
            )
            all_ids.append(mid)
            for att in msg.get("attachments") or []:
                if not isinstance(att, dict):
                    continue
                fname = str(att.get("filename") or att.get("name") or "media")
                mime = str(att.get("mime_type") or att.get("mimeType") or "")
                aid = self.register_entity(
                    kind=_infer_attachment_kind(fname, mime),
                    label=fname,
                    domain=domain,
                    parent_id=mid,
                    metadata={"filename": fname, "mime_type": mime, **att, "contact": contact},
                )
                all_ids.append(aid)
        self.push_focus(
            widget_id=card_id or f"chat_{contact.lower()}",
            widget_type="chat",
            domain=domain,
            title=f"{domain.title()} · {contact}",
            entity_ids=all_ids,
        )
        return all_ids

    def register_folder_scan(
        self,
        root_path: str,
        top_folders: List[Dict[str, Any]],
        card_id: Optional[str] = None,
    ) -> List[str]:
        all_ids: List[str] = []
        parent_id = self.register_entity(
            kind="directory",
            label=os.path.basename(root_path.rstrip("\\/")) or root_path,
            domain="folder_scan",
            metadata={"path": root_path, "rank": 0},
        )
        all_ids.append(parent_id)
        for idx, f in enumerate(top_folders or [], 1):
            name = str(f.get("name") or "")
            full_path = str(f.get("path") or os.path.join(root_path, name))
            did = self.register_entity(
                kind="directory",
                label=name or full_path,
                domain="folder_scan",
                parent_id=parent_id,
                metadata={
                    "path": full_path,
                    "name": name,
                    "bytes": int(f.get("bytes") or 0),
                    "human": str(f.get("human") or ""),
                    "rank": idx,
                },
            )
            all_ids.append(did)
        self.push_focus(
            widget_id=card_id or f"folder_scan_{abs(hash(root_path)) % 10000}",
            widget_type="folder_scan",
            domain="folder_scan",
            title=f"Folders · {os.path.basename(root_path) or root_path}",
            entity_ids=all_ids,
            metadata={"root_path": root_path},
        )
        return all_ids

    def register_terminal_run(
        self,
        command: str,
        cwd: str = ".",
        stdout: str = "",
        stderr: str = "",
        exit_code: int = 0,
        card_id: Optional[str] = None,
    ) -> List[str]:
        all_ids: List[str] = []
        cmd_id = self.register_entity(
            kind="command",
            label=command,
            domain="terminal",
            metadata={"command": command, "cwd": cwd, "exit_code": exit_code, "stdout": stdout[-1500:]},
        )
        all_ids.append(cmd_id)

        combined_err = (stderr or "").strip()
        if not combined_err and (exit_code != 0 or any(k in stdout.lower() for k in ("traceback", "error:", "exception", "failed"))):
            combined_err = stdout.strip()
        if combined_err:
            err_id = self.register_entity(
                kind="error_trace",
                label=combined_err.splitlines()[-1][:100],
                domain="terminal",
                parent_id=cmd_id,
                metadata={"command": command, "cwd": cwd, "stderr": combined_err[-2000:], "exit_code": exit_code},
            )
            all_ids.append(err_id)

        self.push_focus(
            widget_id=card_id or f"terminal_{uuid.uuid4().hex[:6]}",
            widget_type="terminal",
            domain="terminal",
            title=f"ConPTY · {command[:32]}",
            entity_ids=all_ids,
            metadata={"command": command, "cwd": cwd, "exit_code": exit_code},
        )
        return all_ids

    def register_vision_ar(
        self,
        targets: List[str],
        boxes: Optional[List[Dict[str, Any]]] = None,
        camera_live: bool = True,
    ) -> List[str]:
        all_ids: List[str] = []
        for idx, tgt in enumerate(targets or []):
            box_meta = (boxes or [None])[idx] if idx < len(boxes or []) else None
            aid = self.register_entity(
                kind="ar_object",
                label=str(tgt),
                domain="camera_ar",
                metadata={"label": str(tgt), "box": box_meta, "camera_live": camera_live},
            )
            all_ids.append(aid)
        if camera_live:
            self.push_focus(
                widget_id="camera_ar_feed",
                widget_type="camera_ar",
                domain="camera_ar",
                title="Camera AR Grounding",
                entity_ids=all_ids,
                metadata={"targets": list(targets or [])},
            )
        else:
            self.remove_focus("camera_ar_feed")
        return all_ids

    def register_3d_viewer(
        self,
        card_id: str = "webgl_viewer",
        preset: str = "torus_knot",
        wireframe: bool = False,
        model_url: str = "",
    ) -> str:
        eid = self.register_entity(
            kind="model_3d",
            label=model_url or preset,
            domain="viewer_3d",
            entity_id=f"model3d_{card_id}",
            metadata={"card_id": card_id, "preset": preset, "wireframe": wireframe, "model_url": model_url},
        )
        self.push_focus(
            widget_id=card_id,
            widget_type="viewer_3d",
            domain="viewer_3d",
            title="3D_VIEW // MODEL",
            entity_ids=[eid],
            metadata={"card_id": card_id, "preset": preset, "wireframe": wireframe},
        )
        return eid

    def register_media_view(
        self,
        card_id: str,
        title: str,
        media_url: str = "",
        mime_type: str = "",
        source_entity_id: Optional[str] = None,
        data_b64: str = "",
    ) -> str:
        eid = self.register_entity(
            kind=_infer_attachment_kind(title, mime_type),
            label=title,
            domain="image_viewer",
            parent_id=source_entity_id,
            metadata={"url": media_url, "mime_type": mime_type, "data_b64": data_b64, "card_id": card_id},
        )
        self.push_focus(
            widget_id=card_id,
            widget_type="image_viewer",
            domain="image_viewer",
            title=f"MEDIA // {title}",
            entity_ids=[eid],
        )
        return eid

    def register_calendar_events(self, events: List[Dict[str, Any]]) -> List[str]:
        all_ids: List[str] = []
        for idx, ev in enumerate(events or []):
            if not isinstance(ev, dict):
                continue
            title = str(ev.get("title") or ev.get("summary") or f"Event {idx + 1}")
            eid = self.register_entity(
                kind="event",
                label=title,
                domain="calendar",
                metadata=dict(ev),
            )
            all_ids.append(eid)
        if all_ids:
            self.push_focus("calendar_today", "glance", "calendar", "Calendar Events", entity_ids=all_ids)
        return all_ids


_context_graph: Optional[SessionContextGraph] = None
_cg_lock = threading.Lock()


def get_context_graph() -> SessionContextGraph:
    global _context_graph
    with _cg_lock:
        if _context_graph is None:
            _context_graph = SessionContextGraph()
        return _context_graph
