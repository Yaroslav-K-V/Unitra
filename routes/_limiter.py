"""Shared Flask-Limiter instance.

A single Limiter is created here so every blueprint can import it without
circular dependencies.  The storage is in-memory (default) which is fine for
a single-process desktop app — it resets on restart.

Key rate limits (per remote address):
  • /run-tests          — 20 / minute   (runs pytest, heavy I/O)
  • /generate-ai-stream — 10 / minute   (LLM calls, cost + latency)
  • /generate           — 10 / minute   (same reason)
  • /api/flows (POST)   — 60 / minute   (JSON write, lightweight but guarded)
  • global default      — 200 / minute  (generous; this is a local desktop tool)
"""

from __future__ import annotations

from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

limiter = Limiter(
    key_func=get_remote_address,
    default_limits=["200 per minute"],
    # In-memory storage is enough for a single-process desktop app.
    storage_uri="memory://",
)
