# ============================================================================
# FIX: Force UTF-8 stdout/stderr BEFORE any other imports touch sys.stdout.
# Prevents cp1252 UnicodeEncodeError on Windows consoles for emojis, Unicode.
# Uses reconfigure() to modify in-place (avoids closing the underlying buffer).
# ============================================================================
import sys
import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass
if sys.stderr and hasattr(sys.stderr, 'reconfigure'):
    try:
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

from beo_config import ASSISTANT_NAME
from Automations.Automation_Brain import Automation_Brain
from Tools.Simple_Automations.battery import battery_Alert
from Tools.Simple_Automations.active_window import start_window_monitor, get_current_context, log_window_change
from SpeechToText.SpeechToText_python import listen
from shared_state import ui_user_message, ui_beo_message, ui_system_message, set_beo_state, show_idle_voice_popup
import threading
import time
import atexit
import signal

# Fix Qt DPI scaling + Windows per-monitor DPI awareness so UIA, mss, and pyautogui share exact pixels
os.environ["QT_AUTO_SCREEN_SCALE_FACTOR"] = "1"
try:
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

from notification import Alert


# Adaptive Volume Control for BEO
def _init_adaptive_volume():
    """Pre-initialize adaptive volume controller at startup."""
    try:
        from Laptop_Controls.adaptive_volume import get_adaptive_volume
        avc = get_adaptive_volume()
        vol = avc.get_system_volume()
        print(f"[BEO] Adaptive volume control ready (system vol: {vol}%)")
        return avc
    except Exception as e:
        print(f"[BEO] Adaptive volume unavailable: {e}")
        return None


def clear_input():
    """Clear input.txt to reset state"""
    with open("input.txt", "w") as f:
        f.write("")
    print("[BEO] input.txt cleared")


def check_inputs():
    """Monitor input.txt for new commands and process them."""
    from SpeechToText.speech_buffer import get_speech_buffer

    buffer = get_speech_buffer()
    last_command = ""
    last_command_time = 0
    DEBOUNCE_SECONDS = 2

    while True:
        try:
            with open("input.txt", "r") as file:
                current_command = file.read().strip().lower()

            if current_command:
                current_time = time.time()

                if current_command == last_command and (current_time - last_command_time) < DEBOUNCE_SECONDS:
                    print(f"[BEO] Skipping duplicate command: {current_command}")
                    with open("input.txt", "w") as f:
                        f.write("")
                    time.sleep(0.3)
                    continue

                print(f"[BEO] Processing command: {current_command}")

                ui_user_message(current_command)
                set_beo_state("working")

                with open("input.txt", "w") as f:
                    f.write("")

                last_command = current_command
                last_command_time = current_time

                if buffer.is_cancelled():
                    print("[BEO] Command cancelled before execution")
                    continue

                Automation_Brain(current_command)

                while True:
                    reexec = buffer.consume_reexec()
                    if not reexec:
                        break
                    print(f"[BEO] Re-executing (merged): {reexec}")
                    ui_user_message(reexec)
                    set_beo_state("working")
                    last_command = reexec
                    last_command_time = time.time()
                    Automation_Brain(reexec)

                if buffer.try_complete_execution():
                    print("[BEO] Command completed. Listening...\n")
                    set_beo_state("idle")
                    show_idle_voice_popup()
                else:
                    print("[BEO] Command finished (was stopped)")

            time.sleep(0.3)

        except Exception as e:
            print(f"[BEO] Error: {e}")
            import traceback
            traceback.print_exc()
            with open("input.txt", "w") as f:
                f.write("")
            time.sleep(1)


