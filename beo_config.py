"""Centralized configuration for BEO personal assistant."""

import os
from dotenv import load_dotenv

load_dotenv()

# Assistant identity (read BEO_NAME first, fall back to BUDDHA_NAME, default BEO)
ASSISTANT_NAME = (os.getenv("BEO_NAME") or os.getenv("BUDDHA_NAME") or "BEO").strip() or "BEO"

# LLM provider & models
LLM_PROVIDER = (os.getenv("BEO_LLM_PROVIDER") or os.getenv("BUDDHA_LLM_PROVIDER") or "auto").strip().lower()
GEMINI_MODEL = (os.getenv("BEO_GEMINI_MODEL") or os.getenv("BUDDHA_GEMINI_MODEL") or "gemini-flash-lite-latest").strip()
GEMINI_VISION_MODEL = (os.getenv("BEO_GEMINI_VISION_MODEL") or os.getenv("BUDDHA_GEMINI_VISION_MODEL") or "gemini-flash-lite-latest").strip()
OPENROUTER_MODEL = (os.getenv("BEO_OPENROUTER_MODEL") or os.getenv("BUDDHA_OPENROUTER_MODEL") or "nvidia/nemotron-3-nano-30b-a3b:free").strip()
FAST_MODEL = (os.getenv("BEO_FAST_MODEL") or os.getenv("BUDDHA_FAST_MODEL") or "qwen2.5:1.5b").strip()
DEEP_MODEL = (os.getenv("BEO_DEEP_MODEL") or os.getenv("BUDDHA_DEEP_MODEL") or "qwen2.5:1.5b").strip()

# How BEO addresses the user
ADDRESS_AS = (os.getenv("BEO_ADDRESS_AS") or os.getenv("BUDDHA_ADDRESS_AS") or "Abhinav").strip() or "Abhinav"

# Primary wake word and recognizer misheard variants (matched case-insensitively)
WAKE_WORD = (os.getenv("BEO_WAKE_WORD") or os.getenv("BUDDHA_WAKE_WORD") or "hey beo").strip() or "hey beo"

WAKE_PREFIXES = ("hey", "hay", "hi", "ok", "okay", "hello")
WAKE_CORE_VARIANTS = ("beo", "bayo", "beyo", "baio", "b o", "be o", "bee oh", "bey oh", "b e o", "beau", "veo")
# Common everyday words ("bio", "bayou", "bo") are ONLY accepted when preceded by hey/hay/hi/ok/okay/hello
WAKE_PREFIX_ONLY_VARIANTS = ("bio", "bayou", "bo", "be you")

WAKE_PHRASES = [
    *(f"{prefix} {variant}" for prefix in WAKE_PREFIXES for variant in (*WAKE_CORE_VARIANTS, *WAKE_PREFIX_ONLY_VARIANTS)),
    *WAKE_CORE_VARIANTS,
]

# Stop/cancel phrases to interrupt active tasks/speech (case-insensitive)
STOP_PHRASES = list(dict.fromkeys([
    "beo stop",
    "hey beo stop",
    "beo cancel",
    *(f"{variant} stop" for variant in WAKE_CORE_VARIANTS),
    *(f"{variant} cancel" for variant in WAKE_CORE_VARIANTS),
    *(f"{variant} halt" for variant in WAKE_CORE_VARIANTS),
    *(f"{variant} abort" for variant in WAKE_CORE_VARIANTS),
    *(f"{variant} shut up" for variant in WAKE_CORE_VARIANTS),
    *(f"{prefix} {variant} stop" for prefix in WAKE_PREFIXES for variant in (*WAKE_CORE_VARIANTS, *WAKE_PREFIX_ONLY_VARIANTS)),
    *(f"{prefix} {variant} cancel" for prefix in WAKE_PREFIXES for variant in (*WAKE_CORE_VARIANTS, *WAKE_PREFIX_ONLY_VARIANTS)),
]))

# Default location and user profile for personalization
DEFAULT_LOCATION = (os.getenv("BEO_LOCATION") or os.getenv("BUDDHA_LOCATION") or "Kochi, Kerala, India").strip()
DEFAULT_LAT = float(os.getenv("BEO_LAT") or os.getenv("BUDDHA_LAT") or "9.9312")
DEFAULT_LON = float(os.getenv("BEO_LON") or os.getenv("BUDDHA_LON") or "76.2673")

USER_PROFILE = {
    "name": ADDRESS_AS,
    "full_name": "Abhinav Abhilash",
    "city": "Kochi",
    "education": "first year BCA student at Jain University Kochi",
    "role": "fullstack ai developer",
    "os": "Windows 11",
    "interests": "building AI and websites",
    "hobbies": "Coding, playing games (Minecraft, Valorant, Roblox)",
    "favorite_songs": ["Rehbarra", "Naina by Aayu"],
    "language": "English",
}

# UI Orb State Colours (single source of truth for VoicePopup + BeoOrb)
ORB_STATE_COLORS = {
    "idle": "#3b82f6",       # blue
    "listening": "#06b6d4",  # cyan
    "working": "#f59e0b",    # amber
    "speaking": "#22c55e",   # green
    "error": "#ef4444",      # red
}


def get_orb_color(state: str) -> str:
    """Resolve orb hex color from ORB_STATE_COLORS, mapping aliases like 'processing' -> 'working'."""
    key = (state or "idle").strip().lower()
    if key == "processing":
        key = "working"
    return ORB_STATE_COLORS.get(key, ORB_STATE_COLORS["idle"])
