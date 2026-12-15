"""
Unified Model Ladder, Multi-Provider Router, Rate-Limit Tracker,
Session Compressor, Streaming-TTS & Latency Logger for BUDDHA.

All model IDs are read dynamically from .env via Brain/models.yaml (never hardcoded).
Supports Gemini, Groq, OpenRouter, OpenAI-compatible endpoints, Anthropic, and local Ollama.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

import requests
import yaml
from dotenv import load_dotenv

load_dotenv()

_ROOT_DIR = Path(__file__).resolve().parent.parent
_MODELS_YAML = Path(__file__).resolve().parent / "models.yaml"
_DEFAULT_DB_PATH = str(_ROOT_DIR / "DATA" / "buddha_safety.db")

DEFAULT_TIMEOUT_SECONDS = int(os.getenv("BUDDHA_PROVIDER_TIMEOUT", "15"))
CIRCUIT_FAILURE_THRESHOLD = 2
CIRCUIT_COOLDOWN_SECONDS = 60.0

_UNCERTAINTY_PHRASES = (
    "i'm not sure",
    "i am not sure",
    "i cannot verify",
    "i don't have enough information",
    "i do not have enough information",
    "uncertain about",
)


@dataclass
class RoutedResponse:
    content: str
    provider: str
    model: str
    tier: str
    thinking: str = ""
    error: Optional[str] = None
    escalated_from: Optional[str] = None


# ============================================================================
# LATENCY TRACKER ("how fast are you?")
# ============================================================================

class LatencyTracker:
    """Tracks per-stage latency in milliseconds across wake, stt, route, llm, tts."""

    STAGES = ("wake", "stt", "route", "llm", "tts")

    def __init__(self, history_len: int = 20):
        self._lock = threading.RLock()
        self._latest: Dict[str, float] = {}
        self._marks: Dict[str, float] = {}
        self._history: Deque[Dict[str, float]] = deque(maxlen=history_len)

    def mark_start(self, stage: str) -> None:
        with self._lock:
            self._marks[stage] = time.perf_counter()

    def mark_end(self, stage: str) -> float:
        with self._lock:
            t0 = self._marks.pop(stage, None)
            if t0 is None:
                return 0.0
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self._latest[stage] = ms
            return ms

    def record(self, stage: str, ms: float) -> None:
        with self._lock:
            self._latest[stage] = round(float(ms), 1)

    def commit_turn(self) -> Dict[str, float]:
        with self._lock:
            snap = dict(self._latest)
            if snap:
                self._history.append(snap)
            return snap

    def format_report(self) -> str:
        with self._lock:
            if not self._latest and not self._history:
                return "No latency measurements recorded yet in this session."
            latest = dict(self._latest)
            parts = [f"{st}: {latest[st]:.0f}ms" for st in self.STAGES if st in latest]
            total = sum(latest.get(st, 0.0) for st in self.STAGES)
            if self._history:
                avg_llms = [h["llm"] for h in self._history if "llm" in h]
                avg_note = f" | avg LLM {sum(avg_llms)/len(avg_llms):.0f}ms" if avg_llms else ""
            else:
                avg_note = ""
            return f"Latest latency ({total:.0f}ms total): {', '.join(parts)}{avg_note}."


# ============================================================================
# RATE-LIMIT / DAILY USAGE TRACKER (SQLite)
# ============================================================================

class RateLimitTracker:
    """Tracks daily API calls per provider and emits an 80% threshold warning."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or os.getenv("BUDDHA_SAFETY_DB", _DEFAULT_DB_PATH)
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._warned_today: set[Tuple[str, str]] = set()
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
            self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS provider_usage (
                    date TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    calls INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (date, provider)
                );
                """
            )
            self._conn.commit()

    @staticmethod
    def get_daily_limit(provider: str) -> Optional[int]:
        env_key = f"BUDDHA_LIMIT_{provider.upper()}"
        raw = (os.getenv(env_key) or "").strip()
        if not raw:
            return None
        try:
            val = int(raw)
            return val if val > 0 else None
        except ValueError:
            return None

    def get_usage(self, provider: str, date_str: Optional[str] = None) -> int:
        d = date_str or datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            row = self._conn.execute(
                "SELECT calls FROM provider_usage WHERE date = ? AND provider = ?",
                (d, provider.lower()),
            ).fetchone()
            return int(row["calls"]) if row else 0

    def can_use(self, provider: str) -> Tuple[bool, str]:
        p = provider.lower()
        limit = self.get_daily_limit(p)
        if not limit:
            return True, ""
        calls = self.get_usage(p)
        if calls >= limit:
            return False, f"{p} reached daily limit ({calls}/{limit})"
        return True, ""

    def record_call(self, provider: str, warn_cb: Optional[Callable[[str], None]] = None) -> int:
        p = provider.lower()
        d = datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO provider_usage (date, provider, calls) VALUES (?, ?, 1)
                ON CONFLICT(date, provider) DO UPDATE SET calls = calls + 1
                """,
                (d, p),
            )
            self._conn.commit()
            calls = self.get_usage(p, d)

        limit = self.get_daily_limit(p)
        if limit and calls >= int(limit * 0.8) and (d, p) not in self._warned_today:
            self._warned_today.add((d, p))
            warn_msg = f"Heads up: {p} usage is at {calls} of your {limit} daily limit ({int((calls / limit) * 100)}%)."
            if warn_cb:
                try:
                    warn_cb(warn_msg)
                except Exception:
                    pass
            else:
                try:
                    from TextToSpeech.Fast_DF_TTS import speak
                    threading.Thread(target=speak, args=(warn_msg,), daemon=True).start()
                except Exception:
                    pass
        return calls

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


