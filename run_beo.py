r"""
Single-Command Dev & Desktop Runner for BEO Spatial Assistant.
Usage:
    .\.venv\Scripts\python.exe run_beo.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main():
    from UI.tray_runner import main as tray_main
    tray_main()


if __name__ == "__main__":
    main()
