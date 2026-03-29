"""Event collector — bridge between the mitmproxy addon and the web server"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any


class EventCollector:
    """Thread-safe event collector.

    The addon's stream callback runs in mitmproxy's thread,
    so events are dispatched to the asyncio event loop via call_soon_threadsafe.
    """

    def __init__(self, log_path: Path, loop: asyncio.AbstractEventLoop) -> None:
        self._events: list[dict[str, Any]] = []
        self._log_file = open(log_path, "a", encoding="utf-8")
        self._loop = loop
        self._subscribers: list[asyncio.Queue[dict[str, Any]]] = []

    def emit(self, event: dict[str, Any]) -> None:
        """Emit an event from any thread (thread-safe)."""
        # Write JSONL log (synchronous, runs in the calling thread)
        self._log_file.write(json.dumps(event, ensure_ascii=False) + "\n")
        self._log_file.flush()

        # Dispatch to the asyncio event loop
        self._loop.call_soon_threadsafe(self._dispatch, event)

    def _dispatch(self, event: dict[str, Any]) -> None:
        """Runs in the asyncio event loop: store in memory and notify subscribers."""
        self._events.append(event)
        for q in self._subscribers:
            q.put_nowait(event)

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        """Create a new subscriber queue for SSE push."""
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove a subscriber."""
        self._subscribers.remove(q)

    def get_history(self) -> list[dict[str, Any]]:
        """Return all events for the current session (used to backfill on browser refresh)."""
        return list(self._events)

    def close(self) -> None:
        """Close the log file."""
        self._log_file.close()
