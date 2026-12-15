"""
24/7 Remote Phone Bridge (Telegram & Optional Discord) (`Brain/remote_bridge.py`).

Reads credentials securely from `SecretVault` (`keyring` + `.env` fallback):
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER_IDS`
- `DISCORD_BOT_TOKEN`, `DISCORD_ALLOWED_USER_IDS`

Capabilities:
- Strict allowlist authentication per user ID.
- Text & voice-note execution (transcribed locally with `faster-whisper` via `voice_pipeline`).
- Live desktop screenshot (`mss`) & active camera/AR snapshot capture.
- Remote Risk-Gate & Outbox approval/rejection via inline callback buttons (`approve:<id>` / `reject:<id>`).
"""

from __future__ import annotations

import asyncio
import io
import os
import threading
from typing import Any, Callable, Dict, List, Optional, Set


def _parse_id_set(raw: str) -> Set[str]:
    return {p.strip() for p in (raw or "").split(",") if p.strip()}


def _audio_bytes_to_pcm16_16k(raw_bytes: bytes) -> bytes:
    """Decode arbitrary OGG/MP3/WAV voice-note bytes to 16kHz mono PCM16 using PyAV."""
    if not raw_bytes:
        return b""
    try:
        import av
        import numpy as np

        chunks = []
        with av.open(io.BytesIO(raw_bytes)) as container:
            stream = container.streams.audio[0]
            resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
            for frame in container.decode(stream):
                for rf in resampler.resample(frame):
                    chunks.append(rf.to_ndarray().reshape(-1))
            for rf in resampler.resample(None):
                chunks.append(rf.to_ndarray().reshape(-1))
        if chunks:
            return np.concatenate(chunks).astype("<i2").tobytes()
    except Exception:
        pass
    return raw_bytes


def capture_desktop_snapshot_png() -> bytes:
    """Capture primary Windows monitor screenshot as PNG bytes via `mss`."""
    try:
        import mss
        import mss.tools

        with mss.mss() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            img = sct.grab(mon)
            return mss.tools.to_png(img.rgb, img.size)
    except Exception:
        return b""


