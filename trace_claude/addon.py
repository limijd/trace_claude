"""mitmproxy addon — intercepts all traffic between Claude Code CLI and the Anthropic API"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from mitmproxy import http

from .parser import SSEParser

if TYPE_CHECKING:
    from .collector import EventCollector


class ClaudeInterceptor:
    """mitmproxy addon: captures requests/responses, parses SSE streams, and pushes to the event collector."""

    def __init__(self, collector: EventCollector) -> None:
        self.collector = collector
        # One SSE parser per flow, keyed by flow.id
        self._parsers: dict[str, SSEParser] = {}

    def request(self, flow: http.HTTPFlow) -> None:
        """Capture requests sent to the Anthropic API."""
        req = flow.request

        # 移除 Accept-Encoding，防止响应被 gzip 压缩，
        # 否则 SSE stream callback 收到的是压缩数据，无法解析
        if "accept-encoding" in req.headers:
            del req.headers["accept-encoding"]
        body_raw = req.get_content(strict=False)

        # Try to parse the JSON body
        body: dict | str | None = None
        if body_raw:
            try:
                body = json.loads(body_raw)
            except (json.JSONDecodeError, ValueError):
                body = body_raw.decode("utf-8", errors="replace")

        self.collector.emit({
            "ts": _now(),
            "type": "request",
            "flow_id": flow.id,
            "method": req.method,
            "path": req.path,
            "headers": dict(req.headers),
            "body": body,
        })

    def responseheaders(self, flow: http.HTTPFlow) -> None:
        """On response headers: detect SSE streaming and set up the stream callback."""
        assert flow.response
        content_type = flow.response.headers.get("content-type", "")
        is_streaming = "text/event-stream" in content_type

        if is_streaming:
            # Intercept each chunk via callable while passing it through transparently
            parser = SSEParser()
            self._parsers[flow.id] = parser
            flow.response.stream = self._make_stream_callback(flow.id, parser)

        # Record response headers event
        self.collector.emit({
            "ts": _now(),
            "type": "response_headers",
            "flow_id": flow.id,
            "status_code": flow.response.status_code,
            "headers": dict(flow.response.headers),
            "streaming": is_streaming,
        })

    def response(self, flow: http.HTTPFlow) -> None:
        """Full response received (non-streaming responses are handled here)."""
        assert flow.response

        # Streaming responses are handled in the stream callback; only non-streaming here
        if flow.id in self._parsers:
            # Streaming ended, clean up parser
            del self._parsers[flow.id]
            # Emit a stream_end event
            self.collector.emit({
                "ts": _now(),
                "type": "stream_end",
                "flow_id": flow.id,
            })
            return

        # Non-streaming: full response
        body_raw = flow.response.get_content(strict=False)
        body: dict | str | None = None
        if body_raw:
            try:
                body = json.loads(body_raw)
            except (json.JSONDecodeError, ValueError):
                body = body_raw.decode("utf-8", errors="replace")

        self.collector.emit({
            "ts": _now(),
            "type": "response",
            "flow_id": flow.id,
            "status_code": flow.response.status_code,
            "body": body,
        })

    def _make_stream_callback(self, flow_id: str, parser: SSEParser):
        """Create a stream callback that intercepts chunks and parses SSE events.

        mitmproxy calls this callback for each chunk in streaming mode.
        The return value is passed through to the client as-is (transparent proxy).
        """
        def callback(chunk: bytes) -> bytes:
            if not chunk:
                return chunk

            # Parse SSE events from the chunk
            events = parser.feed(chunk)
            for ev in events:
                self.collector.emit({
                    "ts": _now(),
                    "type": "sse",
                    "flow_id": flow_id,
                    "event": ev.event,
                    "data": ev.data,
                })

            # Pass through to the client as-is
            return chunk

        return callback


def _now() -> str:
    """ISO-formatted UTC timestamp."""
    return datetime.now(timezone.utc).isoformat()
