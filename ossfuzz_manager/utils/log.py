"""Uniform logging. Every line says which layer emitted it."""

from __future__ import annotations

import sys


def log(msg: str, *, tag: str = "ofm") -> None:
    print(f"[{tag}] {msg}", flush=True)


def warn(msg: str, *, tag: str = "ofm") -> None:
    print(f"[{tag}] WARNING: {msg}", file=sys.stderr, flush=True)


class OfmError(RuntimeError):
    """Anything this package refuses to do, with a reason the caller can print."""
