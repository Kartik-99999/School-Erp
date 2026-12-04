"""Background worker (G11): durable PG-backed job processing.

Run:  PYTHONPATH=. ./venv/bin/python -m app.worker.worker [--once] [--poll 1.0]
"""

from app.worker.jobs import HANDLERS, register

__all__ = ["HANDLERS", "register"]