# ============================================================================
# CIRCUIT BREAKER
# ============================================================================

class ProviderCircuitBreaker:
    """Skips a provider for 60s after 2 consecutive failures."""

    def __init__(self, threshold: int = CIRCUIT_FAILURE_THRESHOLD, cooldown: float = CIRCUIT_COOLDOWN_SECONDS):
        self._lock = threading.RLock()
        self._threshold = threshold
        self._cooldown = cooldown
        self._failures: Dict[str, int] = {}
        self._open_until: Dict[str, float] = {}

    def is_available(self, provider: str) -> bool:
        with self._lock:
            until = self._open_until.get(provider, 0.0)
            if until and time.monotonic() < until:
                return False
            if until and time.monotonic() >= until:
                self._open_until.pop(provider, None)
                self._failures[provider] = 0
            return True

    def record_success(self, provider: str) -> None:
        with self._lock:
            self._failures[provider] = 0
            self._open_until.pop(provider, None)

    def record_failure(self, provider: str) -> None:
        with self._lock:
            cnt = self._failures.get(provider, 0) + 1
            self._failures[provider] = cnt
            if cnt >= self._threshold:
                self._open_until[provider] = time.monotonic() + self._cooldown


# ============================================================================
# SESSION COMPRESSION (~3000 tokens -> summarize oldest half + last 6 turns)
# ============================================================================

