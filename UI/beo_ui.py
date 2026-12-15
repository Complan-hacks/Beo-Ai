"""
BEO Holographic UI - Sci-Fi Interface
A floating popup that displays BEO conversations with animated orb state effects.
"""

import os
import sys
import time
import threading
from typing import Optional
from dataclasses import dataclass
from enum import Enum

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from beo_config import ASSISTANT_NAME, WAKE_WORD, ORB_STATE_COLORS, get_orb_color

try:
    from PyQt6.QtWidgets import (
        QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
        QLabel, QScrollArea, QFrame, QGraphicsDropShadowEffect
    )
    from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QPoint
    from PyQt6.QtGui import QFont, QColor, QPainter, QRadialGradient, QPen, QBrush
    PYQT_AVAILABLE = True
except ImportError:
    PYQT_AVAILABLE = False
    print("[BEO UI] PyQt6 not installed. Run: pip install PyQt6")


class BeoState(Enum):
    IDLE = "idle"
    LISTENING = "listening"
    WORKING = "working"
    PROCESSING = "processing"
    SPEAKING = "speaking"
    ERROR = "error"


@dataclass
class ChatMessage:
    role: str  # "user", "beo", "buddha", "system", "tool"
    content: str
    timestamp: float = None

    def __post_init__(self):
        if self.timestamp is None:
            self.timestamp = time.time()


class Colors:
    BG_DARK = "#0a0e17"
    BG_PANEL = "#0d1321"
    BG_CARD = "#141b2d"

    CYAN = "#00d4ff"
    CYAN_GLOW = "#00d4ff40"
    PURPLE = "#a855f7"
    PURPLE_GLOW = "#a855f740"
    PINK = "#ec4899"
    ORANGE = "#f97316"
    GREEN = "#22c55e"

    TEXT_PRIMARY = "#e2e8f0"
    TEXT_SECONDARY = "#94a3b8"
    TEXT_MUTED = "#64748b"

    GRADIENT_PRIMARY = ("#00d4ff", "#a855f7")
    GRADIENT_ACTIVE = ("#22c55e", "#00d4ff")
    GRADIENT_WARM = ("#f97316", "#ec4899")


