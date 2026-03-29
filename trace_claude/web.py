"""aiohttp web server — SSE push + static file serving"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from .collector import EventCollector

STATIC_DIR = Path(__file__).parent / "static"


def create_app(collector: EventCollector) -> web.Application:
    """Create the aiohttp application."""
    app = web.Application()
    app["collector"] = collector

    app.router.add_get("/", handle_index)
    app.router.add_get("/events", handle_sse)
    app.router.add_get("/history", handle_history)

    return app


async def handle_index(request: web.Request) -> web.Response:
    """Serve the frontend page."""
    html_path = STATIC_DIR / "index.html"
    return web.Response(
        body=html_path.read_bytes(),
        content_type="text/html",
    )


async def handle_sse(request: web.Request) -> web.StreamResponse:
    """SSE endpoint: push new events to the browser in real time."""
    collector: EventCollector = request.app["collector"]

    response = web.StreamResponse()
    response.headers["Content-Type"] = "text/event-stream"
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Connection"] = "keep-alive"
    response.headers["Access-Control-Allow-Origin"] = "*"
    await response.prepare(request)

    queue = collector.subscribe()
    try:
        while True:
            event = await queue.get()
            data = json.dumps(event, ensure_ascii=False)
            await response.write(f"data: {data}\n\n".encode("utf-8"))
    except (asyncio.CancelledError, ConnectionResetError):
        pass
    finally:
        collector.unsubscribe(queue)

    return response


async def handle_history(request: web.Request) -> web.Response:
    """Return all events for the current session."""
    collector: EventCollector = request.app["collector"]
    events = collector.get_history()
    return web.json_response(events)
