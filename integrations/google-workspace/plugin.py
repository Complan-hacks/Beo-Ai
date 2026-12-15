"""Google Workspace Integration Plugin supporting Apps Script Bridge & OAuth Keyring."""

from __future__ import annotations

from typing import Any, Dict

from Brain.integrations_loader import BaseTool
from Brain.outreach_engine import get_google_adapter_mode, triage_inbox


class WorkspaceTriageInboxTool(BaseTool):
    name = "workspace_triage_inbox"
    description = "Fetch & prioritize unread Gmail inbox via Apps Script or keyring OAuth."
    access_level = "read"

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return triage_inbox()


class WorkspaceCalendarEventsTool(BaseTool):
    name = "workspace_calendar_events"
    description = "Fetch upcoming Google Calendar events."
    access_level = "read"

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from Brain.google_workspace_client import get_google_client
        res = get_google_client().calendar_get_events()
        return {"status": res.get("status", "success"), "adapter": get_google_adapter_mode(), **res}


class WorkspaceDriveSearchTool(BaseTool):
    name = "workspace_drive_search"
    description = "Search Google Drive files, Docs, and Sheets."
    access_level = "read"

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from Brain.google_workspace_client import get_google_client
        q = str(params.get("query") or "")
        res = get_google_client().drive_search_files(query=q)
        return {"status": res.get("status", "success"), "adapter": get_google_adapter_mode(), **res}
