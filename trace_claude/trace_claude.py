#!/usr/bin/env python3
"""trace_claude — intercept and visualize traffic between Claude Code CLI and the Anthropic API

Usage:
    trace_claude listen [--port 8000] [--web-port 8001] [--sessions-dir ./sessions]
"""

from __future__ import annotations

import argparse
import asyncio
import signal
import sys
from datetime import datetime
from pathlib import Path

from aiohttp import web
from mitmproxy.options import Options
from mitmproxy.tools.dump import DumpMaster

from .addon import ClaudeInterceptor
from .collector import EventCollector
from .web import create_app


async def run(
    proxy_port: int,
    web_port: int,
    sessions_dir: Path,
) -> None:
    """Start the mitmproxy reverse proxy + Web UI."""
    loop = asyncio.get_running_loop()

    # Create session log file
    sessions_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = sessions_dir / f"session_{ts}.jsonl"

    collector = EventCollector(log_path, loop)

    # === mitmproxy ===
    opts = Options(
        mode=[f"reverse:https://api.anthropic.com/"],
        listen_host="127.0.0.1",
        listen_port=proxy_port,
    )
    master = DumpMaster(opts, with_termlog=False, with_dumper=False)
    master.addons.add(ClaudeInterceptor(collector))

    # === aiohttp web server ===
    app = create_app(collector, sessions_dir, log_path.name)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", web_port)

    # === Start ===
    print(f"\033[1;32m✓\033[0m Proxy listening on http://127.0.0.1:{proxy_port}")
    print(f"\033[1;32m✓\033[0m Web UI at http://127.0.0.1:{web_port}")
    print(f"\033[1;32m✓\033[0m Logs: {log_path}")
    print()
    print(f"  \033[1mRun claude with:\033[0m")
    print(f"    trace_claude_run claude -p \"hello\"")
    print()
    print("  Press Ctrl+C to stop.")

    # Run mitmproxy and aiohttp concurrently
    proxy_task = asyncio.create_task(master.run())
    await site.start()

    # Wait for Ctrl+C
    stop = asyncio.Event()
    force_exit = False

    def on_signal():
        nonlocal force_exit
        if stop.is_set():
            # 第二次 Ctrl+C：强制退出
            print("\n\033[1;31m✓\033[0m Force quit.")
            collector.close()
            import os
            os._exit(1)
        force_exit = False
        stop.set()
        master.shutdown()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, on_signal)

    await stop.wait()
    print("\n  Shutting down...")

    # 带超时的清理，防止 mitmproxy 关闭卡住
    async def _cleanup():
        await runner.cleanup()
        try:
            await proxy_task
        except asyncio.CancelledError:
            pass

    try:
        await asyncio.wait_for(_cleanup(), timeout=3.0)
    except asyncio.TimeoutError:
        proxy_task.cancel()
        try:
            await proxy_task
        except asyncio.CancelledError:
            pass

    collector.close()
    print("\033[1;31m✓\033[0m Stopped.")


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="trace_claude",
        description="Intercept and visualize traffic between Claude Code CLI and the Anthropic API",
    )
    sub = parser.add_subparsers(dest="command")

    listen_parser = sub.add_parser("listen", help="Start the proxy + Web UI")
    listen_parser.add_argument("--port", type=int, default=8000, help="Proxy port (default: 8000)")
    listen_parser.add_argument("--web-port", type=int, default=8001, help="Web UI port (default: 8001)")
    listen_parser.add_argument("--sessions-dir", type=Path, default=Path("./sessions"), help="Log directory")

    args = parser.parse_args()

    if args.command != "listen":
        parser.print_help()
        sys.exit(1)

    asyncio.run(run(
        proxy_port=args.port,
        web_port=args.web_port,
        sessions_dir=args.sessions_dir,
    ))


if __name__ == "__main__":
    main()
