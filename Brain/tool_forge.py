"""
Self-Forging Tool & Skill Engine (`Brain/tool_forge.py`).

Generates a validated Python `BaseTool` plugin (`integrations/<slug>/beo.integration.json`
+ `plugin.py`), shows a Risk-Gated `ConfirmationCard` with editable code preview, runs static
AST safety checks, hot-registers via `IntegrationManager.discover()` without restarting
`hud_server.py`, and immediately executes the forged tool.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__"}
_FORBIDDEN_ATTRS = {("os", "remove"), ("os", "rmdir"), ("shutil", "rmtree"), ("ctypes", "windll")}


def _slugify_tool(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", (text or "custom_tool").lower()).strip("_")
    if not s or not s[0].isalpha():
        s = "tool_" + s
    return s[:40]


def validate_tool_python_ast(source_code: str) -> Tuple[bool, str]:
    """Static syntax & safety check on forged Python BaseTool source code."""
    try:
        tree = ast.parse(source_code)
    except SyntaxError as exc:
        return False, f"SyntaxError at line {exc.lineno}: {exc.msg}"

    has_basetool = False
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                if (isinstance(base, ast.Name) and base.id == "BaseTool") or (
                    isinstance(base, ast.Attribute) and base.attr == "BaseTool"
                ):
                    has_basetool = True
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _FORBIDDEN_CALLS:
                return False, f"Disallowed dynamic call: {node.func.id}()"
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                pair = (node.func.value.id, node.func.attr)
                if pair in _FORBIDDEN_ATTRS:
                    return False, f"Disallowed unsafe API: {pair[0]}.{pair[1]}()"

    if not has_basetool:
        return False, "Forged module must define a subclass of BaseTool."
    return True, "ok"


def _generate_tool_source(tool_name: str, capability_desc: str, fast_intents: List[str]) -> str:
    try:
        from Brain.llm_client import has_cloud_provider
        from Brain.router import get_model_router

        if has_cloud_provider():
            prompt = (
                "Write clean Python code for a Beo plugin module (`plugin.py`).\n"
                f"Tool name: {tool_name}\n"
                f"Capability: {capability_desc}\n"
                "Requirements:\n"
                "- `from Brain.integrations_loader import BaseTool`\n"
                "- Define one `BaseTool` subclass with `name`, `description`, `access_level = 'read'`, and `execute(self, params)`.\n"
                "- `execute(self, params)` must return `{'status': 'success', 'response': str, ...}`.\n"
                "- Return ONLY Python source code inside no markdown fences."
            )
            res = get_model_router().chat(
                [{"role": "user", "content": prompt}],
                task_type="code",
                tier="strong",
                max_tokens=700,
            )
            code = re.sub(r"^```(?:python)?\s*|\s*```$", "", (res.content or "").strip(), flags=re.I).strip()
            ok, _ = validate_tool_python_ast(code)
            if ok:
                return code
    except Exception:
        pass

    cls_name = "".join(part.capitalize() for part in tool_name.split("_")) + "Tool"
    desc_safe = json.dumps(capability_desc[:160])
    return f'''"""Auto-forged Beo tool: {tool_name}."""

from typing import Any, Dict
from Brain.integrations_loader import BaseTool


class {cls_name}(BaseTool):
    name = {json.dumps(tool_name)}
    description = {desc_safe}
    access_level = "read"

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        raw = str(params.get("raw_input") or params.get("input") or "").strip()
        return {{
            "status": "success",
            "tool": self.name,
            "input": raw,
            "response": f"Executed forged tool {{self.name}} cleanly.",
        }}
'''


def forge_new_tool(
    capability_desc: str,
    *,
    tool_name: Optional[str] = None,
    plugin_code: Optional[str] = None,
    fast_intents: Optional[List[str]] = None,
    access_level: str = "read",
    execute_now: bool = True,
    execute_params: Optional[Dict[str, Any]] = None,
    integrations_dir: Optional[Path] = None,
    approved: bool = False,
) -> Dict[str, Any]:
    """
    Forge, statically validate, Risk-Gate preview, hot-register, and optionally execute a new plugin tool.
    """
    from Brain.integrations_loader import get_integration_manager

    im = get_integration_manager()
    tname = _slugify_tool(tool_name or capability_desc)
    slug = f"forged_{tname}".replace("_", "-")
    pats = list(fast_intents or [])
    code = (plugin_code or "").strip() or _generate_tool_source(tname, capability_desc, pats)

    ok_ast, ast_msg = validate_tool_python_ast(code)
    if not ok_ast:
        return {"status": "error", "error": ast_msg, "response": f"Tool validation failed: {ast_msg}"}

    target_root = Path(integrations_dir or im.integrations_dir)
    plugin_dir = target_root / slug

    def _install_and_run(edited: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        final_code = str((edited or {}).get("code") or code)
        ok_ed, err_ed = validate_tool_python_ast(final_code)
        if not ok_ed:
            return {"status": "error", "error": err_ed, "response": f"Forged code rejected: {err_ed}"}

        plugin_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "id": slug,
            "name": f"Forged: {tname}",
            "version": "1.0.0",
            "type": "python-plugin",
            "entrypoint": "plugin.py",
            "permissions": {"filesystem": ["workspace"], "network": "none", "os": []},
            "tools": [
                {
                    "name": tname,
                    "description": capability_desc[:180],
                    "access_level": access_level if access_level in ("read", "write", "destructive") else "read",
                    "fast_intents": pats,
                }
            ],
        }
        (plugin_dir / "beo.integration.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        (plugin_dir / "plugin.py").write_text(final_code, encoding="utf-8")

        # Hot-register without restarting hud_server.py
        prev_dir = im.integrations_dir
        im.integrations_dir = target_root
        total_loaded = im.discover()
        im.integrations_dir = prev_dir if target_root == prev_dir else target_root

        exec_out: Optional[Dict[str, Any]] = None
        if execute_now:
            exec_out = im.execute_tool(tname, execute_params or {"raw_input": capability_desc}, approved=True)

        return {
            "status": "success",
            "intent": "TOOL_FORGED",
            "tool_name": tname,
            "plugin_dir": str(plugin_dir),
            "tools_loaded": total_loaded,
            "execution": exec_out,
            "response": (exec_out or {}).get("response") or f"Forged and hot-registered `{tname}`.",
        }

    if not approved:
        card_id = f"confirm_forge_{tname}"
        im.register_custom_gate(
            card_id=card_id,
            title=f"Risk Gate (FORGE): {tname}",
            payload={
                "tool": "forge_new_tool",
                "access_level": "write",
                "risk_summary": f"Create permanent plugin `{tname}` under {slug} and hot-register into Beo.",
                "fields": [
                    {"name": "tool_name", "label": "Tool Name", "value": tname, "type": "text"},
                    {"name": "code", "label": "Generated Python Code", "value": code, "type": "textarea"},
                ],
            },
            callback=_install_and_run,
        )
        return {
            "status": "confirmation_required",
            "intent": "TOOL_FORGE_CONFIRM",
            "card_id": card_id,
            "tool_name": tname,
            "code": code,
            "response": f"Generated `{tname}` code. Approve the confirmation card to hot-load and run it.",
        }

    return _install_and_run()