class RemoteBridgeService:
    """Unified 24/7 Telegram + Discord Remote Phone Bridge."""

    def __init__(
        self,
        command_fn: Optional[Callable[[str], Dict[str, Any]]] = None,
        transcribe_fn: Optional[Callable[[bytes], str]] = None,
        snapshot_fn: Optional[Callable[[], bytes]] = None,
    ):
        self._command_fn = command_fn
        self._transcribe_fn = transcribe_fn
        self._snapshot_fn = snapshot_fn
        self._stop = threading.Event()
        self._threads: List[threading.Thread] = []

    def get_allowed_ids(self, platform: str) -> Set[str]:
        from Brain.integrations_loader import get_secret_vault

        vault = get_secret_vault()
        key = "TELEGRAM_ALLOWED_USER_IDS" if platform == "telegram" else "DISCORD_ALLOWED_USER_IDS"
        raw = vault.get_secret(key) or os.getenv(key, "")
        return _parse_id_set(raw)

    def is_authorized(self, platform: str, user_id: Any) -> bool:
        allowed = self.get_allowed_ids(platform)
        if not allowed:
            return False
        return str(user_id).strip() in allowed

    def _run_command(self, text: str) -> Dict[str, Any]:
        if self._command_fn is not None:
            return self._command_fn(text)
        from Brain.intent_router import get_router
        return get_router().process(text)

    def resolve_remote_approval(self, callback_data: str) -> Dict[str, Any]:
        """Handle Telegram/Discord inline button clicks (`approve:<id>` / `reject:<id>`)."""
        raw = (callback_data or "").strip()
        if ":" not in raw:
            return {"status": "error", "response": "Malformed approval callback."}
        verb, target_id = raw.split(":", 1)
        approved = verb.strip().lower() == "approve"
        target_id = target_id.strip()

        from Brain.integrations_loader import get_integration_manager
        im = get_integration_manager()
        if im.has_pending_gate(target_id):
            return im.resolve_gate(target_id, approved=approved)

        if target_id.isdigit():
            from Brain.outbox import get_outbox
            ob = get_outbox()
            oid = int(target_id)
            return ob.approve(oid) if approved else ob.reject(oid)

        return {"status": "error", "response": f"Approval target '{target_id}' is no longer pending."}

    @staticmethod
    def build_approval_buttons(gate_id: str) -> List[Dict[str, str]]:
        return [
            {"text": "Approve", "callback_data": f"approve:{gate_id}"},
            {"text": "Reject", "callback_data": f"reject:{gate_id}"},
        ]

    def handle_incoming(
        self,
        platform: str,
        user_id: Any,
        *,
        text: str = "",
        voice_bytes: Optional[bytes] = None,
        callback_data: str = "",
    ) -> Dict[str, Any]:
        if not self.is_authorized(platform, user_id):
            return {"status": "unauthorized", "response": "Unauthorized user ID."}

        if callback_data:
            res = self.resolve_remote_approval(callback_data)
            return {"status": res.get("status", "success"), "action": "approval", **res}

        cmd_text = (text or "").strip()
        if voice_bytes:
            if self._transcribe_fn is not None:
                cmd_text = (self._transcribe_fn(voice_bytes) or "").strip()
            else:
                from SpeechToText.voice_pipeline import transcribe_pcm16
                pcm = _audio_bytes_to_pcm16_16k(voice_bytes)
                cmd_text = (transcribe_pcm16(pcm, sample_rate=16000) or "").strip()
            if not cmd_text:
                return {"status": "empty", "response": "Could not transcribe voice note."}

        low = cmd_text.lower().lstrip("/")
        if low in ("snap", "screen", "screenshot", "snapshot", "desktop snapshot", "camera snapshot"):
            png = (self._snapshot_fn or capture_desktop_snapshot_png)()
            return {
                "status": "success" if png else "error",
                "action": "snapshot",
                "image_bytes": png,
                "response": "Captured snapshot." if png else "Snapshot unavailable.",
            }

        res = self._run_command(cmd_text)
        out: Dict[str, Any] = {
            "status": str(res.get("status") or "success"),
            "command": cmd_text,
            "result": res,
            "response": str(res.get("response") or "Done."),
        }
        card_id = res.get("card_id") or (f"confirm_outbox_{res['id']}" if res.get("outbox_id") or res.get("id") else "")
        if res.get("status") in ("confirmation_required", "queued_outbox") and card_id:
            out["approval_buttons"] = self.build_approval_buttons(str(res.get("card_id") or res.get("id") or card_id))
        return out

    def start(self) -> Dict[str, bool]:
        """Start Telegram (and optional Discord) polling threads if tokens exist in keyring/.env."""
        from Brain.integrations_loader import get_secret_vault

        vault = get_secret_vault()
        tg_token = vault.get_secret("TELEGRAM_BOT_TOKEN")
        dc_token = vault.get_secret("DISCORD_BOT_TOKEN")
        started = {"telegram": False, "discord": False}
        self._stop.clear()

        if tg_token and "YOUR_" not in tg_token:
            th = threading.Thread(target=self._run_telegram_loop, args=(tg_token,), daemon=True, name="beo-tg-bridge")
            self._threads.append(th)
            th.start()
            started["telegram"] = True

        if dc_token and "YOUR_" not in dc_token:
            try:
                import importlib.util
                if importlib.util.find_spec("discord"):
                    th = threading.Thread(target=self._run_discord_loop, args=(dc_token,), daemon=True, name="beo-dc-bridge")
                    self._threads.append(th)
                    th.start()
                    started["discord"] = True
            except Exception:
                pass
        return started

    def stop(self) -> None:
        self._stop.set()

    def _run_telegram_loop(self, token: str) -> None:
        try:
            from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
            from telegram.ext import Application, CallbackQueryHandler, ContextTypes, MessageHandler, filters

            bridge = self

            async def _reply_with_result(update: Update, out: Dict[str, Any]):
                if out.get("image_bytes"):
                    await update.effective_message.reply_photo(photo=io.BytesIO(out["image_bytes"]), caption=out["response"])
                    return
                btns = out.get("approval_buttons")
                markup = (
                    InlineKeyboardMarkup([[InlineKeyboardButton(b["text"], callback_data=b["callback_data"]) for b in btns]])
                    if btns
                    else None
                )
                await update.effective_message.reply_text(out.get("response", "Done."), reply_markup=markup)

            async def _on_text(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
                uid = update.effective_user.id if update.effective_user else ""
                out = await asyncio.to_thread(bridge.handle_incoming, "telegram", uid, text=update.message.text or "")
                await _reply_with_result(update, out)

            async def _on_voice(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
                uid = update.effective_user.id if update.effective_user else ""
                vf = await ctx.bot.get_file(update.message.voice.file_id)
                raw = bytes(await vf.download_as_bytearray())
                out = await asyncio.to_thread(bridge.handle_incoming, "telegram", uid, voice_bytes=raw)
                await _reply_with_result(update, out)

            async def _on_callback(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
                q = update.callback_query
                uid = update.effective_user.id if update.effective_user else ""
                out = await asyncio.to_thread(bridge.handle_incoming, "telegram", uid, callback_data=q.data or "")
                await q.answer(out.get("response", "Done.")[:180])
                await q.edit_message_text(out.get("response", "Done."))

            last_net_log = {"ts": 0.0}

            async def _on_error(_update: object, ctx: ContextTypes.DEFAULT_TYPE):
                err = getattr(ctx, "error", None)
                now = asyncio.get_running_loop().time()
                if (now - last_net_log["ts"]) >= 60.0:
                    last_net_log["ts"] = now
                    print(f"[RemoteBridge] Telegram connection error (retrying quietly): {err}")

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            app = Application.builder().token(token).build()
            app.add_handler(MessageHandler(filters.TEXT, _on_text))
            app.add_handler(MessageHandler(filters.VOICE, _on_voice))
            app.add_handler(CallbackQueryHandler(_on_callback))
            app.add_error_handler(_on_error)
            app.run_polling(stop_signals=None)
        except Exception as exc:
            print(f"[RemoteBridge] Telegram loop exited: {exc}")

    def _run_discord_loop(self, token: str) -> None:
        try:
            import discord  # type: ignore

            intents = discord.Intents.default()
            intents.message_content = True
            client = discord.Client(intents=intents)
            bridge = self

            @client.event
            async def on_message(message):
                if message.author == client.user:
                    return
                if not bridge.is_authorized("discord", message.author.id):
                    return
                out = await asyncio.to_thread(bridge.handle_incoming, "discord", message.author.id, text=message.content or "")
                await message.channel.send(out.get("response", "Done.")[:1900])

            client.run(token)
        except Exception as exc:
            print(f"[RemoteBridge] Discord loop exited: {exc}")


_bridge: Optional[RemoteBridgeService] = None
_bridge_lock = threading.Lock()


def get_remote_bridge() -> RemoteBridgeService:
    global _bridge
    with _bridge_lock:
        if _bridge is None:
            _bridge = RemoteBridgeService()
        return _bridge
