# trace_claude Architecture

[中文文档](ARCHITECTURE.zh.md)

## System Overview

```
                                     ┌──────────────────────┐
  Claude Code CLI ──HTTP POST──────►│  mitmproxy reverse    │──HTTPS──► api.anthropic.com
  (ANTHROPIC_BASE_URL=              │  proxy                │◄─HTTPS──  (SSE streaming)
   http://127.0.0.1:8000)           │  (127.0.0.1:8000)     │
                                    └────────┬──────────────┘
                                             │
                                     addon.py│ (request / responseheaders / response hooks)
                                             │
                                             │  stream callback intercepts each SSE chunk
                                             ▼
                                    ┌────────────────────┐
                                    │   EventCollector    │──write──► session_*.jsonl
                                    │   (in-memory list)  │
                                    └────────┬───────────┘
                                             │ asyncio.Queue push
                                             ▼
                                    ┌────────────────────┐
                                    │  aiohttp web server │◄─── browser EventSource
                                    │  (127.0.0.1:8001)  │
                                    │                    │
                                    │  GET /        static page
                                    │  GET /events  SSE push
                                    │  GET /history event history
                                    └────────────────────┘
```

## Process Model

**Single process, single asyncio event loop.** Three components run in the same loop:

1. **mitmproxy DumpMaster** — launched via `asyncio.create_task(master.run())`
2. **aiohttp web server** — launched via `web.TCPSite`
3. **EventCollector** — pure in-memory data structure connecting the two above

No multi-threading locks, no IPC. The only cross-thread call is `EventCollector.emit()`, because mitmproxy's stream callback may execute outside the asyncio thread. This is handled safely via `loop.call_soon_threadsafe()`.

## File Responsibilities

```
trace_claude/
├── __init__.py              # Package marker
├── __main__.py              # python -m trace_claude entry point
├── trace_claude.py          # Main entry, assembles and starts all components
├── trace_claude_run.py      # Wrapper script, injects ANTHROPIC_BASE_URL then execvp
├── addon.py                 # mitmproxy addon, intercepts HTTP traffic
├── collector.py             # Event collector, bridge between addon and web
├── parser.py                # SSE protocol parser
├── requirements.txt         # Python dependencies
└── static/
    └── index.html           # Single-file frontend (HTML + CSS + JS)

bin/
├── trace_claude             # Entry script → trace_claude.trace_claude:main
└── trace_claude_run         # Entry script → trace_claude.trace_claude_run:main
```

### trace_claude.py — Main Entry

- Parses CLI arguments (`listen` subcommand + `--port` / `--web-port` / `--sessions-dir`)
- Creates `EventCollector` (receives asyncio event loop reference and JSONL file path)
- Creates `DumpMaster` (mitmproxy reverse proxy targeting `https://api.anthropic.com/`)
- Registers `ClaudeInterceptor` addon
- Creates aiohttp application and starts it
- Uses `asyncio.Event` + signal handlers for graceful shutdown

### addon.py — mitmproxy Addon

Core class `ClaudeInterceptor` implements three mitmproxy hooks:

| Hook | Trigger | Behavior |
|------|---------|----------|
| `request(flow)` | Before request is sent | Parse JSON body, emit `request` event |
| `responseheaders(flow)` | Response headers arrive | Detect SSE streaming; if so, set `flow.response.stream = callable`; emit `response_headers` event |
| `response(flow)` | Full response arrives | Non-streaming: parse body, emit `response`; streaming: emit `stream_end` |

**Streaming interception mechanism**: mitmproxy supports setting `flow.response.stream` to a callable. When set, each response chunk invokes that callable, and the return value is forwarded to the client as-is. We call `SSEParser.feed(chunk)` inside the callable to parse SSE events, emit them, then return the original chunk (transparent proxying).

### parser.py — SSE Parser

`SSEParser` is a stateful parser that handles TCP chunks not aligning with SSE event boundaries:

- Maintains internal `_buffer` (unprocessed text)
- `feed(chunk)` processes line by line via `\n`
- `event:` lines set the current event type
- `data:` lines append data
- Empty lines trigger event submission
- Returns `list[SSEEvent]` parsed from each feed call

### collector.py — Event Collector

`EventCollector` bridges addon and web:

- `emit(event)` — thread-safe call from any thread; writes JSONL + dispatches to asyncio loop
- `_dispatch(event)` — runs in asyncio loop; appends to in-memory list, pushes to all subscribers
- `subscribe()` / `unsubscribe()` — Web SSE connection management; one `asyncio.Queue` per browser connection
- `get_history()` — returns snapshot of all events

### web.py — Web Server

Three routes:

| Route | Method | Function |
|-------|--------|----------|
| `/` | GET | Serve `static/index.html` |
| `/events` | GET | SSE endpoint. Creates subscriber queue, loops `await queue.get()` and writes `data: ...\n\n` |
| `/history` | GET | Returns JSON array of all current session events |

### static/index.html — Frontend

Single-file implementation, no third-party dependencies:

- **Data fetching**: `fetch('/history')` on page load, then `new EventSource('/events')` for real-time updates
- **Rendering**: Each event rendered as a card, color-coded by type (blue=request, cyan=headers, green=SSE, orange=response, red=stream_end)
- **Interaction**: Click to expand JSON details, filter buttons toggle event type visibility, auto-scroll control
- **JSON highlighting**: Simple syntax coloring via regex replacement

## Data Flow

### Non-streaming Response

```
request → addon.request() → emit("request")
       → addon.responseheaders() → emit("response_headers", streaming=false)
       → addon.response() → emit("response", body=full JSON)
```

### Streaming Response (SSE)

```
request → addon.request() → emit("request")
       → addon.responseheaders() → emit("response_headers", streaming=true)
                                 → set flow.response.stream = callback
       → callback(chunk1) → parser.feed() → emit("sse", event="message_start")
       → callback(chunk2) → parser.feed() → emit("sse", event="content_block_delta") × N
       → callback(chunkN) → parser.feed() → emit("sse", event="message_stop")
       → addon.response() → emit("stream_end")
```

## Thread Safety

```
mitmproxy thread                   asyncio event loop
     │                                    │
     │ stream callback                    │
     │ → collector.emit()                 │
     │   → JSONL write (sync)             │
     │   → loop.call_soon_threadsafe() ──►│ _dispatch()
     │                                    │ → events.append()
     │                                    │ → queue.put_nowait() × N subscribers
     │                                    │
     │                                    │ handle_sse()
     │                                    │ → await queue.get()
     │                                    │ → response.write()
```

## Extension Points

### Adding New Event Handling

Add new hooks or modify existing ones in `ClaudeInterceptor` in `addon.py`. All events are sent via `collector.emit(dict)` — just ensure `ts`, `type`, and `flow_id` fields are present.

### Adding New Web APIs

Register new routes in `create_app()` in `web.py`. The collector instance is available at `request.app["collector"]`.

### Modifying the Frontend

`static/index.html` is a single file — edit directly. `renderEvent()` controls how each event type renders, `getSummary()` controls the summary text.

### Adding Event Filtering/Search

EventCollector currently stores all events in an in-memory list. Add index structures (e.g., a dict grouped by flow_id) to support filtered queries. Add query parameters to the Web API.

### API Key Redaction

To share logs safely, add redaction of the `x-api-key` header in `addon.py`'s `request()` method.
