r"""
Typed-input test mode (no microphone required) for BEO.

Usage:
    .\.venv\Scripts\python.exe typed_cli.py --cmd "show outbox"
    .\.venv\Scripts\python.exe typed_cli.py --no-tts
"""

from __future__ import annotations

import argparse
import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def run_typed_command(text: str, no_tts: bool = True) -> dict:
    from SpeechToText.speech_buffer import get_speech_buffer
    from Brain.task_queue import TaskExecutor
    import Brain.intent_router as ir_mod

    buf = get_speech_buffer()
    orig_speak_async = ir_mod.speak_async
    orig_show_popup = ir_mod.show_results_in_popup
    orig_tts_speak = None
    _tts_mod = None
    if no_tts:
        ir_mod.speak_async = lambda *args, **kwargs: None  # type: ignore[assignment]
        ir_mod.show_results_in_popup = lambda *args, **kwargs: None  # type: ignore[assignment]
        try:
            from TextToSpeech import Fast_DF_TTS as _tts_mod
            orig_tts_speak = _tts_mod.speak
            _tts_mod.speak = lambda *args, **kwargs: None  # type: ignore[assignment]
        except Exception:
            _tts_mod = None

    try:
        if buf.is_stop_command(text):
            buf.force_stop()
            return {"status": "stopped", "intent": "STOP", "response": "Stopped and cleared pending state."}

        router = ir_mod.get_router()
        return TaskExecutor(router.process).process_input(text)
    finally:
        if no_tts:
            ir_mod.speak_async = orig_speak_async
            ir_mod.show_results_in_popup = orig_show_popup
            if _tts_mod is not None and orig_tts_speak is not None:
                _tts_mod.speak = orig_tts_speak


def main() -> int:
    parser = argparse.ArgumentParser(description="BEO typed-input CLI (no microphone)")
    parser.add_argument("--cmd", "-c", help="Run a single typed command and exit")
    parser.add_argument("--dry-run", action="store_true", help="Prepend 'dry run ' without executing external tools")
    parser.add_argument("--no-tts", action="store_true", help="Suppress spoken audio & UI popups")
    args = parser.parse_args()

    if args.cmd:
        cmd_text = args.cmd.strip()
        if args.dry_run and not cmd_text.lower().startswith("dry run "):
            cmd_text = f"dry run {cmd_text}"
        res = run_typed_command(cmd_text, no_tts=args.no_tts)
        print(res.get("response") or res)
        return 0

    print("BEO typed-input mode (type 'exit' or 'quit' to stop; no microphone needed).")
    while True:
        try:
            line = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        if line.lower() in ("exit", "quit"):
            break
        if args.dry_run and not line.lower().startswith("dry run "):
            line = f"dry run {line}"
        res = run_typed_command(line, no_tts=args.no_tts)
        print("beo>", res.get("response") or res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
