#!/usr/bin/env python3
"""trace_claude_run — wraps any command, automatically injecting ANTHROPIC_BASE_URL

Usage:
    trace_claude_run claude -p "hello"
    trace_claude_run claude --model opus

Equivalent to:
    ANTHROPIC_BASE_URL=http://127.0.0.1:8000 claude -p "hello"
"""

from __future__ import annotations

import os
import sys


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: trace_claude_run <command> [args...]", file=sys.stderr)
        print("Example: trace_claude_run claude -p \"hello\"", file=sys.stderr)
        sys.exit(1)

    # Get proxy port from environment variable or default
    port = os.environ.get("TRACE_CLAUDE_PORT", "8000")
    base_url = f"http://127.0.0.1:{port}"

    # Inject environment variable
    os.environ["ANTHROPIC_BASE_URL"] = base_url

    # exec replaces the current process
    cmd = sys.argv[1]
    args = sys.argv[1:]  # argv[0] for execvp is the command name
    os.execvp(cmd, args)


if __name__ == "__main__":
    main()
