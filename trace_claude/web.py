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


def create_app(collector: EventCollector, sessions_dir: Path, current_session: str) -> web.Application:
    """Create the aiohttp application."""
    app = web.Application()
    app["collector"] = collector
    app["sessions_dir"] = sessions_dir
    app["current_session"] = current_session  # 当前 session 文件名

    app.router.add_get("/", handle_index)
    app.router.add_get("/events", handle_sse)
    app.router.add_get("/history", handle_history)
    app.router.add_get("/sessions", handle_sessions)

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
    """Return events for a session. Defaults to current live session."""
    collector: EventCollector = request.app["collector"]
    session_name = request.query.get("session")
    current: str = request.app["current_session"]

    if not session_name or session_name == current:
        events = collector.get_history()
    else:
        # 读取历史 session 的 JSONL 文件
        sessions_dir: Path = request.app["sessions_dir"]
        session_path = (sessions_dir / session_name).resolve()
        # 防止路径穿越
        if not str(session_path).startswith(str(sessions_dir.resolve())):
            raise web.HTTPBadRequest(text="Invalid session name")
        if not session_path.exists():
            raise web.HTTPNotFound(text="Session not found")
        events = []
        with open(session_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        events.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
    return web.json_response(events)


async def handle_sessions(request: web.Request) -> web.Response:
    """List available session files, newest first."""
    sessions_dir: Path = request.app["sessions_dir"]
    current: str = request.app["current_session"]
    files = sorted(sessions_dir.glob("session_*.jsonl"), reverse=True)
    sessions = []
    for f in files:
        sessions.append({
            "filename": f.name,
            "is_current": f.name == current,
        })
    return web.json_response(sessions)
