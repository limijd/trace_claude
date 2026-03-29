"""SSE protocol parser — handles Server-Sent Events streams from the Anthropic Messages API"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any


@dataclass
class SSEEvent:
    """A complete SSE event."""
    event: str  # Event type, e.g. message_start, content_block_delta
    data: Any  # Parsed JSON data
    raw: str  # Raw data line content


class SSEParser:
    """Stateful SSE parser that handles event boundaries across chunks.

    SSE format:
        event: <type>\n
        data: <json>\n
        \n

    TCP chunks may not align with event boundaries, so buffering is required.
    """

    def __init__(self) -> None:
        self._buffer = ""
        self._current_event: str | None = None
        self._current_data: list[str] = []

    def feed(self, chunk: bytes | str) -> list[SSEEvent]:
        """Feed a chunk and return a list of fully parsed events."""
        if isinstance(chunk, bytes):
            chunk = chunk.decode("utf-8", errors="replace")

        self._buffer += chunk
        events: list[SSEEvent] = []

        # Process line by line
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            line = line.rstrip("\r")  # Handle \r\n

            if line == "":
                # Empty line = event delimiter, emit current event
                if self._current_data:
                    raw_data = "\n".join(self._current_data)
                    event_type = self._current_event or "message"
                    parsed = self._parse_data(raw_data)
                    events.append(SSEEvent(
                        event=event_type,
                        data=parsed,
                        raw=raw_data,
                    ))
                # Reset
                self._current_event = None
                self._current_data = []

            elif line.startswith("event:"):
                self._current_event = line[len("event:"):].strip()

            elif line.startswith("data:"):
                self._current_data.append(line[len("data:"):].strip())

            # Ignore id:, retry:, comments (lines starting with :), etc.

        return events

    def reset(self) -> None:
        """Reset parser state."""
        self._buffer = ""
        self._current_event = None
        self._current_data = []

    @staticmethod
    def _parse_data(raw: str) -> Any:
        """Try to parse data as JSON; return the raw string on failure."""
        if raw == "[DONE]":
            return {"type": "done"}
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return raw