def estimate_tokens(messages: List[Dict[str, str]]) -> int:
    chars = sum(len(str(m.get("content", ""))) for m in messages)
    return max(0, chars // 4)


def compress_session_history(
    messages: List[Dict[str, str]],
    summarizer_fn: Optional[Callable[[str], str]] = None,
    token_limit: int = 3000,
) -> List[Dict[str, str]]:
    """3-stage progressive context compaction (Stage 1 paths/UUIDs -> Stage 2 strip payloads -> Stage 3 offline deterministic)."""
    if len(messages) <= 6 or estimate_tokens(messages) <= token_limit:
        return list(messages)
    try:
        from Brain.compaction import compact_messages
        if summarizer_fn is None:
            def _router_sum(prompt_txt: str) -> str:
                resp = get_model_router().chat(
                    [
                        {"role": "system", "content": "Summarize concisely while preserving exact file paths, UUIDs, URLs, and error strings."},
                        {"role": "user", "content": prompt_txt},
                    ],
                    task_type="session_summary",
                    tier="fast",
                    max_tokens=400,
                )
                return resp.content or ""
            use_fn = _router_sum
        else:
            use_fn = summarizer_fn
        compacted, _stage = compact_messages(messages, summary_fn=use_fn, token_budget=token_limit, keep_recent=6)
        return compacted
    except Exception:
        keep_tail = messages[-6:]
        older = messages[:-6]
        split_idx = max(1, len(older) // 2)
        to_summarize = older[:split_idx]
        remainder_mid = older[split_idx:]
        summary_text = "Earlier context: " + "; ".join(str(m.get("content", ""))[:80] for m in to_summarize[:4])
        return [{"role": "system", "content": f"Conversation summary: {summary_text}"}] + remainder_mid + keep_tail


# ============================================================================
# UNIFIED MODEL ROUTER
# ============================================================================

class ModelRouter:
    """Routes LLM calls across fast / standard / strong tiers using Brain/models.yaml + .env."""

    TIER_ORDER = ("fast", "standard", "strong")

    def __init__(
        self,
        yaml_path: Optional[Path] = None,
        rate_tracker: Optional[RateLimitTracker] = None,
    ):
        self._lock = threading.RLock()
        self._yaml_path = yaml_path or _MODELS_YAML
        self._config = self._load_yaml()
        self._breaker = ProviderCircuitBreaker()
        self._rate = rate_tracker or RateLimitTracker()
        self._force_strong_next: bool = False
        self._last_model_used: Dict[str, str] = {"provider": "none", "model": "unconfigured", "tier": "fast"}

    def _load_yaml(self) -> Dict[str, Any]:
        if not self._yaml_path.exists():
            return {}
        try:
            return yaml.safe_load(self._yaml_path.read_text(encoding="utf-8")) or {}
        except Exception:
            return {}

    def set_force_strong_next(self, enabled: bool = True) -> None:
        with self._lock:
            self._force_strong_next = bool(enabled)

    def get_last_model_info(self) -> str:
        with self._lock:
            info = dict(self._last_model_used)
        return f"Last used model: {info['model']} via {info['provider']} (tier: {info['tier']})."

    def get_provider_order(self) -> List[str]:
        env_name = self._config.get("provider_order_env", "BUDDHA_PROVIDER_ORDER")
        raw = (os.getenv(env_name) or "").strip()
        if raw:
            return [p.strip().lower() for p in raw.split(",") if p.strip()]
        return list(self._config.get("default_provider_order") or ["gemini", "groq", "openrouter", "openai_compat", "anthropic", "ollama"])

    def classify_tier(
        self,
        text: str = "",
        task_type: Optional[str] = None,
        needs_tools: bool = False,
        has_image: bool = False,
    ) -> str:
        with self._lock:
            if self._force_strong_next:
                self._force_strong_next = False
                return "strong"

        if has_image:
            return "strong"

        task_map = self._config.get("task_types") or {}
        if task_type and task_type in task_map:
            return str(task_map[task_type])

        tl = (text or "").lower()
        words = len(tl.split())
        strong_kw = (
            "analyze", "architect", "plan", "debug", "refactor", "compare",
            "research", "strategy", "explain why", "step by step", "compose", "write an essay",
        )
        if words > 40 or any(k in tl for k in strong_kw):
            return "strong"
        if needs_tools or words > 12:
            return "standard"
        return "fast"

    @staticmethod
    def _provider_has_credentials(provider: str) -> bool:
        p = provider.lower()
        if p == "gemini":
            k = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
            return bool(k and "YOUR_" not in k)
        if p == "groq":
            k = (os.getenv("GROQ_API_KEY") or "").strip()
            return bool(k and "YOUR_" not in k)
        if p == "openrouter":
            k = (os.getenv("OPENROUTER_API_KEY") or "").strip()
            return bool(k and "YOUR_" not in k)
        if p == "deepseek":
            k = (os.getenv("DEEPSEEK_API_KEY") or "").strip()
            return bool(k and "YOUR_" not in k)
        if p == "openai_compat":
            k = (os.getenv("OPENAI_COMPAT_API_KEY") or os.getenv("OPENAI_API_KEY") or "").strip()
            u = (os.getenv("OPENAI_COMPAT_BASE_URL") or "").strip()
            return bool(k and u and "YOUR_" not in k)
        if p == "anthropic":
            k = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
            return bool(k and "YOUR_" not in k)
        if p == "ollama":
            try:
                import ollama  # noqa: F401
                return True
            except ImportError:
                return False
        return False

    _ollama_cache_models: List[str] = []
    _ollama_cache_ts: float = 0.0

    @classmethod
    def auto_detect_ollama_models(cls, force_refresh: bool = False) -> List[str]:
        """Auto-detect installed local Ollama models on Windows (`ollama.list()` or `/api/tags`)."""
        now = time.monotonic()
        if not force_refresh and cls._ollama_cache_models and (now - cls._ollama_cache_ts) < 30.0:
            return list(cls._ollama_cache_models)
        models: List[str] = []
        try:
            import ollama
            resp = ollama.list()
            items = resp.get("models", []) if isinstance(resp, dict) else getattr(resp, "models", [])
            for m in items or []:
                name = m.get("model") or m.get("name") if isinstance(m, dict) else (getattr(m, "model", None) or getattr(m, "name", None))
                if name:
                    models.append(str(name))
        except Exception:
            pass
        if not models:
            try:
                host = (os.getenv("OLLAMA_HOST") or "http://127.0.0.1:11434").strip().rstrip("/")
                if not host.startswith("http"):
                    host = f"http://{host}"
                r = requests.get(f"{host}/api/tags", timeout=1.5)
                if r.status_code == 200:
                    for m in (r.json().get("models") or []):
                        n = m.get("name") or m.get("model")
                        if n:
                            models.append(str(n))
            except Exception:
                pass
        if models:
            cls._ollama_cache_models = list(dict.fromkeys(models))
            cls._ollama_cache_ts = now
        return models

    def _pick_local_ollama_model(self, tier: str) -> Optional[str]:
        installed = self.auto_detect_ollama_models()
        env_pref = (
            os.getenv("BUDDHA_DEEP_MODEL") if tier == "strong" else (os.getenv("OLLAMA_MODEL") or os.getenv("BUDDHA_FAST_MODEL"))
        )
        env_pref = (env_pref or "").strip()
        if installed:
            if env_pref and env_pref in installed:
                return env_pref
            if tier == "strong":
                for cand in installed:
                    if any(tag in cand.lower() for tag in ("14b", "32b", "8b", "7b", "deepseek-r1", "qwen")):
                        return cand
            return installed[0]
        if env_pref and "YOUR_" not in env_pref:
            return env_pref
        try:
            from beo_config import DEEP_MODEL, FAST_MODEL
            return DEEP_MODEL if tier == "strong" else FAST_MODEL
        except Exception:
            return None

    def classify_3tier(
        self,
        text: str = "",
        task_type: Optional[str] = None,
        needs_tools: bool = False,
        has_image: bool = False,
    ) -> Dict[str, Any]:
        """3-Tier Smart Router classification: Tier 0 (<20ms zero-LLM), Tier 1 (lightweight), Tier 2 (flagship plan)."""
        try:
            from Brain.fast_path import try_fast_path
            if text and try_fast_path(text) is not None:
                return {"tier": 0, "label": "tier0", "legacy_tier": "fast", "reason": "fast_intent"}
        except Exception:
            pass
        try:
            from Brain.macros import get_macro_store
            if text and get_macro_store().match(text) is not None:
                return {"tier": 0, "label": "tier0", "legacy_tier": "fast", "reason": "macro_shortcut"}
        except Exception:
            pass

        legacy = self.classify_tier(text=text, task_type=task_type, needs_tools=needs_tools, has_image=has_image)
        if legacy == "strong":
            return {"tier": 2, "label": "tier2", "legacy_tier": "strong", "reason": "flagship_planning_or_complex"}
        return {"tier": 1, "label": "tier1", "legacy_tier": legacy, "reason": "lightweight_or_single_tool"}

    def plan_tier2_steps(
        self,
        goal: str,
        available_tools: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Generate a structured JSON multi-step plan via the flagship Tier-2 model."""
        tools_hint = ", ".join((available_tools or [])[:25]) or "open_app, web_search, gmail_check_unread, snap_window, run_powershell"
        prompt = (
            "Decompose this goal into a JSON array of executable steps.\n"
            f"Available tools: {tools_hint}\n"
            "Return ONLY a JSON object: {\"steps\": [{\"tool\": str, \"params\": dict, \"description\": str}]}.\n"
            f"Goal: {goal}"
        )
        res = self.chat(
            [{"role": "system", "content": "You are Beo's Tier-2 planner. Output valid JSON only."}, {"role": "user", "content": prompt}],
            task_type="plan",
            tier="strong",
            json_mode=True,
            temperature=0.2,
            max_tokens=900,
        )
        if res.error or not res.content:
            return []
        try:
            m = re.search(r"\{.*\}", res.content, re.S)
            data = json.loads(m.group(0) if m else res.content)
            steps = data.get("steps") if isinstance(data, dict) else data
            if isinstance(steps, list):
                return [s for s in steps if isinstance(s, dict) and s.get("tool")]
        except Exception:
            pass
        return []

    def _resolve_candidates(self, tier: str, allow_ollama: bool = True) -> List[Tuple[str, str]]:
        tiers_cfg = self._config.get("tiers") or {}
        tier_cfg = tiers_cfg.get(tier) or tiers_cfg.get("fast") or {}
        raw_cands = tier_cfg.get("candidates") or []
        by_provider: Dict[str, str] = {}

        for entry in raw_cands:
            prov = str(entry.get("provider", "")).lower()
            if not prov or prov in by_provider:
                continue
            model_id = (os.getenv(str(entry.get("model_env", ""))) or "").strip()
            if (not model_id or "YOUR_" in model_id) and entry.get("fallback_env"):
                model_id = (os.getenv(str(entry["fallback_env"])) or "").strip()
            if prov == "ollama":
                installed = self.auto_detect_ollama_models()
                if installed and (not model_id or "YOUR_" in model_id or model_id not in installed):
                    model_id = self._pick_local_ollama_model(tier) or model_id
            if not model_id or "YOUR_" in model_id:
                if prov == "ollama":
                    try:
                        from beo_config import DEEP_MODEL, FAST_MODEL
                        model_id = DEEP_MODEL if tier == "strong" else FAST_MODEL
                    except Exception:
                        continue
                else:
                    continue
            by_provider[prov] = model_id

        if "ollama" not in by_provider:
            auto_ol = self._pick_local_ollama_model(tier)
            if auto_ol:
                by_provider["ollama"] = auto_ol

        ordered: List[Tuple[str, str]] = []
        order = list(self.get_provider_order())
        if "ollama" not in order:
            order.append("ollama")
        for prov in order:
            if prov == "ollama" and not allow_ollama:
                continue
            if prov in by_provider and self._provider_has_credentials(prov):
                ordered.append((prov, by_provider[prov]))
        return ordered

    def _call_provider(
        self,
        provider: str,
        model: str,
        messages: List[Dict[str, str]],
        temperature: float,
        max_tokens: int,
        json_mode: bool,
        thinking: bool,
        timeout: int,
        image_bytes: Optional[bytes] = None,
        image_mime: str = "image/jpeg",
    ) -> Tuple[str, str]:
        """Execute a single provider call returning (content, thinking_text)."""
        if provider == "gemini":
            key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
            mdl = model.split("/", 1)[1] if model.startswith("models/") else model
            if os.getenv("GEMINI_OPENAI_COMPAT", "0").strip() == "1" and not image_bytes:
                headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
                payload_oa = {
                    "model": mdl,
                    "messages": [{"role": m.get("role", "user"), "content": m.get("content", "")} for m in messages],
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                }
                if json_mode:
                    payload_oa["response_format"] = {"type": "json_object"}
                resp_oa = requests.post(
                    "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                    headers=headers,
                    json=payload_oa,
                    timeout=timeout,
                )
                if resp_oa.status_code != 200:
                    raise RuntimeError(f"Gemini OpenAI HTTP {resp_oa.status_code}: {resp_oa.text[:180]}")
                return (resp_oa.json()["choices"][0]["message"].get("content") or "").strip(), ""

            sys_parts = [m["content"] for m in messages if m.get("role") == "system" and m.get("content")]
            contents = []
            for m in messages:
                if m.get("role") == "system":
                    continue
                role = "model" if m.get("role") == "assistant" else "user"
                parts: List[Dict[str, Any]] = [{"text": str(m.get("content", ""))}]
                contents.append({"role": role, "parts": parts})
            if image_bytes and contents:
                contents[-1]["parts"].append({
                    "inline_data": {
                        "mime_type": image_mime,
                        "data": base64.b64encode(image_bytes).decode("ascii"),
                    }
                })
            gen_cfg: Dict[str, Any] = {"temperature": temperature, "maxOutputTokens": max_tokens}
            if json_mode:
                gen_cfg["responseMimeType"] = "application/json"
            if "2.5" in mdl:
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 1024 if thinking else 0}
            payload: Dict[str, Any] = {"contents": contents, "generationConfig": gen_cfg}
            if sys_parts:
                payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(sys_parts)}]}
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent"
            resp = requests.post(url, params={"key": key}, json=payload, timeout=timeout)
            if resp.status_code != 200:
                raise RuntimeError(f"Gemini HTTP {resp.status_code}: {resp.text[:180]}")
            data = resp.json()
            cands = data.get("candidates") or []
            if not cands:
                raise RuntimeError("Gemini returned empty candidates")
            parts = cands[0].get("content", {}).get("parts") or []
            th = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("thought")).strip()
            txt = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")).strip()
            return txt, th

        if provider in ("groq", "openrouter", "deepseek", "openai_compat"):
            if provider == "groq":
                key = (os.getenv("GROQ_API_KEY") or "").strip()
                url = "https://api.groq.com/openai/v1/chat/completions"
            elif provider == "openrouter":
                key = (os.getenv("OPENROUTER_API_KEY") or "").strip()
                url = "https://openrouter.ai/api/v1/chat/completions"
            elif provider == "deepseek":
                key = (os.getenv("DEEPSEEK_API_KEY") or "").strip()
                base = (os.getenv("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").rstrip("/")
                url = f"{base}/v1/chat/completions" if not base.endswith("/v1") else f"{base}/chat/completions"
            else:
                key = (os.getenv("OPENAI_COMPAT_API_KEY") or os.getenv("OPENAI_API_KEY") or "").strip()
                base = (os.getenv("OPENAI_COMPAT_BASE_URL") or "").rstrip("/")
                url = f"{base}/chat/completions"
            api_msgs = []
            for m in messages:
                api_msgs.append({"role": m.get("role", "user"), "content": m.get("content", "")})
            if image_bytes and api_msgs:
                b64 = base64.b64encode(image_bytes).decode("ascii")
                last = api_msgs[-1]
                api_msgs[-1] = {
                    "role": last["role"],
                    "content": [
                        {"type": "text", "text": str(last["content"])},
                        {"type": "image_url", "image_url": {"url": f"data:{image_mime};base64,{b64}"}},
                    ],
                }
            payload = {"model": model, "messages": api_msgs, "temperature": temperature, "max_tokens": max_tokens}
            if json_mode and "gpt-oss" not in str(model).lower():
                payload["response_format"] = {"type": "json_object"}
            headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
            if resp.status_code != 200:
                raise RuntimeError(f"{provider} HTTP {resp.status_code}: {resp.text[:180]}")
            data = resp.json()
            txt = (data["choices"][0]["message"].get("content") or "").strip()
            return txt, ""

        if provider == "anthropic":
            key = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
            sys_txt = "\n\n".join(m["content"] for m in messages if m.get("role") == "system" and m.get("content"))
            user_msgs = [
                {"role": "assistant" if m.get("role") == "assistant" else "user", "content": str(m.get("content", ""))}
                for m in messages if m.get("role") != "system"
            ]
            payload = {"model": model, "messages": user_msgs, "max_tokens": max_tokens, "temperature": temperature}
            if sys_txt:
                payload["system"] = sys_txt
            headers = {"x-api-key": key, "anthropic-version": "2023-06-01", "Content-Type": "application/json"}
            resp = requests.post("https://api.anthropic.com/v1/messages", headers=headers, json=payload, timeout=timeout)
            if resp.status_code != 200:
                raise RuntimeError(f"Anthropic HTTP {resp.status_code}: {resp.text[:180]}")
            data = resp.json()
            txt = "".join(b.get("text", "") for b in (data.get("content") or []) if b.get("type") == "text").strip()
            return txt, ""

        if provider == "ollama":
            import ollama
            opts: Dict[str, Any] = {"temperature": temperature, "num_predict": max_tokens}
            kw: Dict[str, Any] = {"model": model, "messages": messages, "options": opts}
            if json_mode:
                kw["format"] = "json"
            if "qwen3" in model.lower():
                kw["think"] = bool(thinking)
            res = ollama.chat(**kw)
            msg = res.get("message", {}) if isinstance(res, dict) else getattr(res, "message", None)
            content = msg.get("content", "") if isinstance(msg, dict) else getattr(msg, "content", "")
            th = msg.get("thinking", "") if isinstance(msg, dict) else getattr(msg, "thinking", "")
            return (content or "").strip(), (th or "").strip()

        raise RuntimeError(f"Unsupported provider: {provider}")

    def chat(
        self,
        messages: List[Dict[str, str]],
        task_type: Optional[str] = None,
        tier: Optional[str] = None,
        temperature: float = 0.4,
        max_tokens: int = 1000,
        json_mode: bool = False,
        thinking: Optional[bool] = None,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        image_bytes: Optional[bytes] = None,
        image_mime: str = "image/jpeg",
        allow_ollama_fallback: bool = True,
        escalate_on_failure: bool = True,
        warn_cb: Optional[Callable[[str], None]] = None,
    ) -> RoutedResponse:
        from Brain.guards import CloudGuard

        last_user = next((m.get("content", "") for m in reversed(messages) if m.get("role") == "user"), "")
        chosen_tier = tier or self.classify_tier(last_user, task_type=task_type, has_image=bool(image_bytes))
        privacy = CloudGuard.get_privacy_mode()
        if privacy == "cloud":
            allow_ollama_fallback = False

        # Sanitize messages before any cloud provider call
        cloud_msgs = []
        for m in messages:
            c_san, _ = CloudGuard.sanitize_for_cloud(str(m.get("content", "")))
            cloud_msgs.append({**m, "content": c_san})

        tiers_to_try = [chosen_tier]
        if escalate_on_failure:
            idx = self.TIER_ORDER.index(chosen_tier)
            if idx + 1 < len(self.TIER_ORDER):
                tiers_to_try.append(self.TIER_ORDER[idx + 1])

        last_err = "No model providers configured or available."
        escalated_from: Optional[str] = None

        for t_idx, active_tier in enumerate(tiers_to_try):
            if t_idx > 0:
                escalated_from = chosen_tier
            use_thinking = bool((self._config.get("tiers") or {}).get(active_tier, {}).get("thinking", False)) if thinking is None else thinking
            # Thinking off ONLY for fast small local tier
            if active_tier == "fast":
                use_thinking = False

            cands = self._resolve_candidates(active_tier, allow_ollama=(allow_ollama_fallback and not image_bytes))
            if privacy == "local_only":
                cands = [(p, m) for (p, m) in cands if p == "ollama"]

            for prov, model_id in cands:
                if not self._breaker.is_available(prov):
                    continue
                can_use, lim_err = self._rate.can_use(prov)
                if not can_use:
                    last_err = lim_err
                    continue

                payload_msgs = messages if prov == "ollama" else cloud_msgs
                try:
                    t0 = time.perf_counter()
                    content, th = self._call_provider(
                        prov,
                        model_id,
                        payload_msgs,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        json_mode=json_mode,
                        thinking=use_thinking,
                        timeout=timeout,
                        image_bytes=image_bytes,
                        image_mime=image_mime,
                    )
                    dur_ms = max(1, int((time.perf_counter() - t0) * 1000))
                    if not content:
                        raise RuntimeError("Empty response")

                    cl = content.lower()
                    if escalate_on_failure and t_idx + 1 < len(tiers_to_try) and any(p in cl for p in _UNCERTAINTY_PHRASES):
                        last_err = "Model expressed uncertainty; escalating tier"
                        break

                    in_toks = estimate_tokens(payload_msgs)
                    out_toks = max(1, len(content) // 4)
                    toks_per_sec = round((out_toks / max(0.05, dur_ms / 1000.0)), 1)
                    saved_delta = max(0.001, round((in_toks + out_toks) * 0.0000025, 5)) if prov == "ollama" else 0.0

                    self._breaker.record_success(prov)
                    self._rate.record_call(prov, warn_cb=warn_cb)
                    slot_label = f"Slot 2 · Ollama ({model_id})" if prov == "ollama" else f"Slot 1 · {prov}:{model_id}"
                    active_slot_name = "local" if prov == "ollama" else "cloud"
                    with self._lock:
                        prev_saved = float(self._last_model_used.get("estimated_cost_saved_usd", 0.0))
                        prev_tokens = int(self._last_model_used.get("total_tokens", 0))
                        self._last_model_used = {
                            "provider": prov,
                            "model": model_id,
                            "tier": active_tier,
                            "slot": "slot2" if prov == "ollama" else "slot1",
                            "active_slot": active_slot_name,
                            "latency_ms": dur_ms,
                            "tokens_in": in_toks,
                            "tokens_out": out_toks,
                            "total_tokens": prev_tokens + in_toks + out_toks,
                            "tokens_per_sec": toks_per_sec,
                            "estimated_cost_saved_usd": round(prev_saved + saved_delta, 4),
                        }
                    try:
                        from Brain.hud_events import get_hud_bus
                        bus = get_hud_bus()
                        bus.update_hud(model_slot=slot_label, active_slot=active_slot_name)
                        if last_err and prov == "ollama" and privacy != "local_only":
                            bus.set_ticker(f"ACTIVE SLOT: LOCAL // {dur_ms}MS (Slot 1 failover: {model_id})")
                        else:
                            bus.set_ticker(f"ACTIVE SLOT: {active_slot_name.upper()} // {dur_ms}MS")
                    except Exception:
                        pass
                    try:
                        from Brain.action_log import get_action_log
                        get_action_log().record("llm_chat", {"task_type": task_type or "general", "tier": active_tier}, "T0", "success", content[:120], model_used=f"{prov}:{model_id}", duration_ms=dur_ms)
                    except Exception:
                        pass
                    return RoutedResponse(
                        content=content,
                        provider=prov,
                        model=model_id,
                        tier=active_tier,
                        thinking=th,
                        escalated_from=escalated_from,
                    )
                except Exception as exc:
                    self._breaker.record_failure(prov)
                    last_err = f"{prov}:{model_id}: {exc}"
                    continue

        # Explicit Slot 2 silent Ollama failover if all Slot 1 cloud providers failed/skipped
        if allow_ollama_fallback and privacy != "cloud" and not image_bytes:
            local_mdl = self._pick_local_ollama_model(chosen_tier)
            if local_mdl and self._provider_has_credentials("ollama"):
                try:
                    t0 = time.perf_counter()
                    content, th = self._call_provider(
                        "ollama",
                        local_mdl,
                        messages,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        json_mode=json_mode,
                        thinking=(chosen_tier == "strong") if thinking is None else thinking,
                        timeout=timeout,
                    )
                    dur_ms = max(1, int((time.perf_counter() - t0) * 1000))
                    if content:
                        in_toks = estimate_tokens(messages)
                        out_toks = max(1, len(content) // 4)
                        toks_per_sec = round((out_toks / max(0.05, dur_ms / 1000.0)), 1)
                        saved_delta = max(0.002, round((in_toks + out_toks) * 0.0000025, 5))
                        self._breaker.record_success("ollama")
                        self._rate.record_call("ollama", warn_cb=warn_cb)
                        slot_label = f"Slot 2 · Ollama ({local_mdl})"
                        with self._lock:
                            prev_saved = float(self._last_model_used.get("estimated_cost_saved_usd", 0.0))
                            prev_tokens = int(self._last_model_used.get("total_tokens", 0))
                            self._last_model_used = {
                                "provider": "ollama",
                                "model": local_mdl,
                                "tier": chosen_tier,
                                "slot": "slot2",
                                "active_slot": "local",
                                "latency_ms": dur_ms,
                                "tokens_in": in_toks,
                                "tokens_out": out_toks,
                                "total_tokens": prev_tokens + in_toks + out_toks,
                                "tokens_per_sec": toks_per_sec,
                                "estimated_cost_saved_usd": round(prev_saved + saved_delta, 4),
                            }
                        try:
                            from Brain.hud_events import get_hud_bus
                            bus = get_hud_bus()
                            bus.update_hud(model_slot=slot_label, active_slot="local")
                            bus.set_ticker(f"ACTIVE SLOT: LOCAL // {dur_ms}MS ({local_mdl})")
                        except Exception:
                            pass
                        try:
                            from Brain.action_log import get_action_log
                            get_action_log().record("llm_chat", {"task_type": task_type or "general", "tier": chosen_tier, "failover": True}, "T0", "success", content[:120], model_used=f"ollama:{local_mdl}", duration_ms=dur_ms)
                        except Exception:
                            pass
                        return RoutedResponse(
                            content=content,
                            provider="ollama",
                            model=local_mdl,
                            tier=chosen_tier,
                            thinking=th,
                            escalated_from=chosen_tier,
                        )
                except Exception as exc2:
                    last_err = f"{last_err} | slot2_ollama:{exc2}"

        return RoutedResponse(content="", provider="none", model="none", tier=chosen_tier, error=last_err, escalated_from=escalated_from)

    def stream_to_tts(
        self,
        messages: List[Dict[str, str]],
        task_type: Optional[str] = None,
        speak_fn: Optional[Callable[[str], Any]] = None,
        **kwargs,
    ) -> RoutedResponse:
        """Generate response and speak sentence-by-sentence starting on the first sentence."""
        res = self.chat(messages, task_type=task_type, **kwargs)
        if not res.content:
            return res
        speaker = speak_fn
        if speaker is None:
            try:
                from TextToSpeech.Fast_DF_TTS import speak
                speaker = speak
            except Exception:
                speaker = None
        if speaker:
            sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", res.content) if s.strip()]
            for sent in sentences:
                speaker(sent)
        return res


_router_instance: Optional[ModelRouter] = None
_latency_instance: Optional[LatencyTracker] = None
_singleton_lock = threading.Lock()


def get_model_router() -> ModelRouter:
    global _router_instance
    with _singleton_lock:
        if _router_instance is None:
            _router_instance = ModelRouter()
        return _router_instance


def get_latency_tracker() -> LatencyTracker:
    global _latency_instance
    with _singleton_lock:
        if _latency_instance is None:
            _latency_instance = LatencyTracker()
        return _latency_instance
