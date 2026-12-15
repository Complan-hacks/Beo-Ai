"""
Autonomous Deep Research & Deliverable Generator (`Brain/deep_research.py`).

Breaks a complex topic into 4-8 sub-queries, runs parallel search + Playwright
`browser_navigate_and_extract` passes, synthesizes cited findings, writes real
deliverable files (`.md`, `.csv`, `.xlsx` via openpyxl, `.pdf` via reportlab)
into `Desktop/Beo_Outputs/`, and pops open a GlanceCard with the output path.
"""

from __future__ import annotations

import csv
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


def _default_output_dir() -> Path:
    return Path.home() / "Desktop" / "Beo_Outputs"


def _slugify(text: str) -> str:
    return (re.sub(r"[^a-zA-Z0-9]+", "_", (text or "deliverable").lower()).strip("_")[:48] or "deliverable")


def plan_subqueries(topic: str, count: int = 5) -> List[str]:
    target_n = max(4, min(8, int(count)))
    try:
        from Brain.llm_client import has_cloud_provider
        from Brain.router import get_model_router

        if has_cloud_provider():
            prompt = (
                f"Break this research topic into {target_n} focused sub-queries for search & analysis.\n"
                f"Topic: {topic}\nReturn one sub-query per line, plain text only."
            )
            res = get_model_router().chat([{"role": "user", "content": prompt}], task_type="plan", max_tokens=260)
            lines = [re.sub(r"^[\d\-*.)\s]+", "", ln).strip() for ln in (res.content or "").splitlines() if ln.strip()]
            lines = [ln for ln in lines if len(ln) >= 6][:8]
            if len(lines) >= 4:
                return lines
    except Exception:
        pass

    base = [
        f"{topic} overview and current landscape",
        f"{topic} leading tools and vendors",
        f"{topic} pricing metrics and benchmarks",
        f"{topic} key advantages and trade-offs",
        f"{topic} recent developments 2025 2026",
    ]
    return base[:target_n]


def _default_browser_extract(url: str) -> str:
    try:
        from Brain.integrations_loader import get_integration_manager
        res = get_integration_manager().execute_tool("browser_navigate_and_extract", {"url": url}, approved=True)
        if res.get("status") == "success" and res.get("text"):
            return str(res["text"])[:2000]
    except Exception:
        pass
    from Brain.research import _default_fetch
    return _default_fetch(url)


