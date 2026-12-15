"""
Google Workspace Swappable Adapter (Apps Script + OAuth via keyring), Live Inbox Triage,
and Parallel AI Outreach Engine for Beo (Prompt 10).

- Swappable Google Workspace backend: uses existing `APPS_SCRIPT_URL` OR standard Google OAuth
  Bearer token stored in Windows Credential Manager (`GOOGLE_OAUTH_TOKEN`).
- `"What's in my inbox?"` -> triages unread/priority messages, renders `GlanceCard`, and
  returns a concise spoken summary of the top-priority email.
- Parallel AI Outreach (`OutreachCard`): generates tailored drafts per recipient while
  other tasks run, allowing inline edit, Regenerate, Delete, Send, Send All, Delete All
  with all sending strictly gated through Outbox / Risk Gate.
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from typing import Any, Callable, Dict, List, Optional

import requests


def get_google_adapter_mode() -> str:
    from Brain.google_workspace_client import get_google_client
    from Brain.integrations_loader import get_secret_vault

    gc = get_google_client()
    vault = get_secret_vault()
    bridge_url = gc.url if (gc.url and "YOUR_DEPLOYMENT_URL_HERE" not in gc.url and gc.url.startswith(("http://", "https://"))) else vault.get_secret("BEO_BRIDGE_URL")
    if bridge_url and bridge_url.startswith(("http://", "https://")):
        return "apps_script"
    if vault.has_secret("GOOGLE_OAUTH_TOKEN"):
        return "oauth_keyring"
    return "unconfigured"


def fetch_unread_emails_unified(max_results: int = 8) -> Dict[str, Any]:
    """Fetch unread emails using either Google Apps Script bridge or OAuth token in keyring."""
    from Brain.google_workspace_client import get_google_client
    from Brain.integrations_loader import get_secret_vault

    gc = get_google_client()
    mode = get_google_adapter_mode()
    if mode == "apps_script":
        return gc.gmail_check_unread(max_results=max_results)

    if mode == "oauth_keyring":
        token = get_secret_vault().get_secret("GOOGLE_OAUTH_TOKEN")
        try:
            r = requests.get(
                "https://gmail.googleapis.com/gmail/v1/users/me/messages",
                headers={"Authorization": f"Bearer {token}"},
                params={"q": "is:unread", "maxResults": max_results},
                timeout=12,
            )
            if r.status_code != 200:
                return {"status": "error", "error": f"Gmail OAuth HTTP {r.status_code}"}
            msgs = r.json().get("messages") or []
            emails = []
            for m in msgs[:max_results]:
                mid = m.get("id")
                detail = requests.get(
                    f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{mid}",
                    headers={"Authorization": f"Bearer {token}"},
                    params={"format": "metadata", "metadataHeaders": ["From", "Subject", "Date"]},
                    timeout=8,
                )
                if detail.status_code == 200:
                    dj = detail.json()
                    hdrs = {h["name"]: h["value"] for h in dj.get("payload", {}).get("headers", [])}
                    emails.append({
                        "id": mid,
                        "from": hdrs.get("From", "Unknown"),
                        "subject": hdrs.get("Subject", "(no subject)"),
                        "date": hdrs.get("Date", ""),
                        "snippet": dj.get("snippet", ""),
                    })
            return {"status": "success", "emails": emails, "count": len(emails), "totalUnread": len(emails), "adapter": "oauth_keyring"}
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    return {"status": "error", "error": "Configure APPS_SCRIPT_URL in .env or GOOGLE_OAUTH_TOKEN in Secret Vault."}


def triage_inbox(fetch_fn: Optional[Callable[[int], Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Fetch unread inbox emails, rank priority, spawn interactive GlanceCard, and summarize top priority."""
    res = (fetch_fn or fetch_unread_emails_unified)(8)
    if res.get("status") == "error":
        return {"status": "error", "intent": "INBOX_TRIAGE", "response": res.get("error", "Could not check inbox.")}

    emails = res.get("emails") or []
    total = int(res.get("totalUnread", res.get("count", len(emails))))
    if not emails:
        try:
            from Brain.hud_events import get_hud_bus
            get_hud_bus().upsert_card(
                card_type="glance",
                card_id="inbox_triage",
                title="Inbox Triage · Clear",
                payload={
                    "header": {"title": "Gmail Inbox", "subtitle": "Zero unread messages"},
                    "badge_row": [{"label": "0 Unread", "tone": "emerald"}],
                },
            )
        except Exception:
            pass
        return {"status": "success", "intent": "INBOX_TRIAGE", "emails": [], "response": "Your inbox is clear."}

    urgent_kw = ("urgent", "asap", "deadline", "interview", "offer", "action required", "invoice", "meeting", "security")
    ranked = sorted(
        emails,
        key=lambda e: sum(1 for k in urgent_kw if k in f"{e.get('subject','')} {e.get('snippet','')}".lower()),
        reverse=True,
    )
    top = ranked[0]
    top_sender = str(top.get("from", "Unknown")).split("<")[0].strip() or "Unknown"
    top_subj = str(top.get("subject", "(no subject)")).strip()

    try:
        from Brain.hud_events import get_hud_bus
        get_hud_bus().upsert_card(
            card_type="glance",
            card_id="inbox_triage",
            title=f"Inbox Triage ({total} Unread)",
            payload={
                "header": {"title": f"Top Priority: {top_sender}", "subtitle": top_subj},
                "badge_row": [
                    {"label": f"{total} Unread", "tone": "crimson" if total > 0 else "emerald"},
                    {"label": f"Adapter: {res.get('adapter', get_google_adapter_mode())}", "tone": "cyan"},
                ],
                "table": {
                    "columns": ["From", "Subject"],
                    "rows": [[str(e.get("from", ""))[:28], str(e.get("subject", ""))[:44]] for e in ranked[:6]],
                },
                "bullet_list": [str(e.get("snippet", ""))[:110] for e in ranked[:3] if e.get("snippet")],
            },
        )
    except Exception:
        pass

    summary = f"You have {total} unread email{'s' if total != 1 else ''}. Top priority from {top_sender}: {top_subj}."
    try:
        from Brain.context_graph import get_context_graph
        get_context_graph().register_email_batch(ranked, card_id="inbox_triage")
    except Exception:
        pass
    try:
        from Brain.persona import strip_for_speech
        summary = strip_for_speech(summary)
    except Exception:
        pass
    return {
        "status": "success",
        "intent": "INBOX_TRIAGE",
        "emails": ranked,
        "top_email": top,
        "response": summary,
    }


