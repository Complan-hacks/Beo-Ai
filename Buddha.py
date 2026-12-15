"""Backwards-compatible entrypoint launcher forwarding to Beo.py."""

from Beo import beo, start_beo_threads, start_buddha_threads, buddha  # noqa: F401

if __name__ == "__main__":
    beo()
