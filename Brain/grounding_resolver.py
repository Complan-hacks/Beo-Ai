"""
Universal Pre-Router Grounding, Coreference Resolver & Web-Search Quarantine for Beo.

Runs BEFORE tool selection on every user utterance:
1. Detects deictic / anaphoric references ("it", "that", "this", "him", "her", "the first one",
   "the biggest one", "that photo", "that link", "this error", "again", "next to it").
2. Resolves references strictly in priority order against `SessionContextGraph`:
   - Priority 1: Active/focused HUD widget & its child entities
   - Priority 2: Recent conversation entities (last 15 turns)
   - Priority 3: Foreground Windows desktop app (`GetForegroundWindow` + UIA)
3. Quarantine: blocks blind Google/web/image search whenever referential ties exist OR the user
   did not explicitly request a web search (`"google ..."`, `"search online ..."`, `"look up on the web"`).
4. Zero-Guessing Fallback: returns a natural 1-sentence contextual clarification when a
   referential command has no matching entity anywhere in session, widgets, or active OS app.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from Brain.context_graph import SessionContextGraph, TypedEntity, get_context_graph


# Explicit web search gate patterns
_EXPLICIT_WEB_RE = re.compile(
    r"^(?:hey\s+beo[,\s]+|beo[,\s]+)?(?:please\s+)?"
    r"(?:google(?:\s+search)?|search\s+(?:online|the\s+web|the\s+internet|duckduckgo|bing|google)|look\s+(?:it\s+)?up\s+(?:online|on\s+the\s+web)|browse\s+web\s+for)\b",
    re.I,
)

# Deictic & anaphoric markers
_DEICTIC_WORDS_RE = re.compile(
    r"\b(?:it|that|this|those|them|him|her|there|its|again|wireframe|zoom\s+in|zoom\s+out|"
    r"the\s+(?:first|second|third|last|biggest|largest|smallest|top|other|same|previous)\s+one|"
    r"(?:that|this|the)\s+(?:photo|pic|picture|image|screenshot|snap|attachment|pdf|file|doc|document|link|url|folder|directory|error|bug|traceback|output|model|object|sender|email|message|thread))\b",
    re.I,
)

_ORDINAL_MAP = {
    "first": 0, "1st": 0, "top": 0, "biggest": 0, "largest": 0,
    "second": 1, "2nd": 1,
    "third": 2, "3rd": 2,
    "last": -1, "smallest": -1,
}


@dataclass
class GroundingResult:
    raw_text: str
    is_referential: bool
    explicit_web_search: bool
    references_found: List[str] = field(default_factory=list)
    resolved_bindings: List[Dict[str, Any]] = field(default_factory=list)
    suggested_tool: Optional[str] = None
    suggested_params: Dict[str, Any] = field(default_factory=dict)
    unresolved_clarification: Optional[str] = None
    grounded_context_xml: str = ""


def _pick_requested_kind(low: str) -> Tuple[Optional[str], str]:
    """Return (kind_filter, noun_label) requested by phrase."""
    if re.search(r"\b(?:photo|pic|picture|image|snapshot)\b", low):
        return ("image", "photo")
    if re.search(r"\b(?:pdf|doc|document|file|attachment)\b", low):
        return ("document", "attachment")
    if re.search(r"\b(?:link|url)\b", low):
        return ("link", "link")
    if re.search(r"\b(?:error|bug|traceback|exception|failure)\b", low):
        return ("error_trace", "error")
    if re.search(r"\b(?:folder|directory|biggest\s+one|largest\s+one|smallest\s+one)\b", low):
        return ("directory", "folder")
    if re.search(r"\b(?:him|her|them|sender)\b", low):
        return ("contact", "recipient")
    return (None, "item")


def _extract_ordinal_index(low: str) -> Optional[int]:
    for word, idx in _ORDINAL_MAP.items():
        if re.search(rf"\b(?:the\s+)?{re.escape(word)}(?:\s+one)?\b", low):
            return idx
    return None


def _entity_matches_kind(ent: TypedEntity, req_kind: Optional[str]) -> bool:
    if not req_kind:
        return True
    if req_kind == "image":
        return ent.kind == "image" or (ent.kind == "attachment" and any(ext in ent.label.lower() for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif")))
    if req_kind == "document":
        return ent.kind in ("document", "attachment", "file")
    return ent.kind == req_kind


_DUMMY_IT_RE = re.compile(
    r"\b(?:what\s+time\s+is\s+it|what\s+day\s+is\s+it|is\s+it\s+(?:raining|sunny|hot|cold|going\s+to\s+rain))\b",
    re.I,
)

def resolve_grounding(
    user_input: str,
    graph: Optional[SessionContextGraph] = None,
) -> GroundingResult:
    """
    Universal pre-router grounding & coreference resolution over `SessionContextGraph`.
    """
    cg = graph or get_context_graph()
    raw = (user_input or "").strip()
    low = raw.lower()

    explicit_web = bool(_EXPLICIT_WEB_RE.search(low))
    if _DUMMY_IT_RE.search(low):
        refs = []
    else:
        refs = list(dict.fromkeys(m.group(0).strip() for m in _DEICTIC_WORDS_RE.finditer(low)))
    if not refs and re.match(r"^(?:reply|respond)\b", low) and not any(ch in low for ch in ("whatsapp", "discord")):
        refs.append("reply")
    is_ref = bool(refs)

    req_kind, noun_label = _pick_requested_kind(low)
    ord_idx = _extract_ordinal_index(low)

    active_focus = cg.get_active_focus()
    focus_stack = cg.get_focus_stack()
    os_state = cg.inspect_foreground_os()

    resolved_bindings: List[Dict[str, Any]] = []
    suggested_tool: Optional[str] = None
    suggested_params: Dict[str, Any] = {}
    unresolved_clarification: Optional[str] = None

    def _add_binding(ref_label: str, ent: TypedEntity, source: str) -> None:
        resolved_bindings.append(
            {
                "ref": ref_label,
                "entity_id": ent.entity_id,
                "kind": ent.kind,
                "label": ent.label,
                "domain": ent.domain,
                "source": source,
                "metadata": dict(ent.metadata),
            }
        )

    # ── Priority 1: Active / Focused HUD Widget & child entities ─────────
    focus_entities: List[TypedEntity] = []
    for focus in focus_stack:
        ents = [cg.get_entity(eid) for eid in focus.entity_ids]
        ents = [e for e in ents if e is not None]
        if ents:
            focus_entities.extend(ents)
            if focus == active_focus:
                # Prefer active focus entities first
                break

    if not focus_entities:
        focus_entities = cg.recent_entities(limit=25)

    # Check domain-specific referential resolution cleanly
    if is_ref:
        # Case A: Active 3D Viewer mutations ("make it wireframe", "switch it to wireframe", "zoom in", "zoom out")
        if active_focus and active_focus.widget_type == "viewer_3d" and (
            "wireframe" in low or "solid" in low or "zoom" in low or "rotate" in low
        ):
            ent = next((e for e in focus_entities if e.kind == "model_3d"), None)
            if ent:
                _add_binding(refs[0], ent, "active_widget:viewer_3d")
                suggested_tool = "mutate_3d_viewer"
                suggested_params = {
                    "card_id": ent.metadata.get("card_id", active_focus.widget_id),
                    "wireframe": True if "wireframe" in low else (False if "solid" in low else ent.metadata.get("wireframe", False)),
                    "zoom": "in" if "zoom in" in low else ("out" if "zoom out" in low else None),
                }

        # Case B: Camera AR spatial neighbor follow-up ("what's next to it?", "what else is near it?")
        if not suggested_tool and active_focus and active_focus.widget_type == "camera_ar" and any(
            k in low for k in ("next to", "near it", "beside it", "around it", "left of it", "right of it")
        ):
            ent = next((e for e in focus_entities if e.kind == "ar_object"), None)
            if ent:
                _add_binding(refs[0], ent, "active_widget:camera_ar")
                suggested_tool = "vision_followup"
                suggested_params = {"target": ent.label, "question": raw}

        # Case C: Terminal / Command error fix or rerun ("fix that error", "run it again", "do it again")
        if not suggested_tool and (req_kind == "error_trace" or re.search(r"\b(?:fix|debug)\s+(?:that|this|the)\b", low) or re.search(r"\b(?:run|do)\s+(?:it|that)\s+again\b", low)):
            if re.search(r"\b(?:run|do)\s+(?:it|that)\s+again\b", low):
                cmd_ent = next((e for e in focus_entities if e.kind == "command"), None) or next(iter(cg.recent_entities(limit=5, kind="command")), None)
                if cmd_ent:
                    _add_binding("it", cmd_ent, "active_widget:terminal")
                    suggested_tool = "rerun_terminal"
                    suggested_params = {"command": cmd_ent.metadata.get("command", cmd_ent.label), "cwd": cmd_ent.metadata.get("cwd", ".")}
            else:
                err_ent = next((e for e in focus_entities if e.kind == "error_trace"), None) or next(iter(cg.recent_entities(limit=8, kind="error_trace")), None)
                if err_ent:
                    _add_binding(noun_label, err_ent, "active_widget:terminal")
                    suggested_tool = "fix_terminal_error"
                    suggested_params = {
                        "command": err_ent.metadata.get("command", ""),
                        "cwd": err_ent.metadata.get("cwd", "."),
                        "stderr": err_ent.metadata.get("stderr", err_ent.label),
                    }

        # Case D: Folder scan resolution ("open the biggest one", "what's inside it", "clean temp files inside it")
        if not suggested_tool and (
            req_kind == "directory"
            or ord_idx is not None
            or any(k in low for k in ("inside it", "in that folder", "clean temp", "temp files"))
        ):
            dirs = [e for e in focus_entities if e.kind == "directory" and int(e.metadata.get("rank", 999)) > 0]
            if not dirs:
                dirs = [e for e in focus_entities if e.kind == "directory"]
            if not dirs:
                dirs = [e for e in cg.recent_entities(limit=20, kind="directory") if int(e.metadata.get("rank", 999)) > 0]
            if not dirs:
                dirs = cg.recent_entities(limit=10, kind="directory")
            dirs.sort(key=lambda e: int(e.metadata.get("rank", 999)))
            if dirs:
                pick_idx = ord_idx if ord_idx is not None else 0
                if pick_idx == -1:
                    chosen_dir = dirs[-1]
                else:
                    chosen_dir = dirs[min(pick_idx, len(dirs) - 1)]
                _add_binding(refs[0] if refs else "folder", chosen_dir, "active_widget:folder_scan")
                d_path = chosen_dir.metadata.get("path", chosen_dir.label)
                if any(k in low for k in ("clean", "delete temp", "remove temp", "purge")):
                    suggested_tool = "cleanup_folder_temp"
                    suggested_params = {"path": d_path, "label": chosen_dir.label}
                elif any(k in low for k in ("inside", "contents", "files")):
                    suggested_tool = "inspect_folder"
                    suggested_params = {"path": d_path, "label": chosen_dir.label}
                else:
                    suggested_tool = "open_folder"
                    suggested_params = {"path": d_path, "label": chosen_dir.label}

        # Case E: Email / Chat attachment, photo, PDF, link ("open that photo", "show the image", "open that link", "the pdf")
        if not suggested_tool and req_kind in ("image", "document", "link"):
            # Strictly check active/recent email or chat entities first
            cand = next((e for e in focus_entities if _entity_matches_kind(e, req_kind)), None)
            if not cand:
                cand = next((e for e in cg.recent_entities(limit=30) if _entity_matches_kind(e, req_kind)), None)
            if cand:
                _add_binding(noun_label, cand, f"entity_graph:{cand.domain}")
                suggested_tool = "open_attachment"
                suggested_params = {
                    "entity_id": cand.entity_id,
                    "title": cand.label,
                    "url": cand.metadata.get("url", ""),
                    "mime_type": cand.metadata.get("mime_type", ""),
                    "data_b64": cand.metadata.get("data_b64", ""),
                    "sender": cand.metadata.get("sender", ""),
                    "domain": cand.domain,
                }

        # Case F: Reply to active sender / contact ("reply saying ...", "reply to him/her/them", "send it to him")
        if not suggested_tool and (
            re.match(r"^(?:reply|respond)(?:\s+to\s+(?:him|her|them|that|it|the\s+sender))?(?:\s+saying|\s*:|\s+with)?\s*(.+)$", low)
            or req_kind == "contact"
        ):
            contact_ent = next((e for e in focus_entities if e.kind == "contact"), None) or next(iter(cg.recent_entities(limit=10, kind="contact")), None)
            thread_ent = next((e for e in focus_entities if e.kind == "thread"), None)
            if contact_ent:
                _add_binding("sender", contact_ent, f"entity_graph:{contact_ent.domain}")
                m_rep = re.match(r"^(?:reply|respond)(?:\s+to\s+(?:him|her|them|that|it|the\s+sender))?(?:\s+(?:saying|with))?\s*(.+)$", raw, re.I)
                body_msg = m_rep.group(1).strip() if m_rep else ""
                if re.match(r"^(?:reply|respond)\b", low):
                    suggested_tool = "reply_active_sender"
                    suggested_params = {
                        "to": contact_ent.metadata.get("raw_from") or contact_ent.metadata.get("email") or contact_ent.label,
                        "contact": contact_ent.label,
                        "domain": contact_ent.domain,
                        "subject": f"Re: {thread_ent.label}" if thread_ent else "Re:",
                        "body": body_msg,
                    }

        # Case G: Priority 3 — Active External Windows App ("explain this error", "summarize this", "copy that link")
        if not suggested_tool and not resolved_bindings and os_state and not os_state.get("is_self_hud"):
            os_title = str(os_state.get("title") or "")
            os_proc = str(os_state.get("process") or "")
            os_blob = f"{os_title} {os_state.get('focused_name', '')} {os_state.get('selected_text', '')}".lower()
            has_os_match = bool(os_title or os_proc) and (
                (req_kind == "link" and bool(os_state.get("links")))
                or (req_kind == "error_trace" and ("error" in os_blob or "code" in os_proc.lower() or "powershell" in os_proc.lower() or "terminal" in os_proc.lower() or "python" in os_blob))
                or (req_kind in ("image", "document") and any(w in os_blob for w in (".png", ".jpg", ".pdf", "photos", "image", "viewer")))
                or bool(re.search(r"\b(?:summarize|explain|describe|read|copy)\s+(?:this|that|it)\b", low))
                or any(k in low for k in ("copy that link", "what does this", "what's on screen", "whats on screen"))
            )
            if has_os_match:
                os_eid = cg.register_entity(
                    kind="ui_element",
                    label=os_title or os_proc,
                    domain="os_app",
                    metadata=dict(os_state),
                )
                os_ent = cg.get_entity(os_eid)
                if os_ent:
                    _add_binding(refs[0], os_ent, f"foreground_os:{os_proc or 'windows'}")
                suggested_tool = "inspect_foreground_app"
                suggested_params = {
                    "question": raw,
                    "title": os_title,
                    "process": os_proc,
                    "focused_name": os_state.get("focused_name", ""),
                    "selected_text": os_state.get("selected_text", ""),
                    "links": os_state.get("links", []),
                    "action": "copy_link" if "copy" in low and "link" in low else "explain",
                }

        # Case H: Zero-Guessing Fallback when referential request resolved to ZERO entities everywhere
        if not resolved_bindings and not explicit_web:
            focus_name = active_focus.widget_type if active_focus else ""
            if req_kind == "image":
                if focus_name in ("email", "chat"):
                    unresolved_clarification = "There's no photo in the current thread—did you mean one on your screen, or should I search the web?"
                else:
                    unresolved_clarification = "I don't see a photo open in your workspace or current thread—which photo did you mean?"
            elif req_kind == "document":
                unresolved_clarification = "There's no document attached in the current thread—want me to check your Drive or recent folder instead?"
            elif req_kind == "link":
                unresolved_clarification = "I don't see a link in the active card or window—which link are you looking for?"
            elif req_kind == "error_trace":
                unresolved_clarification = "I haven't seen a terminal error yet—want me to inspect your active screen window for it?"
            elif req_kind == "directory":
                unresolved_clarification = "No folder scan is open right now—tell me which folder you'd like me to inspect."

    # Build structured <grounded_context> XML block for LLM classification/conversation
    ctx_payload = {
        "active_focus": active_focus.to_dict() if active_focus else None,
        "references": refs,
        "resolved_bindings": resolved_bindings,
        "foreground_os_app": {
            "title": os_state.get("title", ""),
            "process": os_state.get("process", ""),
        } if os_state and not os_state.get("is_self_hud") else None,
        "explicit_web_search": explicit_web,
        "web_search_allowed": explicit_web or (not is_ref and not resolved_bindings),
    }
    xml_block = f"<grounded_context>\n{json.dumps(ctx_payload, ensure_ascii=False)}\n</grounded_context>"

    return GroundingResult(
        raw_text=raw,
        is_referential=is_ref,
        explicit_web_search=explicit_web,
        references_found=refs,
        resolved_bindings=resolved_bindings,
        suggested_tool=suggested_tool,
        suggested_params=suggested_params,
        unresolved_clarification=unresolved_clarification,
        grounded_context_xml=xml_block,
    )
