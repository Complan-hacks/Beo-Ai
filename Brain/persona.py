"""
Spoken Persona, Conversational Memory, Two-Beat Cadence & Dry British RP Wit for BEO.

Design goals:
- Calm, dry-witted British RP female companion (Rose voice profile).
- Rolling 12-turn conversation memory + live workspace state (`open_windows`,
  `camera_active`, `tracked_objects`, `last_tool_result`).
- Two-beat tool cadence:
  - Beat 1 (<250ms): quiet 1-3 word filler ("Let me check.", "Checking.", "One sec.")
  - Beat 2: natural 1-sentence LLM reaction grounded in structured tool output.
- Never read markdown symbols, bullet lists, or JSON payloads aloud.
"""

from __future__ import annotations

import json
import random
import re
import threading
from collections import deque
from typing import Any, Callable, Dict, List, Optional, Sequence

SYSTEM_PERSONA_PROMPT = (
    "You are BEO, a calm, dry-witted British female AI companion sitting across the desk. "
    "Speak with quiet confidence, warmth, and subtle dry British humour—never sycophantic, loud, or robotic. "
    "RULES FOR SPEECH: "
    "1) Keep every reply to 1-2 short natural spoken sentences. "
    "2) Never use filler openers like 'Sure!', 'Certainly!', 'Of course!', 'Happy to help!', or 'As an AI'. "
    "3) Never repeat or paraphrase the user's words back like a command macro, and never ask vague macro-bot prompts like 'Not sure what you need. Be more specific.' "
    "4) Zero markdown, asterisks, backticks, bullet points, or JSON syntax—floating HUD windows show details while you give the sharp spoken takeaway. "
    "5) Use your recent conversation turns and live workspace/camera state naturally."
)

FAST_ACK_PHRASES = (
    "Let me check.",
    "Checking.",
    "One sec.",
)


# ============================================================================
# ROLLING 12-TURN CONVERSATION MEMORY + WORKSPACE STATE
# ============================================================================

