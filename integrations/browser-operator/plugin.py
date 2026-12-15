"""
Live Browser Operator Plugin via Playwright (`integrations/browser-operator/plugin.py`).

Supports persistent Chromium profile/cookies, dynamic JS wait, structured text/link/table
extraction, Risk-Gated interactive form fills/clicks/downloads, and live GlanceCard streaming.
"""

from __future__ import annotations

import asyncio
import base64
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from Brain.integrations_loader import BaseTool

_ROOT_DIR = Path(__file__).resolve().parent.parent.parent
_DEFAULT_PROFILE_DIR = _ROOT_DIR / "DATA" / "browser_profile"
_DOWNLOAD_DIR = Path.home() / "Desktop" / "Beo_Outputs" / "downloads"


def _run_coro(coro):
    if sys.platform == "win32":
        try:
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
        except Exception:
            pass
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _playwright_extract(
    url: str,
    wait_selector: str = "",
    headless: bool = True,
    timeout_ms: int = 20000,
) -> Dict[str, Any]:
    from playwright.async_api import async_playwright

    profile_dir = Path(os.getenv("BEO_BROWSER_PROFILE", str(_DEFAULT_PROFILE_DIR)))
    profile_dir.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        ctx = None
        browser = None
        try:
            ctx = await p.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=headless,
                accept_downloads=True,
                viewport={"width": 1280, "height": 800},
            )
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            try:
                await page.wait_for_load_state("networkidle", timeout=min(5000, timeout_ms))
            except Exception:
                pass
            if wait_selector:
                try:
                    await page.wait_for_selector(wait_selector, timeout=4000)
                except Exception:
                    pass

            title = await page.title()
            extracted = await page.evaluate(
                """() => {
                    const text = (document.body?.innerText || '').trim().slice(0, 8000);
                    const links = Array.from(document.querySelectorAll('a[href]')).slice(0, 25).map(a => ({
                        text: (a.innerText || '').trim().slice(0, 80),
                        href: a.href
                    }));
                    const tables = Array.from(document.querySelectorAll('table')).slice(0, 3).map(t =>
                        Array.from(t.querySelectorAll('tr')).slice(0, 12).map(tr =>
                            Array.from(tr.querySelectorAll('th,td')).map(td => (td.innerText || '').trim().slice(0, 80))
                        )
                    );
                    return { text, links, tables };
                }"""
            )
            shot_bytes = await page.screenshot(type="png", full_page=False)
            shot_b64 = base64.b64encode(shot_bytes).decode("ascii")
            return {
                "status": "success",
                "url": page.url,
                "title": title,
                "text": extracted.get("text", ""),
                "links": extracted.get("links", []),
                "tables": extracted.get("tables", []),
                "screenshot_b64": shot_b64,
            }
        finally:
            if ctx is not None:
                await ctx.close()
            elif browser is not None:
                await browser.close()


async def _playwright_interact(
    url: str,
    action: str = "click",
    selector: str = "",
    value: str = "",
    submit: bool = False,
    headless: bool = True,
    timeout_ms: int = 20000,
    on_step: Optional[Callable[[str, str], None]] = None,
) -> Dict[str, Any]:
    from playwright.async_api import async_playwright

    profile_dir = Path(os.getenv("BEO_BROWSER_PROFILE", str(_DEFAULT_PROFILE_DIR)))
    profile_dir.mkdir(parents=True, exist_ok=True)
    _DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        ctx = await p.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=headless,
            accept_downloads=True,
            viewport={"width": 1280, "height": 800},
        )
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            if url:
                if on_step:
                    on_step(f"Opening {url}", "")
                await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)

            downloaded_path = ""
            act = (action or "click").strip().lower()
            if act == "download" and selector:
                if on_step:
                    on_step(f"Downloading via {selector}", "")
                async with page.expect_download(timeout=15000) as dl_info:
                    await page.locator(selector).first.click()
                dl = await dl_info.value
                dest = _DOWNLOAD_DIR / (dl.suggested_filename or "download.bin")
                await dl.save_as(str(dest))
                downloaded_path = str(dest)
            elif act == "fill" and selector:
                if on_step:
                    on_step(f"Filling {selector}", "")
                await page.locator(selector).first.fill(value or "")
                if submit:
                    await page.keyboard.press("Enter")
            elif act == "submit" and selector:
                if on_step:
                    on_step(f"Submitting {selector}", "")
                await page.locator(selector).first.click()
            elif selector:
                if on_step:
                    on_step(f"Clicking {selector}", "")
                loc = page.locator(selector).first
                if await loc.count() > 0:
                    await loc.click()
                else:
                    await page.get_by_text(selector).first.click()

            try:
                await page.wait_for_load_state("networkidle", timeout=3500)
            except Exception:
                pass
            shot_bytes = await page.screenshot(type="png", full_page=False)
            shot_b64 = base64.b64encode(shot_bytes).decode("ascii")
            title = await page.title()
            if on_step:
                on_step(f"Completed {act} on {title or page.url}", shot_b64)
            return {
                "status": "success",
                "url": page.url,
                "title": title,
                "action": act,
                "downloaded_path": downloaded_path,
                "screenshot_b64": shot_b64,
            }
        finally:
            await ctx.close()


