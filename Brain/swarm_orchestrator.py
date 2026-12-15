"""
Multi-Agent Swarm Orchestrator (`Brain/swarm_orchestrator.py`).

Spawns typed sub-agents (`CoderAgent`, `ResearcherAgent`, `BrowserAgent`, `CommsAgent`)
concurrently via `asyncio.gather`, streaming live per-agent progress rows into one unified
`GlanceCard` (`SWARM // ACTIVE AGENTS`).
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


@dataclass
class SwarmAgentSpec:
    agent_type: str  # CoderAgent | ResearcherAgent | BrowserAgent | CommsAgent
    task: str
    params: Dict[str, Any] = field(default_factory=dict)


class BaseSwarmAgent:
    agent_type: str = "BaseAgent"

    def run(self, task: str, params: Dict[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError


class CoderAgent(BaseSwarmAgent):
    agent_type = "CoderAgent"

    def run(self, task: str, params: Dict[str, Any]) -> Dict[str, Any]:
        from Brain.integrations_loader import get_integration_manager
        im = get_integration_manager()
        if "git" in task.lower():
            return im.execute_tool("git_status_diff", params, approved=True)
        if "forge" in task.lower():
            from Brain.tool_forge import forge_new_tool
            return forge_new_tool(task, approved=bool(params.get("approved", False)))
        from Brain.conpty_agent import get_conpty_manager
        cmd = str(params.get("command") or f'powershell -NoProfile -Command "Write-Output \'{task[:60]}\'"')
        sess = get_conpty_manager().spawn_session(command=cmd, cwd=params.get("cwd"))
        return {"status": "success", "session_id": sess.session_id, "response": f"ConPTY started: {sess.session_id}"}


class ResearcherAgent(BaseSwarmAgent):
    agent_type = "ResearcherAgent"

    def run(self, task: str, params: Dict[str, Any]) -> Dict[str, Any]:
        from Brain.deep_research import deep_research_and_export
        return deep_research_and_export(
            topic=task,
            fmt=str(params.get("format") or "md"),
            output_dir=params.get("output_dir"),
            subqueries=params.get("subqueries"),
            search_fn=params.get("search_fn"),
            extract_fn=params.get("extract_fn"),
        )


class BrowserAgent(BaseSwarmAgent):
    agent_type = "BrowserAgent"

    def run(self, task: str, params: Dict[str, Any]) -> Dict[str, Any]:
        from Brain.integrations_loader import get_integration_manager
        url = str(params.get("url") or "").strip()
        if not url:
            return {"status": "success", "response": f"Browser agent queued: {task[:60]}"}
        return get_integration_manager().execute_tool("browser_navigate_and_extract", {"url": url}, approved=True)


class CommsAgent(BaseSwarmAgent):
    agent_type = "CommsAgent"

    def run(self, task: str, params: Dict[str, Any]) -> Dict[str, Any]:
        from Brain.outreach_engine import get_outreach_manager, triage_inbox
        if "inbox" in task.lower() or "email" in task.lower():
            return triage_inbox()
        recips = list(params.get("recipients") or [])
        if recips:
            return get_outreach_manager().create_batch(topic=task, recipients=recips)
        return {"status": "success", "response": f"Prepared comms draft note: {task[:60]}"}


AGENT_CLASSES: Dict[str, type] = {
    "CoderAgent": CoderAgent,
    "ResearcherAgent": ResearcherAgent,
    "BrowserAgent": BrowserAgent,
    "CommsAgent": CommsAgent,
}


def decompose_swarm_goal(goal: str) -> List[SwarmAgentSpec]:
    """Decompose a multi-domain goal into typed sub-agents."""
    low = (goal or "").lower()
    specs: List[SwarmAgentSpec] = []

    parts = [p.strip() for p in __import__("re").split(r"\s*(?:;|,\s+and\s+|\band\s+also\s+|\band\s+then\s+|\band\s+)\s*", goal or "", flags=__import__("re").I) if p.strip()]
    for part in parts or [goal]:
        pl = part.lower()
        if any(k in pl for k in ("code", "git", "fix", "build", "test", "script", "docker", "ssh", "terminal")):
            specs.append(SwarmAgentSpec("CoderAgent", part))
        elif any(k in pl for k in ("scrape", "extract", "url", "http", "browser", "website", "page")):
            import re as _re
            m_u = _re.search(r"https?://\S+", part)
            specs.append(SwarmAgentSpec("BrowserAgent", part, {"url": m_u.group(0) if m_u else ""}))
        elif any(k in pl for k in ("email", "outreach", "inbox", "whatsapp", "draft", "reply", "notify")):
            specs.append(SwarmAgentSpec("CommsAgent", part))
        else:
            specs.append(SwarmAgentSpec("ResearcherAgent", part))

    if len(specs) == 1 and any(k in low for k in ("swarm", "parallel", "agents")):
        specs.append(SwarmAgentSpec("CommsAgent", f"Summarize progress for: {goal}"))
    return specs


class SwarmOrchestrator:
    """Executes multiple typed sub-agents in parallel via `asyncio.gather` and updates HUD card."""

    def __init__(self, runners: Optional[Dict[str, Callable[[str, Dict[str, Any]], Dict[str, Any]]]] = None):
        self._lock = threading.RLock()
        self._custom_runners = dict(runners or {})

    def _publish_swarm_card(self, goal: str, rows: List[Dict[str, str]], done_count: int, total: int) -> None:
        try:
            from Brain.hud_events import get_hud_bus
            bus = get_hud_bus()
            bus.upsert_card(
                card_type="glance",
                card_id="swarm_active_agents",
                title="SWARM // ACTIVE AGENTS",
                payload={
                    "header": goal[:68],
                    "progress_bar": {"label": f"{done_count}/{total} agents completed", "value": done_count, "max": max(1, total)},
                    "table": {
                        "columns": ["Agent", "Task", "Status", "Result"],
                        "rows": [[r["agent"], r["task"][:28], r["status"], r["result"][:36]] for r in rows],
                    },
                },
            )
            bus.update_hud(active_tasks=max(0, total - done_count))
        except Exception:
            pass

    async def run_swarm_async(
        self,
        goal: str,
        specs: Optional[List[SwarmAgentSpec]] = None,
    ) -> Dict[str, Any]:
        tasks = list(specs or decompose_swarm_goal(goal))
        total = len(tasks)
        state_rows: List[Dict[str, str]] = [
            {"agent": sp.agent_type, "task": sp.task, "status": "running", "result": "..."}
            for sp in tasks
        ]
        done_counter = {"n": 0}
        self._publish_swarm_card(goal, state_rows, 0, total)

        async def _exec_one(idx: int, spec: SwarmAgentSpec) -> Dict[str, Any]:
            custom = self._custom_runners.get(spec.agent_type)
            if custom is not None:
                res = await asyncio.to_thread(custom, spec.task, dict(spec.params))
            else:
                cls = AGENT_CLASSES.get(spec.agent_type, ResearcherAgent)
                inst = cls()
                res = await asyncio.to_thread(inst.run, spec.task, dict(spec.params))
            status = str((res or {}).get("status") or "success")
            msg = str((res or {}).get("response") or status)
            with self._lock:
                state_rows[idx]["status"] = status
                state_rows[idx]["result"] = msg
                done_counter["n"] += 1
                self._publish_swarm_card(goal, state_rows, done_counter["n"], total)
            return {"agent": spec.agent_type, "task": spec.task, "status": status, "result": res}

        t0 = time.perf_counter()
        results = await asyncio.gather(*(_exec_one(i, sp) for i, sp in enumerate(tasks)), return_exceptions=False)
        elapsed = round((time.perf_counter() - t0) * 1000.0, 1)

        return {
            "status": "success",
            "intent": "SWARM_ORCHESTRATE",
            "goal": goal,
            "agents_count": total,
            "elapsed_ms": elapsed,
            "agent_results": list(results),
            "response": f"Swarm finished {total} parallel agent(s) in {elapsed}ms.",
        }

    def run_swarm(self, goal: str, specs: Optional[List[SwarmAgentSpec]] = None) -> Dict[str, Any]:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(self.run_swarm_async(goal, specs=specs))
        finally:
            loop.close()


_swarm: Optional[SwarmOrchestrator] = None
_swarm_lock = threading.Lock()


def get_swarm_orchestrator() -> SwarmOrchestrator:
    global _swarm
    with _swarm_lock:
        if _swarm is None:
            _swarm = SwarmOrchestrator()
        return _swarm