def start_beo_threads():
    """Start BEO voice and command processing in background threads."""
    clear_input()
    _init_adaptive_volume()

    print("[BEO] Starting voice assistant...")

    try:
        from Brain.model_prewarm import prewarm_models_async
        prewarm_models_async()
        print("[BEO] LLM model pre-warming started in background...")
    except Exception as e:
        print(f"[BEO] Model pre-warming skipped: {e}")

    start_window_monitor(callback=log_window_change, interval=1.0)
    print("[BEO] Active window detection enabled")

    t1 = threading.Thread(target=listen, daemon=True)
    t2 = threading.Thread(target=check_inputs, daemon=True)
    t3 = threading.Thread(target=battery_Alert, daemon=True)
    t1.start()
    t2.start()
    t3.start()

    try:
        from telegram_bot import start_telegram_thread
        start_telegram_thread()
        print("[BEO] Telegram bot started in background")
    except Exception as e:
        print(f"[BEO] Telegram bot skipped: {e}")

    try:
        from Brain.guards import start_kill_switch
        if start_kill_switch():
            print("[BEO] Kill switch active (Ctrl+Alt+Backspace)")
    except Exception as e:
        print(f"[BEO] Kill switch skipped: {e}")

    try:
        from Brain.scheduler import start_scheduler
        start_scheduler()
        print("[BEO] Proactive scheduler active")
    except Exception as e:
        print(f"[BEO] Scheduler skipped: {e}")

    try:
        from Brain.watchers import get_watch_engine
        get_watch_engine().start()
        print("[BEO] Watch routines engine active")
    except Exception as e:
        print(f"[BEO] Watch engine skipped: {e}")

    try:
        from Brain.live_awareness import get_awareness_loop
        get_awareness_loop().start()
        print("[BEO] 8-second live awareness loop active")
    except Exception as e:
        print(f"[BEO] Live awareness skipped: {e}")

    try:
        from Brain.compaction import recover_session_state
        rec = recover_session_state()
        if rec.get("db_repaired"):
            print(f"[BEO] Repaired {rec['db_repaired']} corrupted session checkpoint(s)")
    except Exception as e:
        print(f"[BEO] Session state recovery skipped: {e}")

    try:
        from Brain.background_tasks import get_task_runner
        resumed = get_task_runner().resume_pending_tasks()
        if resumed:
            print(f"[BEO] Resumed {resumed} checkpointed background task(s)")
    except Exception as e:
        print(f"[BEO] Background task resume skipped: {e}")

    try:
        from Brain.memory_store import get_memory_store
        get_memory_store().start_clipboard_watcher(interval=2.5)
        print("[BEO] Clipboard history watcher active")
    except Exception as e:
        print(f"[BEO] Clipboard watcher skipped: {e}")

    try:
        if os.getenv("BEO_HOTKEYS_ENABLED", "1").strip().lower() in ("1", "true", "yes"):
            from SpeechToText.voice_pipeline import start_voice_hotkeys
            def _hotkey_cmd(txt: str):
                with open("input.txt", "w", encoding="utf-8") as hf:
                    hf.write(txt.strip())
            start_voice_hotkeys(on_command=_hotkey_cmd)
            print("[BEO] Global hotkeys active (PTT Ctrl+Alt+Space, Dictate RightAlt/Ctrl+Alt+D)")
    except Exception as e:
        print(f"[BEO] Voice hotkeys skipped: {e}")

    return t1, t2, t3


def beo():
    atexit.register(clear_input)

    def signal_handler(sig, frame):
        print("\n[BEO] Shutting down...")
        clear_input()
        sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)

    Alert(f"I'm {ASSISTANT_NAME.title()}, ready.")

    threads = start_beo_threads()

    if os.getenv("BEO_HUD_ENABLED", "1").strip().lower() in ("1", "true", "yes"):
        try:
            from hud_server import start_hud_server_thread
            hud_port = int(os.getenv("BEO_HUD_PORT", "8000"))
            start_hud_server_thread(
                host="127.0.0.1",
                port=hud_port,
                open_window=os.getenv("BEO_HUD_OPEN", "1").strip().lower() in ("1", "true", "yes"),
            )
            print(f"[BEO] Spatial HUD server started on http://127.0.0.1:{hud_port}")
        except Exception as _hud_err:
            print(f"[BEO] Spatial HUD skipped: {_hud_err}")

    try:
        from PyQt6.QtWidgets import QApplication
        from UI.voice_popup import create_popup as create_voice_popup, PYQT_AVAILABLE

        if PYQT_AVAILABLE:
            print("[Voice Popup] Starting...")
            app = QApplication(sys.argv)
            app.setStyle("Fusion")

            voice_popup = create_voice_popup(app)

            import UI.voice_popup as popup_module
            popup_module._voice_popup = voice_popup
            popup_module._app = app

            print("[Voice Popup] [OK] Ready (shows on wake word)")
            sys.exit(app.exec())
        else:
            print("[BEO] PyQt6 not available, running without popup")
            threads[0].join()
            threads[1].join()

    except ImportError as e:
        print(f"[BEO] Voice popup not available: {e}")
        threads[0].join()
        threads[1].join()
    except Exception as e:
        print(f"[BEO] Error starting voice popup: {e}")
        threads[0].join()
        threads[1].join()


# Backwards-compatible aliases
start_buddha_threads = start_beo_threads
buddha = beo

if __name__ == "__main__":
    beo()