# ============================================================================
# PARALLEL AI OUTREACH ENGINE (OutreachCard + Outbox / Risk Gate)
# ============================================================================

class OutreachManager:
    """Manages batch outreach draft batches with inline edits, regenerate, delete, and gated send."""

    def __init__(self, draft_fn: Optional[Callable[[str, str], Dict[str, str]]] = None):
        self._lock = threading.RLock()
        self._batches: Dict[str, Dict[str, Any]] = {}
        self._draft_fn = draft_fn

    def _generate_one(self, recipient: str, topic: str) -> Dict[str, str]:
        if self._draft_fn is not None:
            return self._draft_fn(recipient, topic)
        rag_ctx = ""
        try:
            from Brain.rag_engine import get_hybrid_rag
            rag_ctx = get_hybrid_rag().format_context(topic, top_k=2)
        except Exception:
            pass
        try:
            from Brain.router import get_model_router
            res = get_model_router().chat(
                [
                    {
                        "role": "system",
                        "content": "Write a crisp, personalized networking email grounded in the provided context. Return JSON only: {\"subject\": str, \"body\": str}.",
                    },
                    {
                        "role": "user",
                        "content": f"Recipient: {recipient}\nTopic/Goal: {topic}\n{rag_ctx}".strip(),
                    },
                ],
                task_type="email_compose",
                tier="strong",
                json_mode=True,
                max_tokens=320,
            )
            if not res.error and res.content:
                m = re.search(r"\{.*\}", res.content, re.S)
                if m:
                    p = json.loads(m.group(0))
                    if p.get("subject") and p.get("body"):
                        return {"subject": str(p["subject"]), "body": str(p["body"])}
        except Exception:
            pass

        name_part = recipient.split("@")[0].replace(".", " ").title() if "@" in recipient else recipient.title()
        return {
            "subject": f"Quick note on {topic[:42]}",
            "body": f"Hi {name_part},\n\nWanted to reach out briefly regarding {topic}. Happy to share details or hop on a quick call this week.\n\nBest,\nAbhinav",
        }

    def _sync_card(self, batch_id: str) -> None:
        with self._lock:
            batch = self._batches.get(batch_id)
            if not batch:
                return
            drafts = list(batch["drafts"])
            goal = batch["goal"]
        try:
            from Brain.hud_events import get_hud_bus
            if not drafts:
                get_hud_bus().remove_card(f"outreach_{batch_id}")
                return
            get_hud_bus().upsert_card(
                card_type="outreach",
                card_id=f"outreach_{batch_id}",
                title=f"AI Outreach ({len(drafts)} Drafts)",
                payload={"batch_id": batch_id, "goal": goal, "drafts": drafts},
            )
        except Exception:
            pass

    def create_batch(self, topic: str, recipients: List[str], async_generate: bool = False) -> Dict[str, Any]:
        clean_recips = [r.strip() for r in (recipients or []) if r and r.strip()]
        if not clean_recips:
            return {"status": "error", "response": "No outreach recipients specified."}

        bid = uuid.uuid4().hex[:8]
        with self._lock:
            self._batches[bid] = {"id": bid, "goal": topic, "drafts": []}

        def _populate():
            generated = []
            for idx, rec in enumerate(clean_recips, 1):
                d = self._generate_one(rec, topic)
                generated.append({
                    "id": f"{bid}_{idx}",
                    "to": rec,
                    "subject": d["subject"],
                    "body": d["body"],
                    "status": "draft",
                })
            with self._lock:
                self._batches[bid]["drafts"] = generated
            self._sync_card(bid)

        if async_generate:
            threading.Thread(target=_populate, daemon=True).start()
            return {"status": "started", "batch_id": bid, "response": f"Drafting {len(clean_recips)} outreach emails in background."}

        _populate()
        return {
            "status": "success",
            "intent": "OUTREACH_BATCH",
            "batch_id": bid,
            "drafts": self._batches[bid]["drafts"],
            "response": f"Prepared {len(clean_recips)} tailored outreach drafts.",
        }

    def update_draft(self, batch_id: str, draft_id: str, to: Optional[str] = None, subject: Optional[str] = None, body: Optional[str] = None) -> bool:
        with self._lock:
            batch = self._batches.get(batch_id)
            if not batch:
                return False
            for d in batch["drafts"]:
                if d["id"] == draft_id:
                    if to is not None:
                        d["to"] = to
                    if subject is not None:
                        d["subject"] = subject
                    if body is not None:
                        d["body"] = body
                    self._sync_card(batch_id)
                    return True
        return False

    def regenerate_draft(self, batch_id: str, draft_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            batch = self._batches.get(batch_id)
            if not batch:
                return None
            target = next((d for d in batch["drafts"] if d["id"] == draft_id), None)
            if not target:
                return None
            rec = target["to"]
            topic = batch["goal"]
        new_content = self._generate_one(rec, topic)
        with self._lock:
            target["subject"] = new_content["subject"]
            target["body"] = new_content["body"]
        self._sync_card(batch_id)
        return dict(target)

    def delete_draft(self, batch_id: str, draft_id: str) -> bool:
        with self._lock:
            batch = self._batches.get(batch_id)
            if not batch:
                return False
            before = len(batch["drafts"])
            batch["drafts"] = [d for d in batch["drafts"] if d["id"] != draft_id]
            changed = len(batch["drafts"]) < before
        if changed:
            self._sync_card(batch_id)
        return changed

    def delete_all(self, batch_id: str) -> bool:
        with self._lock:
            batch = self._batches.get(batch_id)
            if not batch:
                return False
            batch["drafts"] = []
        self._sync_card(batch_id)
        return True

    def queue_for_send(self, batch_id: str, draft_id: Optional[str] = None, approved: bool = False) -> Dict[str, Any]:
        """Queue single draft or all drafts through the Risk Gate (`ConfirmationCard`) + Approval Outbox."""
        from Brain.integrations_loader import get_integration_manager
        from Brain.outbox import get_outbox

        with self._lock:
            batch = self._batches.get(batch_id)
            if not batch:
                return {"status": "error", "response": "Outreach batch not found."}
            targets = [d for d in batch["drafts"] if draft_id is None or d["id"] == draft_id]

        if not targets:
            return {"status": "error", "response": "No outreach drafts to send."}

        if not approved:
            cid = f"risk_gate_outreach_{batch_id}_{draft_id or 'all'}"
            recips_str = ", ".join(d["to"] for d in targets[:4]) + ("..." if len(targets) > 4 else "")
            warn = (
                f"Ready to send {len(targets)} outreach email(s) ({recips_str}). "
                "Emails cannot be unsent once delivered. Say Yes or press Approve."
            )
            im = get_integration_manager()
            with im._lock:
                im._pending_gates[cid] = {
                    "kind": "custom_callback",
                    "tool": "outreach_send",
                    "access_level": "destructive",
                    "params": {"batch_id": batch_id, "draft_id": draft_id},
                    "callback": lambda edited: self.queue_for_send(
                        batch_id=str((edited or {}).get("batch_id", batch_id)),
                        draft_id=(edited or {}).get("draft_id", draft_id),
                        approved=True,
                    ),
                }
            try:
                from Brain.hud_events import get_hud_bus
                bus = get_hud_bus()
                bus.set_state("confirming", subtitle=warn)
                bus.emit_sfx("confirm_alert")
                bus.upsert_card(
                    card_type="confirmation",
                    card_id=cid,
                    title=f"CONFIRM // OUTREACH ({len(targets)})",
                    payload={
                        "tool": "outreach_send",
                        "access_level": "destructive",
                        "risk_summary": warn,
                        "fields": [
                            {"name": "recipients", "label": "Recipients", "value": recips_str, "type": "text"},
                            {"name": "subject_preview", "label": "Lead Subject", "value": targets[0]["subject"], "type": "text"},
                        ],
                    },
                )
            except Exception:
                pass
            return {
                "status": "confirmation_required",
                "card_id": cid,
                "access_level": "destructive",
                "count": len(targets),
                "response": warn,
            }

        ob = get_outbox()
        queued_ids = []
        for d in targets:
            oid = ob.enqueue(
                kind="gmail_send",
                tool="gmail_send",
                target=d["to"],
                payload={"to": d["to"], "subject": d["subject"], "body": d["body"]},
                tier="T2",
                subject=d["subject"],
                preview=d["body"][:140],
            )
            d["status"] = "queued_outbox"
            d["outbox_id"] = oid
            queued_ids.append(oid)
        self._sync_card(batch_id)
        return {
            "status": "queued_outbox",
            "queued_ids": queued_ids,
            "response": f"Queued {len(queued_ids)} outreach email(s) in Outbox for dispatch.",
        }


_outreach_mgr: Optional[OutreachManager] = None
_outreach_lock = threading.Lock()


def get_outreach_manager() -> OutreachManager:
    global _outreach_mgr
    with _outreach_lock:
        if _outreach_mgr is None:
            _outreach_mgr = OutreachManager()
        return _outreach_mgr