class BeoOrb(QWidget):
    """Animated holographic orb that indicates BEO's state."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(80, 80)
        self._state = BeoState.IDLE
        self._pulse_value = 0.0
        self._rotation = 0.0

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._animate)
        self._timer.start(30)

    def set_state(self, state: BeoState):
        self._state = state
        self.update()

    def _animate(self):
        self._pulse_value = (self._pulse_value + 0.05) % (2 * 3.14159)
        self._rotation = (self._rotation + 2) % 360
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        center_x = self.width() // 2
        center_y = self.height() // 2

        import math
        pulse = 0.5 + 0.5 * math.sin(self._pulse_value)

        base_hex = get_orb_color(self._state.value)
        color1 = QColor(base_hex)
        color2 = color1.darker(125)
        outer_glow = QColor(base_hex)

        if self._state != BeoState.IDLE:
            for i in range(3):
                ring_alpha = int(80 * (1 - i * 0.3) * pulse)
                ring_size = 35 + i * 8 + pulse * 5
                outer_glow.setAlpha(ring_alpha)
                painter.setPen(QPen(outer_glow, 2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(QPoint(center_x, center_y), int(ring_size), int(ring_size))

        gradient = QRadialGradient(center_x, center_y, 30)
        gradient.setColorAt(0, color1)
        gradient.setColorAt(0.7, color2)
        gradient.setColorAt(1, QColor(color2.red(), color2.green(), color2.blue(), 50))

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(gradient))
        painter.drawEllipse(QPoint(center_x, center_y), 25, 25)

        core_gradient = QRadialGradient(center_x - 5, center_y - 5, 15)
        core_gradient.setColorAt(0, QColor(255, 255, 255, 200))
        core_gradient.setColorAt(1, QColor(255, 255, 255, 0))
        painter.setBrush(QBrush(core_gradient))
        painter.drawEllipse(QPoint(center_x, center_y), 15, 15)


class MessageWidget(QFrame):
    """Individual chat message with styling."""

    def __init__(self, message: ChatMessage, parent=None):
        super().__init__(parent)
        self.message = message
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(4)

        role_label = QLabel(self._get_role_display())
        role_label.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        role_label.setStyleSheet(f"color: {self._get_role_color()}; background: transparent;")

        content_label = QLabel(self.message.content)
        content_label.setFont(QFont("Segoe UI", 10))
        content_label.setWordWrap(True)
        content_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse |
            Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
        content_label.setOpenExternalLinks(True)
        content_label.setStyleSheet(f"color: {Colors.TEXT_PRIMARY}; background: transparent; line-height: 1.4;")

        layout.addWidget(role_label)
        layout.addWidget(content_label)

        self.setStyleSheet(f"""
            MessageWidget {{
                background: {self._get_bg_color()};
                border-radius: 12px;
                border-left: 3px solid {self._get_role_color()};
            }}
        """)

        shadow = QGraphicsDropShadowEffect()
        shadow.setBlurRadius(20)
        shadow.setColor(QColor(self._get_role_color()))
        shadow.setOffset(0, 0)
        self.setGraphicsEffect(shadow)

    def _get_role_display(self) -> str:
        mapping = {
            "user": "YOU",
            "beo": ASSISTANT_NAME,
            "buddha": ASSISTANT_NAME,
            "system": "SYSTEM",
            "tool": "TOOL RESULT",
        }
        return mapping.get(self.message.role, self.message.role.upper())

    def _get_role_color(self) -> str:
        mapping = {
            "user": Colors.CYAN,
            "beo": Colors.PURPLE,
            "buddha": Colors.PURPLE,
            "system": Colors.TEXT_MUTED,
            "tool": Colors.GREEN,
        }
        return mapping.get(self.message.role, Colors.TEXT_PRIMARY)

    def _get_bg_color(self) -> str:
        mapping = {
            "user": "#0d2137",
            "beo": "#1a0d2e",
            "buddha": "#1a0d2e",
            "system": "#1a1a1a",
            "tool": "#0d2d1a",
        }
        return mapping.get(self.message.role, Colors.BG_CARD)


class BeoWindow(QMainWindow):
    """Main BEO floating window."""

    message_received = pyqtSignal(str, str)
    state_changed = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._messages = []
        self._setup_window()
        self._setup_ui()
        self._connect_signals()

    def _setup_window(self):
        self.setWindowTitle(ASSISTANT_NAME)
        self.setFixedSize(420, 600)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint |
            Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        screen = QApplication.primaryScreen().geometry()
        self.move(screen.width() - 440, screen.height() - 650)

    def _setup_ui(self):
        central = QWidget()
        self.setCentralWidget(central)

        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(15, 15, 15, 15)
        main_layout.setSpacing(10)

        self.bg_frame = QFrame()
        self.bg_frame.setStyleSheet(f"""
            QFrame {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 {Colors.BG_DARK},
                    stop:0.5 {Colors.BG_PANEL},
                    stop:1 {Colors.BG_DARK}
                );
                border-radius: 20px;
                border: 1px solid {Colors.CYAN}40;
            }}
        """)

        frame_layout = QVBoxLayout(self.bg_frame)
        frame_layout.setContentsMargins(15, 15, 15, 15)
        frame_layout.setSpacing(15)

        header = QHBoxLayout()
        self.orb = BeoOrb()
        header.addWidget(self.orb)

        title_layout = QVBoxLayout()
        title = QLabel(ASSISTANT_NAME)
        title.setFont(QFont("Segoe UI", 18, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {Colors.CYAN}; background: transparent;")

        self.status_label = QLabel("● IDLE")
        self.status_label.setFont(QFont("Segoe UI", 10))
        self.status_label.setStyleSheet(f"color: {get_orb_color('idle')}; background: transparent;")

        title_layout.addWidget(title)
        title_layout.addWidget(self.status_label)
        header.addLayout(title_layout, 1)

        close_btn = QLabel("✕")
        close_btn.setFont(QFont("Segoe UI", 14))
        close_btn.setStyleSheet(f"color: {Colors.TEXT_MUTED}; background: transparent; padding: 5px;")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.mousePressEvent = lambda e: self.hide()
        header.addWidget(close_btn)

        frame_layout.addLayout(header)

        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet(
            f"background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 transparent, stop:0.5 {Colors.CYAN}, stop:1 transparent);"
        )
        frame_layout.addWidget(sep)

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setStyleSheet(f"""
            QScrollArea {{ background: transparent; border: none; }}
            QScrollBar:vertical {{ background: {Colors.BG_DARK}; width: 8px; border-radius: 4px; }}
            QScrollBar::handle:vertical {{ background: {Colors.CYAN}60; border-radius: 4px; min-height: 30px; }}
            QScrollBar::handle:vertical:hover {{ background: {Colors.CYAN}; }}
        """)

        self.chat_widget = QWidget()
        self.chat_layout = QVBoxLayout(self.chat_widget)
        self.chat_layout.setContentsMargins(0, 0, 0, 0)
        self.chat_layout.setSpacing(10)
        self.chat_layout.addStretch()

        self.scroll_area.setWidget(self.chat_widget)
        frame_layout.addWidget(self.scroll_area, 1)

        footer = QLabel(f"Say '{WAKE_WORD}' to wake me up")
        footer.setFont(QFont("Segoe UI", 9))
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        footer.setStyleSheet(f"color: {Colors.TEXT_MUTED}; background: transparent;")
        frame_layout.addWidget(footer)

        main_layout.addWidget(self.bg_frame)

        shadow = QGraphicsDropShadowEffect()
        shadow.setBlurRadius(40)
        shadow.setColor(QColor(0, 212, 255, 80))
        shadow.setOffset(0, 0)
        self.bg_frame.setGraphicsEffect(shadow)

    def _connect_signals(self):
        self.message_received.connect(self._add_message)
        self.state_changed.connect(self._update_state)

    def _add_message(self, role: str, content: str):
        msg = ChatMessage(role=role, content=content)
        self._messages.append(msg)
        widget = MessageWidget(msg)
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, widget)
        QTimer.singleShot(50, lambda: self.scroll_area.verticalScrollBar().setValue(
            self.scroll_area.verticalScrollBar().maximum()
        ))

    def _update_state(self, state_name: str):
        state_map = {
            "idle": BeoState.IDLE,
            "listening": BeoState.LISTENING,
            "working": BeoState.WORKING,
            "processing": BeoState.WORKING,
            "speaking": BeoState.SPEAKING,
            "error": BeoState.ERROR,
        }
        state = state_map.get((state_name or "idle").lower(), BeoState.IDLE)
        self.orb.set_state(state)

        status_text = {
            BeoState.IDLE: "● IDLE",
            BeoState.LISTENING: "● LISTENING",
            BeoState.WORKING: "● WORKING",
            BeoState.PROCESSING: "● WORKING",
            BeoState.SPEAKING: "● SPEAKING",
            BeoState.ERROR: "● ERROR",
        }
        self.status_label.setText(status_text[state])
        self.status_label.setStyleSheet(f"color: {get_orb_color(state.value)}; background: transparent;")

    def add_message(self, role: str, content: str):
        self.message_received.emit(role, content)

    def set_state(self, state: str):
        self.state_changed.emit(state)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if hasattr(self, "_drag_pos"):
            self.move(event.globalPosition().toPoint() - self._drag_pos)


_beo_window: Optional[BeoWindow] = None
_app: Optional[QApplication] = None
_ui_thread: Optional[threading.Thread] = None


def _run_ui():
    global _beo_window, _app
    _app = QApplication(sys.argv)
    _app.setStyle("Fusion")
    _beo_window = BeoWindow()
    _beo_window.show()
    _app.exec()


def start_beo_ui():
    global _ui_thread
    if not PYQT_AVAILABLE:
        print("[BEO UI] PyQt6 not available. Install with: pip install PyQt6")
        return False
    if _ui_thread is not None and _ui_thread.is_alive():
        print("[BEO UI] Already running")
        return True
    _ui_thread = threading.Thread(target=_run_ui, daemon=True)
    _ui_thread.start()
    for _ in range(50):
        if _beo_window is not None:
            print("[BEO UI] Started successfully")
            return True
        time.sleep(0.1)
    print("[BEO UI] Failed to start")
    return False


def add_message(role: str, content: str):
    if _beo_window is not None:
        _beo_window.add_message(role, content)


def set_state(state: str):
    if _beo_window is not None:
        _beo_window.set_state(state)


def is_running() -> bool:
    return _beo_window is not None and _ui_thread is not None and _ui_thread.is_alive()


# Backwards-compatible aliases
BuddhaState = BeoState
BuddhaOrb = BeoOrb
BuddhaWindow = BeoWindow
start_buddha_ui = start_beo_ui
JarvisWindow = BeoWindow
start_jarvis_ui = start_beo_ui