class ConversationMemory:
    """Thread-safe rolling 12-turn conversation buffer + latest tool result."""

    def __init__(self, max_turns: int = 12) -> None:
        self._lock = threading.RLock()
        self._max_turns = max(1, int(max_turns))
        self._messages: deque[Dict[str, str]] = deque(maxlen=self._max_turns * 2)
        self._last_tool_result: Optional[Dict[str, Any]] = None

    def record_turn(
        self,
        user_text: str,
        assistant_text: str,
        tool_event: Optional[Dict[str, Any]] = None,
    ) -> None:
        u = (user_text or "").strip()
        a = (assistant_text or "").strip()
        with self._lock:
            if u:
                self._messages.append({"role": "user", "content": u})
            if a:
                self._messages.append({"role": "assistant", "content": a})
            if tool_event is not None:
                self._last_tool_result = dict(tool_event)

    def record_tool_event(
        self,
        tool_name: str,
        summary: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        with self._lock:
            self._last_tool_result = {
                "tool": str(tool_name),
                "summary": str(summary)[:320],
                "data": dict(payload or {}),
            }

    def get_history(self, limit_turns: int = 12) -> List[Dict[str, str]]:
        max_msgs = max(2, min(self._max_turns, int(limit_turns)) * 2)
        with self._lock:
            items = list(self._messages)
        return items[-max_msgs:]

    def get_last_tool_result(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            return dict(self._last_tool_result) if self._last_tool_result else None

    def clear(self) -> None:
        with self._lock:
            self._messages.clear()
            self._last_tool_result = None


_conv_memory: Optional[ConversationMemory] = None
_conv_lock = threading.Lock()


def get_conversation_memory() -> ConversationMemory:
    global _conv_memory
    with _conv_lock:
        if _conv_memory is None:
            _conv_memory = ConversationMemory(max_turns=12)
        return _conv_memory


def record_turn(
    user_text: str,
    assistant_text: str,
    tool_event: Optional[Dict[str, Any]] = None,
) -> None:
    get_conversation_memory().record_turn(user_text, assistant_text, tool_event=tool_event)


def get_workspace_state() -> Dict[str, Any]:
    """Snapshot live HUD open windows, camera AR targets, and last tool result."""
    open_windows: List[Dict[str, Any]] = []
    camera_active = False
    try:
        from Brain.hud_events import get_hud_bus
        snap = get_hud_bus().get_snapshot()
        camera_active = bool(snap.get("hud", {}).get("camera_live", False))
        for card in snap.get("cards", []):
            if not card.get("minimized"):
                open_windows.append({
                    "id": card.get("id", ""),
                    "type": card.get("card_type", "glance"),
                    "title": card.get("title", ""),
                })
    except Exception:
        pass

    tracked_objects: List[str] = []
    boxed_labels: List[str] = []
    try:
        from Brain.vision_ar import get_vision_ar
        vst = get_vision_ar().get_state()
        camera_active = camera_active or bool(vst.get("camera_live", False))
        tracked_objects = list(vst.get("targets") or [])
        boxed_labels = [str(b.get("label", "")) for b in (vst.get("boxes") or []) if b.get("label")]
    except Exception:
        pass

    return {
        "open_windows": open_windows,
        "camera_active": camera_active,
        "tracked_objects": tracked_objects,
        "boxed_labels": boxed_labels,
        "last_tool_result": get_conversation_memory().get_last_tool_result(),
    }


def _call_persona_llm(
    messages: List[Dict[str, str]],
    *,
    temperature: float = 0.65,
    max_tokens: int = 160,
    chat_fn: Optional[Callable[..., Any]] = None,
) -> str:
    if chat_fn is not None:
        res = chat_fn(messages)
        if isinstance(res, str):
            return res.strip()
        if hasattr(res, "content") and not getattr(res, "error", None):
            return str(res.content or "").strip()
        if isinstance(res, dict) and not res.get("error"):
            return str(res.get("content") or "").strip()
        return ""

    # Use unified ModelRouter when configured (cloud Gemini / Groq / OpenRouter -> Ollama)
    try:
        from Brain.llm_client import has_cloud_provider
        from Brain.router import get_model_router

        if has_cloud_provider():
            resp = get_model_router().chat(
                messages,
                task_type="chat",
                tier="fast",
                temperature=temperature,
                max_tokens=max_tokens,
            )
            if not resp.error and resp.content:
                return resp.content.strip()
    except Exception:
        pass

    try:
        from Brain.llm_client import chat as llm_chat, has_cloud_provider
        if has_cloud_provider():
            resp = llm_chat(
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                thinking=False,
                allow_ollama_fallback=True,
            )
            if not resp.error and resp.content:
                return resp.content.strip()
    except Exception:
        pass
    return ""


def _clean_spoken_sentences(text: str, max_sentences: int = 3) -> str:
    cleaned = strip_for_speech(text)
    cleaned = re.sub(r"<think>.*?</think>", "", cleaned, flags=re.DOTALL).strip()
    cleaned = re.sub(r"^(?:sure|certainly|of course|absolutely)[,!.]?\s*", "", cleaned, flags=re.IGNORECASE).strip()
    if not cleaned:
        return ""
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if s.strip()]
    if len(sents) > max_sentences:
        return " ".join(sents[:max_sentences])
    return cleaned


def _offline_british_fallback(user_input: str, ws: Dict[str, Any]) -> str:
    low = (user_input or "").strip().lower()
    tracked = ws.get("tracked_objects") or []
    cam_on = bool(ws.get("camera_active"))

    if any(g in low for g in ("good evening", "evening")):
        return "Evening. Go on then—what have you got?"
    if any(g in low for g in ("good morning", "morning")):
        return "Morning. Tea sorted, or straight into it?"
    if re.search(r"\b(?:hi|hello|hey)\b", low) and len(low.split()) <= 6:
        return "Here. What are we looking at?"
    if any(p in low for p in ("how do you feel", "how are you", "feel about", "point at stuff")):
        if cam_on and tracked:
            return f"Pretty sharp, considering I've got eyes on {format_list_natural(tracked)}."
        if cam_on:
            return "Camera's warm, eyes are open. Give me something to lock onto."
        return "Steady as ever. Need a hand with something?"
    if cam_on and tracked and any(w in low for w in ("that", "nice", "cool", "awesome", "great")):
        return f"Clean lock on {format_list_natural(tracked)}. What's next?"
    return "Go on—what's next on the desk?"


def converse_with_beo(
    user_input: str,
    *,
    extra_context: str = "",
    chat_fn: Optional[Callable[..., Any]] = None,
) -> str:
    """
    LLM-first conversational response using rolling 12-turn memory and live workspace state.
    Falls back to dry British RP wit offline — never returns canned macro-bot refusals.
    """
    mem = get_conversation_memory()
    ws = get_workspace_state()
    live_ctx = ""
    try:
        from Brain.live_context import get_awareness_loop
        live_ctx = get_awareness_loop().build_live_context_block()
    except Exception:
        live_ctx = ""

    state_summary = json.dumps(ws, ensure_ascii=False)
    sys_msg = SYSTEM_PERSONA_PROMPT + f"\n\n<workspace_state>\n{state_summary}\n</workspace_state>"
    if live_ctx:
        sys_msg += f"\n{live_ctx}"
    if extra_context:
        sys_msg += f"\n\n<context>\n{extra_context}\n</context>"

    messages: List[Dict[str, str]] = [{"role": "system", "content": sys_msg}]
    messages.extend(mem.get_history(limit_turns=12))
    messages.append({"role": "user", "content": user_input})

    raw_reply = _call_persona_llm(messages, temperature=0.65, max_tokens=150, chat_fn=chat_fn)
    reply = _clean_spoken_sentences(raw_reply, max_sentences=3)
    if not reply:
        reply = _offline_british_fallback(user_input, ws)

    mem.record_turn(user_input, reply)
    return reply


def react_to_tool_result(
    user_input: str,
    tool_name: str,
    tool_result: Any,
    *,
    fallback_line: str = "",
    chat_fn: Optional[Callable[..., Any]] = None,
) -> str:
    """
    Beat 2 of the two-beat cadence: pass structured tool outcome to the LLM so Beo reacts
    naturally in 1 crisp British sentence while recording the tool event into memory.
    """
    mem = get_conversation_memory()
    ws = get_workspace_state()

    if isinstance(tool_result, dict):
        compact = {k: v for k, v in tool_result.items() if k not in ("raw", "image_b64", "html", "stdout")}
        result_str = json.dumps(compact, ensure_ascii=False, default=str)[:700]
    else:
        result_str = str(tool_result)[:700]

    sys_msg = (
        SYSTEM_PERSONA_PROMPT
        + "\n\nRespond to the completed tool result in ONE crisp, natural spoken sentence (3-18 words max) "
        "with dry British charm. Never say 'tool completed' or repeat raw JSON."
        + f"\n<workspace_state>\n{json.dumps(ws, ensure_ascii=False)}\n</workspace_state>"
    )
    messages: List[Dict[str, str]] = [{"role": "system", "content": sys_msg}]
    messages.extend(mem.get_history(limit_turns=6))
    messages.append(
        {
            "role": "user",
            "content": f"User said: {user_input}\nTool `{tool_name}` completed with outcome: {result_str}\nGive your spoken reaction:",
        }
    )

    raw_reply = _call_persona_llm(messages, temperature=0.55, max_tokens=90, chat_fn=chat_fn)
    reply = _clean_spoken_sentences(raw_reply, max_sentences=3)
    if not reply:
        reply = strip_for_speech(fallback_line) or "Done."

    mem.record_turn(
        user_input,
        reply,
        tool_event={"tool": tool_name, "summary": reply, "result": result_str[:240]},
    )
    return reply


def pick_immediate_ack(intent_hint: str = "") -> str:
    low = (intent_hint or "").lower()
    if any(k in low for k in ("largest", "folder", "scan", "disk", "size")):
        return "One sec. On it."
    if any(k in low for k in ("3d", "model", "viewer", "mesh")):
        return "Checking."
    if any(k in low for k in ("camera", "highlight", "vision", "ar", "box")):
        return "Let me check."
    if any(k in low for k in ("inbox", "email", "mail", "calendar", "check", "search")):
        return "Let me check."
    return random.choice(FAST_ACK_PHRASES)


def format_list_natural(items: Sequence[str]) -> str:
    clean = [str(x).strip() for x in items if str(x).strip()]
    if not clean:
        return ""
    if len(clean) == 1:
        return clean[0]
    if len(clean) == 2:
        return f"{clean[0]} and {clean[1]}"
    return f"{', '.join(clean[:-1])}, and {clean[-1]}"


def strip_for_speech(text: str) -> str:
    """Strip markdown formatting, URLs, and raw JSON syntax before speaking aloud."""
    t = re.sub(r"```[\s\S]*?```", " ", text or "")
    t = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", t)
    t = re.sub(r"[{}\[\]]", " ", t)
    t = re.sub(r"[`*_>#~|]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def witty_camera_open_line() -> str:
    return "No 'please'? Fine, go on. Camera's on."


def witty_camera_close_line() -> str:
    return "Camera off. Back to dark."


def witty_highlight_line(targets: List[str], incremental: bool = False, added: Optional[List[str]] = None) -> str:
    n = len(targets)
    if incremental and added:
        added_str = format_list_natural(added)
        count_word = {2: "Both", 3: "All three", 4: "All four", 5: "All five"}.get(n, f"All {n}")
        return f"{count_word} now—{added_str} joined the party."
    if n == 1:
        return f"Boxed {targets[0]}."
    if n == 2:
        return f"Two for two. {targets[0].capitalize()} and {targets[1]}."
    if n == 3:
        return f"Three for three. {targets[0].capitalize()}, {targets[1]}, and your {targets[2]}."
    return f"Tracking {format_list_natural(targets)}."