class BrowserNavigateAndExtractTool(BaseTool):
    name = "browser_navigate_and_extract"
    description = "Open URL in Playwright Chromium, wait for JS, extract text/links/tables/screenshot."
    access_level = "read"

    def __init__(self, runner_fn: Optional[Callable[..., Dict[str, Any]]] = None):
        self._runner_fn = runner_fn

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        url = str(params.get("url") or "").strip()
        if not url:
            return {"status": "error", "response": "Target URL is required."}
        if not url.startswith(("http://", "https://")):
            url = "https://" + url

        try:
            from Brain.policy import get_policy_state
            get_policy_state().mark_tainted(f"browser_read:{url[:60]}")
        except Exception:
            pass

        try:
            data = (
                self._runner_fn(url, params)
                if self._runner_fn
                else _run_coro(
                    _playwright_extract(
                        url,
                        wait_selector=str(params.get("wait_selector") or ""),
                        headless=bool(params.get("headless", True)),
                    )
                )
            )
        except Exception as exc:
            return {"status": "error", "url": url, "error": str(exc), "response": f"Browser extraction failed: {exc}"}

        title = str(data.get("title") or url)
        text = str(data.get("text") or "")
        links = list(data.get("links") or [])
        tables = list(data.get("tables") or [])

        try:
            from Brain.context_graph import get_context_graph
            cg = get_context_graph()
            parent_eid = cg.register_entity(
                kind="link",
                label=title,
                domain="browser",
                metadata={"url": url, "title": title, "text_preview": text[:400]},
            )
            child_ids = [parent_eid]
            for lk in links[:8]:
                href = str(lk.get("href") or "")
                if href:
                    child_ids.append(cg.register_entity("link", lk.get("text") or href, "browser", parent_id=parent_eid, metadata={"url": href}))
            cg.push_focus("browser_operator", "glance", "browser", f"Browser · {title[:32]}", entity_ids=child_ids)
        except Exception:
            pass

        return {
            "status": "success",
            "url": data.get("url", url),
            "title": title,
            "text": text,
            "links": links,
            "tables": tables,
            "screenshot_b64": data.get("screenshot_b64", ""),
            "glance_card": {
                "card_id": "browser_operator_card",
                "title": f"BROWSER // {title[:32].upper()}",
                "payload": {
                    "header": title,
                    "subtitle": data.get("url", url),
                    "badge_row": [
                        {"label": f"{len(links)} links", "tone": "cyan"},
                        {"label": f"{len(tables)} tables", "tone": "emerald"},
                    ],
                    "code_snippet": {"language": "text", "code": text[:700] or "(no visible text)"},
                },
            },
            "response": f"Extracted {title} ({len(links)} links, {len(text)} chars).",
        }


class BrowserInteractTool(BaseTool):
    name = "browser_interact"
    description = "Interactive browser click/fill/submit/download via Playwright with live GlanceCard preview."
    access_level = "write"

    def __init__(self, interact_fn: Optional[Callable[..., Dict[str, Any]]] = None):
        self._interact_fn = interact_fn

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        url = str(params.get("url") or "").strip()
        action = str(params.get("action") or "click").strip().lower()
        selector = str(params.get("selector") or "").strip()
        value = str(params.get("value") or "")
        submit = bool(params.get("submit", False))
        headless = bool(params.get("headless", True))

        steps_log: List[str] = []

        def _on_step(caption: str, _shot_b64: str):
            steps_log.append(caption)
            try:
                from Brain.hud_events import get_hud_bus
                bus = get_hud_bus()
                bus.set_subtitle(caption)
                bus.set_ticker(f"[Browser] {caption[:68]}")
                bus.upsert_card(
                    card_type="glance",
                    card_id="browser_operator_card",
                    title=f"BROWSER // {action.upper()}",
                    payload={
                        "header": url or "Active Session",
                        "subtitle": caption,
                        "bullet_list": list(steps_log[-6:]),
                    },
                )
            except Exception:
                pass

        try:
            data = (
                self._interact_fn(params, _on_step)
                if self._interact_fn
                else _run_coro(
                    _playwright_interact(
                        url=url,
                        action=action,
                        selector=selector,
                        value=value,
                        submit=submit,
                        headless=headless,
                        on_step=_on_step,
                    )
                )
            )
            return {
                "status": "success",
                **data,
                "steps": steps_log,
                "response": f"Browser {action} done on {data.get('title') or data.get('url') or 'page'}.",
            }
        except Exception as exc:
            return {"status": "error", "error": str(exc), "steps": steps_log, "response": f"Browser action failed: {exc}"}
