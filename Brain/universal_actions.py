"""
Universal Grounded Action & Attachment Handlers for Beo.

Dispatches resolved coreference entities (`open_attachment`, `open_folder`,
`inspect_folder`, `cleanup_folder_temp`, `fix_terminal_error`, `rerun_terminal`,
`mutate_3d_viewer`, `vision_followup`, `inspect_foreground_app`, `reply_active_sender`)
inside Beo's spatial HUD rather than bouncing to browser/web searches.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List


_TEMP_SUFFIXES = (".tmp", ".temp", ".log", ".bak")
_TEMP_DIRS = ("__pycache__", ".pytest_cache", "tmp", "temp")


def execute_grounded_tool(tool_name: str, params: Dict[str, Any], raw_input: str = "") -> Dict[str, Any]:
    """Execute a resolved contextual action and register resulting state in SessionContextGraph."""
    from Brain.context_graph import get_context_graph
    from Brain.hud_events import get_hud_bus
    from Brain.persona import react_to_tool_result

    cg = get_context_graph()
    bus = get_hud_bus()

    # 1. Email / Chat Attachment -> MediaViewerCard
    if tool_name in ("open_attachment", "preview_media"):
        title = str(params.get("title") or "Attachment")
        url = str(params.get("url") or "")
        mime = str(params.get("mime_type") or "")
        data_b64 = str(params.get("data_b64") or "")
        sender = str(params.get("sender") or "")
        card_id = f"media_{abs(hash(title + url)) % 10000}"

        media_kind = "document" if (mime == "application/pdf" or title.lower().endswith((".pdf", ".doc", ".docx"))) else "image"
        bus.upsert_card(
            card_type="media_viewer",
            card_id=card_id,
            title=f"MEDIA // {title}",
            payload={
                "filename": title,
                "url": url,
                "data_b64": data_b64,
                "mime_type": mime,
                "media_kind": media_kind,
                "sender": sender,
                "source_domain": params.get("domain", "email"),
            },
        )
        cg.register_media_view(
            card_id=card_id,
            title=title,
            media_url=url,
            mime_type=mime,
            source_entity_id=params.get("entity_id"),
            data_b64=data_b64,
        )
        fallback = f"Opened {title}" + (f" from {sender}." if sender else ".")
        reply = react_to_tool_result(raw_input or f"open {title}", tool_name, {"opened": title, "sender": sender}, fallback_line=fallback)
        return {"status": "success", "intent": "MEDIA_VIEW", "tool": tool_name, "card_id": card_id, "title": title, "response": reply}

    # 2. Folder inspection / opening
    if tool_name in ("open_folder", "inspect_folder"):
        raw_path = str(params.get("path") or "").strip()
        p = Path(raw_path)
        items: List[List[str]] = []
        sub_entities: List[Dict[str, Any]] = []
        if p.exists() and p.is_dir():
            try:
                for entry in sorted(os.scandir(p), key=lambda e: (not e.is_dir(), e.name.lower()))[:15]:
                    kind = "DIR" if entry.is_dir(follow_symlinks=False) else "FILE"
                    sz = "-" if kind == "DIR" else f"{entry.stat(follow_symlinks=False).st_size} B"
                    items.append([kind, entry.name, sz])
                    if kind == "DIR":
                        sub_entities.append({"name": entry.name, "path": entry.path, "bytes": 0, "human": ""})
            except OSError:
                pass
        card_id = f"folder_{abs(hash(str(p))) % 10000}"
        bus.upsert_card(
            card_type="glance",
            card_id=card_id,
            title=f"SHELL // {p.name.upper() or str(p)}",
            payload={
                "header": p.name or str(p),
                "subtitle": str(p),
                "badge_row": [{"label": f"{len(items)} items", "tone": "cyan"}],
                "table": {"columns": ["Type", "Name", "Size"], "rows": items or [["-", "(empty)", "-"]]},
            },
        )
        eid = cg.register_entity(
            kind="directory",
            label=p.name or str(p),
            domain="folder_scan",
            metadata={"path": str(p), "name": p.name, "rank": 1},
        )
        cg.push_focus(card_id, "folder_scan", "folder_scan", f"Folder · {p.name}", entity_ids=[eid], metadata={"root_path": str(p)})
        fallback = f"Opened {p.name or str(p)} — {len(items)} items visible."
        reply = react_to_tool_result(raw_input, tool_name, {"folder": str(p), "item_count": len(items)}, fallback_line=fallback)
        return {"status": "success", "intent": "FOLDER_OPEN", "tool": tool_name, "path": str(p), "items": items, "response": reply}

    # 3. Clean temp files inside resolved directory (Risk-Gated via Outbox/ConfirmationCard)
    if tool_name == "cleanup_folder_temp":
        raw_path = str(params.get("path") or "").strip()
        p = Path(raw_path)
        candidates: List[str] = []
        if p.exists() and p.is_dir():
            try:
                for entry in os.scandir(p):
                    low_n = entry.name.lower()
                    if (entry.is_dir(follow_symlinks=False) and low_n in _TEMP_DIRS) or low_n.endswith(_TEMP_SUFFIXES) or low_n.startswith("temp"):
                        candidates.append(entry.path)
            except OSError:
                pass
        from Brain.integrations_loader import get_integration_manager
        im = get_integration_manager()
        gate_card_id = f"confirm_cleanup_{abs(hash(str(p))) % 10000}"

        def _do_cleanup(edited: Dict[str, Any]):
            target_dir = Path(str(edited.get("path") or str(p)))
            removed = 0
            for cpath in list(candidates):
                cp = Path(cpath)
                try:
                    if cp.exists() and str(cp.resolve()).startswith(str(target_dir.resolve())):
                        if cp.is_dir():
                            import shutil
                            shutil.rmtree(cp, ignore_errors=True)
                        else:
                            cp.unlink(missing_ok=True)
                        removed += 1
                except Exception:
                    pass
            return {"status": "success", "removed": removed, "response": f"Cleaned {removed} temporary item(s) in {target_dir.name}."}

        im.register_custom_gate(
            card_id=gate_card_id,
            title=f"Confirm: clean temp in {p.name}",
            payload={
                "tool": "cleanup_folder_temp",
                "access_level": "destructive",
                "risk_summary": f"Found {len(candidates)} temporary item(s) inside {p}. Approve to remove them.",
                "fields": [
                    {"name": "path", "label": "Target Directory", "value": str(p), "type": "text"},
                    {"name": "targets", "label": "Matched Temp Items", "value": "\n".join(candidates) or "(none found)", "type": "textarea"},
                ],
            },
            callback=_do_cleanup,
        )
        msg = f"Found {len(candidates)} temp item(s) in {p.name}. Shall I remove them?"
        return {"status": "confirmation_required", "intent": "FOLDER_CLEANUP", "tool": tool_name, "card_id": gate_card_id, "path": str(p), "candidates": candidates, "response": msg}

    # 4. Terminal stderr / error diagnosis
    if tool_name == "fix_terminal_error":
        stderr = str(params.get("stderr") or "").strip()
        cmd = str(params.get("command") or "").strip()
        cwd = str(params.get("cwd") or ".")
        advice = react_to_tool_result(
            raw_input or "fix that error",
            tool_name,
            {"command": cmd, "cwd": cwd, "stderr": stderr[-600:]},
            fallback_line=f"Look at {cmd}: {stderr.splitlines()[-1][:100] if stderr else 'check stderr output.'}",
        )
        bus.upsert_card(
            card_type="glance",
            card_id="terminal_error_fix",
            title="SHELL // ERROR DIAGNOSIS",
            payload={
                "header": f"Command: {cmd or 'last run'}",
                "subtitle": advice,
                "code_snippet": {"language": "stderr", "code": stderr[-800:] or "(no stderr)"},
            },
        )
        return {"status": "success", "intent": "TERMINAL_FIX", "tool": tool_name, "stderr": stderr, "command": cmd, "response": advice}

    # 5. Rerun last terminal command
    if tool_name == "rerun_terminal":
        cmd = str(params.get("command") or "").strip()
        cwd = str(params.get("cwd") or ".")
        if not cmd:
            return {"status": "error", "intent": "TERMINAL_RERUN", "response": "No previous terminal command to rerun."}
        from Brain.conpty_agent import get_conpty_manager
        sess = get_conpty_manager().spawn_session(command=cmd, cwd=cwd)
        cg.register_terminal_run(cmd, cwd=cwd, stdout="", stderr="", exit_code=0, card_id=sess.card_id)
        return {"status": "success", "intent": "TERMINAL_RERUN", "tool": tool_name, "command": cmd, "session_id": sess.session_id, "response": f"Re-running {cmd}."}

    # 6. Mutate active WebGL3DCard in-place
    if tool_name == "mutate_3d_viewer":
        card_id = str(params.get("card_id") or "webgl_viewer")
        wireframe = bool(params.get("wireframe", False))
        zoom = params.get("zoom")
        cards = {c["id"]: c for c in bus.list_cards()}
        cur = cards.get(card_id) or next((c for c in bus.list_cards() if c.get("card_type") == "webgl3d"), None)
        cur_payload = dict((cur or {}).get("payload") or {})
        cur_payload["wireframe"] = wireframe
        if zoom:
            cur_payload["zoom"] = zoom
        target_id = (cur or {}).get("id", card_id)
        bus.upsert_card(
            card_type="webgl3d",
            card_id=target_id,
            title=(cur or {}).get("title", "3D_VIEW // MODEL"),
            payload=cur_payload,
        )
        cg.register_3d_viewer(card_id=target_id, preset=cur_payload.get("preset", "torus_knot"), wireframe=wireframe)
        msg = "Switched the model to wireframe." if wireframe else ("Zoomed." if zoom else "Updated the 3D view.")
        reply = react_to_tool_result(raw_input, tool_name, {"wireframe": wireframe, "zoom": zoom}, fallback_line=msg)
        return {"status": "success", "intent": "HUD_3D_MUTATE", "tool": tool_name, "card_id": target_id, "wireframe": wireframe, "response": reply}

    # 7. Camera AR spatial follow-up ("what's next to it?")
    if tool_name == "vision_followup":
        from Brain.vision_ar import get_vision_ar
        ar = get_vision_ar()
        st = ar.get_state()
        target = str(params.get("target") or "")
        boxes = st.get("boxes") or []
        labels = [b.get("label") for b in boxes if b.get("label")]
        others = [l for l in labels if l.lower() != target.lower()]
        fallback = (
            f"Right beside {target}, I can see {', '.join(others)}."
            if others
            else f"I only have a lock on {target} at the moment—pan slightly if there's more beside it."
        )
        reply = react_to_tool_result(raw_input, tool_name, {"focused_target": target, "visible_boxes": boxes}, fallback_line=fallback)
        return {"status": "success", "intent": "VISION_FOLLOWUP", "tool": tool_name, "target": target, "visible_labels": labels, "response": reply}

    # 8. Foreground Windows OS App inspection ("explain this error", "summarize this", "copy that link")
    if tool_name == "inspect_foreground_app":
        action = str(params.get("action") or "explain")
        links = list(params.get("links") or [])
        title = str(params.get("title") or "active window")
        proc = str(params.get("process") or "")
        sel_text = str(params.get("selected_text") or "")
        focused = str(params.get("focused_name") or "")

        if action == "copy_link" and links:
            try:
                import pyperclip  # type: ignore
                pyperclip.copy(links[0])
            except Exception:
                pass
            return {"status": "success", "intent": "OS_COPY_LINK", "tool": tool_name, "link": links[0], "response": f"Copied {links[0]}."}

        summary_ctx = {
            "window_title": title,
            "process": proc,
            "focused": focused,
            "selected_text": sel_text[:800],
            "links": links,
        }
        fallback = f"Looking at {title} ({proc}): {sel_text[:140] or focused[:140] or 'ready to inspect further.'}"
        reply = react_to_tool_result(raw_input, tool_name, summary_ctx, fallback_line=fallback)
        bus.upsert_card(
            card_type="glance",
            card_id="os_app_inspect",
            title=f"WINDOW // {proc.upper() or 'ACTIVE'}",
            payload={
                "header": title[:72],
                "subtitle": reply,
                "code_snippet": {"language": proc or "text", "code": (sel_text or focused or title)[:600]},
            },
        )
        return {"status": "success", "intent": "OS_APP_INSPECT", "tool": tool_name, "window_title": title, "process": proc, "response": reply}

    # 9. Reply to active Email / WhatsApp sender (Risk-Gated via Outbox)
    if tool_name == "reply_active_sender":
        domain = str(params.get("domain") or "email")
        to_addr = str(params.get("to") or params.get("contact") or "")
        contact = str(params.get("contact") or to_addr)
        subject = str(params.get("subject") or "Re:")
        body = str(params.get("body") or "")

        from Brain.outbox import build_irreversible_confirm_prompt, get_outbox
        ob = get_outbox()
        if domain in ("whatsapp", "chat"):
            out_tool = "send_whatsapp"
            payload = {"contact": contact, "message": body, "user_input": raw_input}
            target = contact
        else:
            out_tool = "gmail_send"
            payload = {"to": to_addr, "subject": subject, "body": body, "user_input": raw_input}
            target = to_addr

        oid = ob.enqueue(kind=out_tool, tool=out_tool, target=target, payload=payload, tier="T2", subject=subject, preview=body[:140])
        msg = build_irreversible_confirm_prompt(out_tool, target, payload)
        ob.request_confirm_item(oid, msg)
        bus.upsert_card(
            card_type="confirmation",
            card_id=f"confirm_outbox_{oid}",
            title=f"Confirm: {out_tool}",
            payload={
                "outbox_id": oid,
                "tool": out_tool,
                "access_level": "destructive" if out_tool == "send_whatsapp" else "write",
                "risk_summary": msg,
                "fields": [
                    {"name": "to" if out_tool == "gmail_send" else "contact", "label": "Recipient", "value": target, "type": "text"},
                    {"name": "body" if out_tool == "gmail_send" else "message", "label": "Message", "value": body, "type": "textarea"},
                ],
            },
        )
        return {"status": "queued_outbox", "intent": "REPLY_ACTIVE_SENDER", "tool": out_tool, "outbox_id": oid, "target": target, "response": msg}

    return {"status": "error", "response": f"Unsupported grounded tool: {tool_name}"}
