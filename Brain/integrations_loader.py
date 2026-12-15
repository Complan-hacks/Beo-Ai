"""
Declarative MCP Plugin Loader (`beo.integration.json`), Windows Secret Vault (`keyring`),
and Strict Risk Gate (`read` / `write` / `destructive`) for Beo (Prompt 8).

Features:
- Discovers `integrations/*/beo.integration.json` manifests and `BaseTool` subclasses.
- Supports `local-mcp` (stdio JSON-RPC enforcing `WindowsProactorEventLoopPolicy` on Windows),
  `remote-mcp` (HTTP POST / SSE), and `python-plugin` (native modules).
- Stores & reads runtime secrets in Windows Credential Manager via `keyring` (`BeoAssistant`),
  falling back cleanly to `.env`. If a required secret is missing, halts and pushes a masked
  `ConfirmationCard` (`type: "password"`) to save the secret and resume execution.
- Strict Risk Gate: `read` tools execute directly (rendering any `glance_card` to HUD);
  `write` and `destructive` tools halt cleanly, emit an editable `ConfirmationCard`, set
  HUD orb to `confirming`, speak a crisp warning, and execute with edited args once approved.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

_ROOT_DIR = Path(__file__).resolve().parent.parent
_INTEGRATIONS_DIR = _ROOT_DIR / "integrations"
_VAULT_SERVICE = "BeoAssistant"


# ============================================================================
# WINDOWS CREDENTIAL MANAGER SECRET VAULT (keyring + .env fallback)
# ============================================================================

class SecretVault:
    """Secure secret lookup and storage backed by Windows Credential Manager (`keyring`)."""

    def __init__(self, service_name: str = _VAULT_SERVICE):
        self.service_name = service_name

    def get_secret(self, key: str) -> str:
        clean_key = (key or "").strip()
        if not clean_key:
            return ""
        try:
            import keyring
            val = keyring.get_password(self.service_name, clean_key)
            if val:
                return str(val).strip()
        except Exception:
            pass
        env_val = (os.getenv(clean_key) or "").strip()
        if env_val and "YOUR_" not in env_val:
            return env_val
        return ""

    def set_secret(self, key: str, value: str) -> bool:
        clean_key = (key or "").strip()
        clean_val = (value or "").strip()
        if not clean_key or not clean_val:
            return False
        os.environ[clean_key] = clean_val
        try:
            import keyring
            keyring.set_password(self.service_name, clean_key, clean_val)
            return True
        except Exception:
            return False

    def has_secret(self, key: str) -> bool:
        return bool(self.get_secret(key))


_vault = SecretVault()


def get_secret_vault() -> SecretVault:
    return _vault


# ============================================================================
# BASE TOOL INTERFACE FOR DISCOVERED PLUGINS
# ============================================================================

class BaseTool:
    name: str = ""
    description: str = ""
    access_level: str = "read"  # read | write | destructive
    fast_intents: List[str] = []
    required_secrets: List[str] = []
    confirmation_fields: List[Dict[str, Any]] = []
    permissions: Dict[str, Any] = {}

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError


# ============================================================================
# MCP CLIENT ADAPTERS (local-mcp stdio & remote-mcp HTTP/SSE)
# ============================================================================

def _call_local_mcp_stdio(
    command: str,
    args: List[str],
    env_extra: Dict[str, str],
    method: str,
    params: Dict[str, Any],
    timeout: float = 15.0,
) -> Dict[str, Any]:
    """Run one JSON-RPC request against a `local-mcp` stdio server using ProactorEventLoop on Windows."""
    if sys.platform == "win32":
        try:
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
        except Exception:
            pass

    async def _run() -> Dict[str, Any]:
        merged_env = {**os.environ, **{k: str(v) for k, v in (env_extra or {}).items()}}
        proc = await asyncio.create_subprocess_exec(
            command,
            *(args or []),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=merged_env,
        )
        try:
            assert proc.stdin and proc.stdout
            init_req = json.dumps({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "Beo", "version": "1.0"}},
            }) + "\n"
            call_req = json.dumps({"jsonrpc": "2.0", "id": 2, "method": method, "params": params}) + "\n"
            proc.stdin.write((init_req + call_req).encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()

            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=max(0.5, deadline - time.monotonic()))
                if not line:
                    break
                txt = line.decode("utf-8", errors="replace").strip()
                if not txt.startswith("{"):
                    continue
                msg = json.loads(txt)
                if msg.get("id") == 2:
                    if "error" in msg:
                        raise RuntimeError(str(msg["error"]))
                    return msg.get("result") or {}
            raise TimeoutError("MCP server did not reply to request id=2")
        finally:
            try:
                if proc.returncode is None:
                    proc.kill()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                pass
            for tr in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if tr is not None:
                        tr.close()
                except Exception:
                    pass

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(_run())
    finally:
        loop.close()


def _call_remote_mcp_http(
    url: str,
    headers: Dict[str, str],
    method: str,
    params: Dict[str, Any],
    timeout: float = 15.0,
) -> Dict[str, Any]:
    resp = requests.post(
        url,
        headers={"Content-Type": "application/json", **(headers or {})},
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Remote MCP HTTP {resp.status_code}: {resp.text[:180]}")
    data = resp.json()
    if "error" in data:
        raise RuntimeError(str(data["error"]))
    return data.get("result") or data


# ============================================================================
# INTEGRATION MANAGER + STRICT RISK GATE + SECRET PROMPTING
# ============================================================================

class IntegrationManager:
    """Loads `integrations/*/beo.integration.json` manifests, registers tools, enforces Risk Gate."""

    def __init__(self, integrations_dir: Optional[Path] = None, vault: Optional[SecretVault] = None):
        self.integrations_dir = Path(integrations_dir or _INTEGRATIONS_DIR)
        self.vault = vault or _vault
        self._lock = threading.RLock()
        self.manifests: Dict[str, Dict[str, Any]] = {}
        self.tools: Dict[str, Dict[str, Any]] = {}
        self.fast_intent_patterns: List[Tuple[re.Pattern, str]] = []
        self._pending_gates: Dict[str, Dict[str, Any]] = {}
        self.discover()

    def discover(self) -> int:
        with self._lock:
            self.manifests.clear()
            self.tools.clear()
            self.fast_intent_patterns.clear()
            if not self.integrations_dir.exists():
                return 0

            for manifest_path in sorted(self.integrations_dir.glob("*/beo.integration.json")):
                try:
                    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
                    plugin_id = str(raw.get("id") or manifest_path.parent.name)
                    raw["_dir"] = str(manifest_path.parent)
                    self.manifests[plugin_id] = raw

                    kind = str(raw.get("type") or "python-plugin").lower()
                    py_instances: Dict[str, BaseTool] = {}
                    if kind == "python-plugin" and raw.get("entrypoint"):
                        ep = manifest_path.parent / str(raw["entrypoint"])
                        if ep.exists():
                            spec = importlib.util.spec_from_file_location(f"beo_plugin_{plugin_id.replace('-', '_')}", str(ep))
                            if spec and spec.loader:
                                mod = importlib.util.module_from_spec(spec)
                                spec.loader.exec_module(mod)
                                for attr_name in dir(mod):
                                    obj = getattr(mod, attr_name)
                                    if isinstance(obj, type) and issubclass(obj, BaseTool) and obj is not BaseTool:
                                        inst = obj()
                                        if inst.name:
                                            py_instances[inst.name] = inst

                    for tspec in raw.get("tools") or []:
                        tname = str(tspec.get("name") or "").strip()
                        if not tname:
                            continue
                        inst = py_instances.get(tname)
                        access = str(tspec.get("access_level") or (inst.access_level if inst else "write")).lower()
                        fast_pats = list(tspec.get("fast_intents") or (inst.fast_intents if inst else []))
                        req_secrets = list(tspec.get("required_secrets") or raw.get("required_secrets") or (inst.required_secrets if inst else []))
                        conf_fields = list(tspec.get("confirmation_fields") or (inst.confirmation_fields if inst else []))
                        perms = dict(raw.get("permissions") or {})

                        self.tools[tname] = {
                            "name": tname,
                            "plugin_id": plugin_id,
                            "kind": kind,
                            "description": str(tspec.get("description") or (inst.description if inst else tname)),
                            "access_level": access if access in ("read", "write", "destructive") else "write",
                            "fast_intents": fast_pats,
                            "required_secrets": req_secrets,
                            "confirmation_fields": conf_fields,
                            "permissions": perms,
                            "manifest": raw,
                            "instance": inst,
                        }
                        for pat in fast_pats:
                            try:
                                self.fast_intent_patterns.append((re.compile(pat, re.IGNORECASE), tname))
                            except re.error:
                                pass
                except Exception as exc:
                    print(f"[Integrations] Failed to load {manifest_path}: {exc}")
            return len(self.tools)

    def list_tools(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                {
                    "name": t["name"],
                    "plugin_id": t["plugin_id"],
                    "kind": t["kind"],
                    "access_level": t["access_level"],
                    "description": t["description"],
                }
                for t in self.tools.values()
            ]

    def match_fast_intent(self, text: str) -> Optional[Tuple[str, Dict[str, Any]]]:
        raw = (text or "").strip()
        if not raw:
            return None
        cleaned = re.sub(r"^(?:hey\s+)?(?:beo|buddha|jarvis)[,\s]+", "", raw, flags=re.I).strip()
        cleaned = re.sub(r"[?!.]+$", "", cleaned).strip()
        with self._lock:
            patterns = list(self.fast_intent_patterns)
        for pat, tname in patterns:
            m = pat.search(cleaned)
            if m:
                gd = {k: v.strip() for k, v in (m.groupdict() or {}).items() if isinstance(v, str) and v.strip()}
                gd.setdefault("raw_input", cleaned)
                return tname, gd
        return None

    def _emit_secret_card(self, tool_name: str, missing_key: str, params: Dict[str, Any]) -> Dict[str, Any]:
        cid = f"secret_vault_{tool_name}_{missing_key}"
        with self._lock:
            self._pending_gates[cid] = {
                "kind": "secret",
                "tool": tool_name,
                "secret_key": missing_key,
                "params": dict(params),
            }
        try:
            from Brain.hud_events import get_hud_bus
            bus = get_hud_bus()
            bus.set_state("confirming", subtitle=f"Secret required for {tool_name}: {missing_key}")
            bus.upsert_card(
                card_type="confirmation",
                card_id=cid,
                title=f"Secret Vault: {missing_key}",
                payload={
                    "tool": tool_name,
                    "access_level": "write",
                    "risk_summary": f"'{tool_name}' needs `{missing_key}` stored securely in Windows Credential Manager.",
                    "fields": [{"name": "secret_value", "label": f"Enter {missing_key}", "value": "", "type": "password"}],
                },
            )
        except Exception:
            pass
        return {
            "status": "secret_required",
            "card_id": cid,
            "missing_secret": missing_key,
            "tool": tool_name,
            "response": f"Enter {missing_key} in the confirmation card so I can save it to Windows Credential Manager.",
        }

    def _emit_risk_card(self, tool_info: Dict[str, Any], params: Dict[str, Any]) -> Dict[str, Any]:
        tname = tool_info["name"]
        access = tool_info["access_level"]
        cid = f"risk_gate_{tname}"
        fields = []
        template_fields = tool_info.get("confirmation_fields") or []
        if template_fields:
            for f in template_fields:
                fn = f.get("name")
                fields.append({
                    "name": fn,
                    "label": f.get("label", fn),
                    "value": str(params.get(fn, f.get("default", ""))),
                    "type": f.get("type", "text"),
                })
        else:
            for k, v in params.items():
                if k != "raw_input":
                    fields.append({"name": k, "label": k.replace("_", " ").title(), "value": str(v), "type": "text"})

        summary = (
            f"Irreversible {access.upper()} tool `{tname}`. Edit arguments if needed and say Yes or press Approve."
            if access == "destructive"
            else f"`{tname}` requests `{access}` access. Review arguments before running."
        )

        with self._lock:
            self._pending_gates[cid] = {
                "kind": "risk",
                "tool": tname,
                "access_level": access,
                "params": dict(params),
            }

        try:
            from Brain.hud_events import get_hud_bus
            bus = get_hud_bus()
            bus.set_state("confirming", subtitle=summary)
            bus.emit_sfx("confirm_alert")
            bus.upsert_card(
                card_type="confirmation",
                card_id=cid,
                title=f"Risk Gate ({access.upper()}): {tname}",
                payload={
                    "tool": tname,
                    "access_level": access,
                    "risk_summary": summary,
                    "fields": fields,
                    "args": {k: v for k, v in params.items() if k != "raw_input"},
                },
            )
        except Exception:
            pass

        return {
            "status": "confirmation_required",
            "card_id": cid,
            "tool": tname,
            "access_level": access,
            "response": summary,
        }

    def execute_tool(
        self,
        tool_name: str,
        params: Optional[Dict[str, Any]] = None,
        approved: bool = False,
    ) -> Dict[str, Any]:
        with self._lock:
            info = self.tools.get(tool_name)
        if not info:
            return {"status": "error", "error": f"Unknown integration tool: {tool_name}", "response": f"Unknown tool {tool_name}."}

        exec_params = dict(params or {})

        # 1. Secret Vault check
        for sec_key in info.get("required_secrets") or []:
            if not self.vault.has_secret(sec_key):
                return self._emit_secret_card(tool_name, sec_key, exec_params)

        # 2. Strict Risk Gate check
        access = info["access_level"]
        if access in ("write", "destructive") and not approved:
            return self._emit_risk_card(info, exec_params)

        # 3. Dispatch to python-plugin, local-mcp stdio, or remote-mcp HTTP/SSE
        kind = info["kind"]
        manifest = info["manifest"]
        try:
            if kind == "python-plugin" and info["instance"] is not None:
                res = info["instance"].execute(exec_params)
            elif kind == "local-mcp":
                mcp_cfg = manifest.get("mcp") or {}
                env_extra = {k: self.vault.get_secret(k) for k in info.get("required_secrets") or [] if self.vault.has_secret(k)}
                res = _call_local_mcp_stdio(
                    command=str(mcp_cfg.get("command") or ""),
                    args=list(mcp_cfg.get("args") or []),
                    env_extra={**(mcp_cfg.get("env") or {}), **env_extra},
                    method="tools/call",
                    params={"name": tool_name, "arguments": exec_params},
                )
            elif kind == "remote-mcp":
                mcp_cfg = manifest.get("mcp") or {}
                headers = dict(mcp_cfg.get("headers") or {})
                for k in info.get("required_secrets") or []:
                    if self.vault.has_secret(k):
                        headers.setdefault("Authorization", f"Bearer {self.vault.get_secret(k)}")
                res = _call_remote_mcp_http(
                    url=str(mcp_cfg.get("url") or ""),
                    headers=headers,
                    method="tools/call",
                    params={"name": tool_name, "arguments": exec_params},
                )
            else:
                return {"status": "error", "response": f"Unsupported integration kind '{kind}'."}
        except Exception as exc:
            return {"status": "error", "tool": tool_name, "error": str(exc), "response": f"{tool_name} failed: {exc}"}

        # 4. If result carries a declarative GlanceCard payload, emit directly to HUD!
        if isinstance(res, dict) and isinstance(res.get("glance_card"), dict):
            gc = res["glance_card"]
            try:
                from Brain.hud_events import get_hud_bus
                get_hud_bus().upsert_card(
                    card_type="glance",
                    card_id=gc.get("card_id") or f"glance_{tool_name}",
                    title=gc.get("title") or tool_name,
                    payload=gc.get("payload") or {},
                )
            except Exception:
                pass
        return res if isinstance(res, dict) else {"status": "success", "response": str(res)}

    def register_custom_gate(
        self,
        card_id: str,
        title: str,
        payload: Dict[str, Any],
        callback: Callable[[Optional[Dict[str, Any]]], Dict[str, Any]],
    ) -> str:
        with self._lock:
            self._pending_gates[card_id] = {
                "kind": "custom_callback",
                "tool": str(payload.get("tool") or "custom"),
                "access_level": str(payload.get("access_level") or "destructive"),
                "callback": callback,
            }
        try:
            from Brain.hud_events import get_hud_bus
            bus = get_hud_bus()
            bus.set_state("confirming", subtitle=str(payload.get("risk_summary") or title))
            bus.emit_sfx("confirm_alert")
            bus.upsert_card(card_type="confirmation", card_id=card_id, title=title, payload=payload)
        except Exception:
            pass
        return card_id

    def has_pending_gate(self, card_id: Optional[str] = None) -> bool:
        with self._lock:
            if card_id:
                return card_id in self._pending_gates
            return bool(self._pending_gates)

    def resolve_gate(
        self,
        card_id: str,
        approved: bool,
        edited_args: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            gate = self._pending_gates.pop(card_id, None)
        try:
            from Brain.hud_events import get_hud_bus
            get_hud_bus().remove_card(card_id)
        except Exception:
            pass

        if not gate:
            return {"status": "error", "response": "Confirmation request no longer active."}

        if not approved:
            try:
                from Brain.hud_events import get_hud_bus
                get_hud_bus().set_state("idle", subtitle="Cancelled.")
            except Exception:
                pass
            return {"status": "cancelled", "tool": gate["tool"], "response": "Cancelled."}

        if gate["kind"] == "custom_callback" and callable(gate.get("callback")):
            return gate["callback"](edited_args)

        if gate["kind"] == "secret":
            sec_val = str((edited_args or {}).get("secret_value") or "").strip()
            if not sec_val:
                return {"status": "error", "response": "Secret cannot be empty."}
            self.vault.set_secret(gate["secret_key"], sec_val)
            return self.execute_tool(gate["tool"], gate["params"], approved=False)

        merged = dict(gate.get("params") or {})
        if edited_args:
            merged.update(edited_args)
        return self.execute_tool(gate["tool"], merged, approved=True)

    def approve_latest_verbal(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            if not self._pending_gates:
                return None
            cid = next(reversed(self._pending_gates))
        return self.resolve_gate(cid, approved=True)


_integration_mgr: Optional[IntegrationManager] = None
_mgr_lock = threading.Lock()


def get_integration_manager() -> IntegrationManager:
    global _integration_mgr
    with _mgr_lock:
        if _integration_mgr is None:
            _integration_mgr = IntegrationManager()
        return _integration_mgr
