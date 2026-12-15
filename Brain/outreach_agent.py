"""Canonical Parallel AI Outreach & Inbox Triage interface (Prompt C2)."""

from Brain.outreach_engine import (
    OutreachManager,
    fetch_unread_emails_unified,
    get_google_adapter_mode,
    get_outreach_manager,
    triage_inbox,
)

__all__ = [
    "OutreachManager",
    "fetch_unread_emails_unified",
    "get_google_adapter_mode",
    "get_outreach_manager",
    "triage_inbox",
]