def deep_research_and_export(
    topic: str,
    fmt: str = "md",
    output_dir: Optional[Path] = None,
    subqueries: Optional[List[str]] = None,
    search_fn: Optional[Callable[[str, int], List[Dict[str, str]]]] = None,
    extract_fn: Optional[Callable[[str], str]] = None,
) -> Dict[str, Any]:
    """
    Execute parallel multi-query research + extraction and generate `.md`/`.csv`/`.xlsx`/`.pdf` in Desktop/Beo_Outputs/.
    """
    from Brain.research import _default_search

    out_dir = Path(output_dir or _default_output_dir())
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = (fmt or "md").strip().lower().lstrip(".")
    if ext not in ("md", "csv", "xlsx", "pdf"):
        ext = "md"

    queries = list(subqueries or plan_subqueries(topic, count=5))[:8]
    s_fn = search_fn or _default_search
    e_fn = extract_fn or _default_browser_extract

    # Parallel sub-query searches
    raw_hits: List[Dict[str, str]] = []
    seen_urls: set[str] = set()
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(queries)))) as pool:
        futs = {pool.submit(s_fn, q, 2): q for q in queries}
        for fut in as_completed(futs):
            q_label = futs[fut]
            try:
                for item in fut.result() or []:
                    u = str(item.get("url") or "").strip()
                    if u and u not in seen_urls:
                        seen_urls.add(u)
                        raw_hits.append({
                            "query": q_label,
                            "title": str(item.get("title") or u),
                            "url": u,
                            "snippet": str(item.get("snippet") or ""),
                        })
            except Exception:
                continue

    # Parallel page extraction
    findings: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(e_fn, hit["url"]): (idx, hit) for idx, hit in enumerate(raw_hits[:8], 1)}
        for fut in as_completed(futs):
            idx, hit = futs[fut]
            try:
                body = fut.result() or hit["snippet"]
            except Exception:
                body = hit["snippet"]
            findings.append({
                "index": idx,
                "query": hit["query"],
                "title": hit["title"],
                "url": hit["url"],
                "excerpt": str(body or hit["title"])[:600],
            })
    findings.sort(key=lambda x: x["index"])

    summary_text = f"Synthesized {len(findings)} cited sources across {len(queries)} parallel research queries for '{topic}'."
    try:
        from Brain.llm_client import has_cloud_provider
        from Brain.router import get_model_router

        if has_cloud_provider() and findings:
            notes_blk = "\n".join(f"[{f['index']}] {f['title']} ({f['url']}): {f['excerpt'][:260]}" for f in findings)
            syn = get_model_router().chat(
                [
                    {"role": "system", "content": "Write a concise executive synthesis with inline citations [1], [2]."},
                    {"role": "user", "content": f"Topic: {topic}\n\nNotes:\n{notes_blk}"},
                ],
                task_type="deep_research_write",
                max_tokens=550,
            )
            if syn.content and not syn.error:
                summary_text = syn.content.strip()
    except Exception:
        pass

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    file_path = out_dir / f"{_slugify(topic)}_{stamp}.{ext}"

    if ext == "md":
        lines = [
            f"# {topic}",
            f"_Generated by BEO Deep Research on {datetime.now().isoformat(timespec='seconds')}_",
            "",
            "## Executive Summary",
            summary_text,
            "",
            "## Findings & Citations",
        ]
        for f in findings:
            lines.append(f"### [{f['index']}] {f['title']}")
            lines.append(f"- Source: {f['url']}")
            lines.append(f"- Sub-query: {f['query']}")
            lines.append(f"- Excerpt: {f['excerpt']}")
            lines.append("")
        file_path.write_text("\n".join(lines), encoding="utf-8")

    elif ext == "csv":
        with open(file_path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["Index", "Sub-Query", "Title", "URL", "Excerpt"])
            for f in findings:
                writer.writerow([f["index"], f["query"], f["title"], f["url"], f["excerpt"][:300]])

    elif ext == "xlsx":
        import openpyxl
        wb = openpyxl.Workbook()
        ws_sum = wb.active
        ws_sum.title = "Summary"
        ws_sum.append(["Topic", topic])
        ws_sum.append(["Generated", datetime.now().isoformat(timespec="seconds")])
        ws_sum.append(["Summary", summary_text])

        ws_src = wb.create_sheet("Sources")
        ws_src.append(["Index", "Sub-Query", "Title", "URL", "Excerpt"])
        for f in findings:
            ws_src.append([f["index"], f["query"], f["title"], f["url"], f["excerpt"][:300]])
        wb.save(str(file_path))

    elif ext == "pdf":
        from reportlab.lib.pagesizes import letter
        from reportlab.pdfgen import canvas

        c = canvas.Canvas(str(file_path), pagesize=letter)
        width, height = letter
        y = height - 48
        c.setFont("Helvetica-Bold", 14)
        c.drawString(48, y, f"BEO Deep Research: {topic[:60]}")
        y -= 24
        c.setFont("Helvetica", 10)
        for line in summary_text.splitlines() or [summary_text]:
            for chunk in [line[i : i + 92] for i in range(0, max(1, len(line)), 92)]:
                if y < 60:
                    c.showPage()
                    y = height - 48
                    c.setFont("Helvetica", 10)
                c.drawString(48, y, chunk)
                y -= 14
        y -= 10
        for f in findings:
            line = f"[{f['index']}] {f['title'][:64]} - {f['url'][:70]}"
            if y < 60:
                c.showPage()
                y = height - 48
                c.setFont("Helvetica", 10)
            c.drawString(48, y, line)
            y -= 15
        c.save()

    try:
        from Brain.hud_events import get_hud_bus
        from Brain.context_graph import get_context_graph
        get_hud_bus().upsert_card(
            card_type="glance",
            card_id=f"research_export_{stamp}",
            title=f"RESEARCH // {ext.upper()} READY",
            payload={
                "header": topic,
                "subtitle": str(file_path),
                "badge_row": [
                    {"label": f"{len(queries)} queries", "tone": "cyan"},
                    {"label": f"{len(findings)} citations", "tone": "emerald"},
                ],
                "bullet_list": [f"[{f['index']}] {f['title']}" for f in findings[:5]],
            },
        )
        eid = get_context_graph().register_entity("document", file_path.name, "research", metadata={"path": str(file_path), "topic": topic})
        get_context_graph().push_focus(f"research_export_{stamp}", "glance", "research", file_path.name, entity_ids=[eid])
    except Exception:
        pass

    return {
        "status": "success",
        "intent": "DEEP_RESEARCH_EXPORT",
        "topic": topic,
        "format": ext,
        "file_path": str(file_path),
        "queries": queries,
        "citations": len(findings),
        "summary": summary_text,
        "response": f"Saved {ext.upper()} research deliverable to {file_path.name} with {len(findings)} sources.",
    }
