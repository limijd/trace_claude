# trace_claude 架构

## 系统总览

```
                                     ┌─────────────────────┐
  Claude Code CLI ──HTTP POST──────►│  mitmproxy 反向代理   │──HTTPS──► api.anthropic.com
  (ANTHROPIC_BASE_URL=              │  (127.0.0.1:8000)    │◄─HTTPS──  (SSE streaming)
   http://127.0.0.1:8000)           └────────┬─────────────┘
                                             │
                                     addon.py│ (request / responseheaders / response 钩子)
                                             │
                                             │  stream callback 拦截每个 SSE chunk
                                             ▼
                                    ┌────────────────────┐
                                    │   EventCollector    │──写入──► session_*.jsonl
                                    │   (内存事件列表)     │
                                    └────────┬───────────┘
                                             │ asyncio.Queue 推送
                                             ▼
                                    ┌────────────────────┐
                                    │  aiohttp Web 服务器  │◄─── 浏览器 EventSource
                                    │  (127.0.0.1:8001)   │
                                    │                     │
                                    │  GET /         静态页面
                                    │  GET /events   SSE 推送
                                    │  GET /history  历史事件
                                    └─────────────────────┘
```

## 进程模型

**单进程，单 asyncio 事件循环**。三个组件在同一个事件循环中运行：

1. **mitmproxy DumpMaster** — 通过 `asyncio.create_task(master.run())` 启动
2. **aiohttp Web 服务器** — 通过 `web.TCPSite` 启动
3. **EventCollector** — 纯内存数据结构，连接前两者

没有多线程锁，没有 IPC。唯一的跨线程调用是 `EventCollector.emit()`，因为 mitmproxy 的 stream callback 可能在非 asyncio 线程执行，通过 `loop.call_soon_threadsafe()` 安全投递。

## 文件职责

```
trace_claude/
├── __init__.py              # 包标记
├── __main__.py              # python -m trace_claude 入口
├── trace_claude.py          # 主入口，组装并启动所有组件
├── trace_claude_run.py      # 包装脚本，注入 ANTHROPIC_BASE_URL 后 execvp
├── addon.py                 # mitmproxy addon，拦截 HTTP 流量
├── collector.py             # 事件收集器，addon→web 的桥梁
├── parser.py                # SSE 协议解析器
├── requirements.txt         # Python 依赖
└── static/
    └── index.html           # 单文件前端（HTML + CSS + JS）

bin/
├── trace_claude             # 入口脚本 → trace_claude.trace_claude:main
└── trace_claude_run         # 入口脚本 → trace_claude.trace_claude_run:main
```

### trace_claude.py — 主入口

- 解析命令行参数（`listen` 子命令 + `--port` / `--web-port` / `--sessions-dir`）
- 创建 `EventCollector`（传入 asyncio 事件循环引用和 JSONL 文件路径）
- 创建 `DumpMaster`（mitmproxy 反向代理，指向 `https://api.anthropic.com/`）
- 注册 `ClaudeInterceptor` addon
- 创建 aiohttp 应用并启动
- 用 `asyncio.Event` + 信号处理器实现优雅关闭

### addon.py — mitmproxy addon

核心类 `ClaudeInterceptor`，实现三个 mitmproxy 钩子：

| 钩子 | 触发时机 | 行为 |
|------|---------|------|
| `request(flow)` | 请求发出前 | 解析 JSON body，emit `request` 事件 |
| `responseheaders(flow)` | 响应头到达 | 判断是否 SSE streaming；如果是，设置 `flow.response.stream = callable`；emit `response_headers` 事件 |
| `response(flow)` | 完整响应到达 | 非 streaming 时解析 body，emit `response` 事件；streaming 时 emit `stream_end` |

**streaming 拦截机制**：mitmproxy 支持 `flow.response.stream` 设为 callable。设置后，每个响应 chunk 会调用该 callable，返回值原样发给客户端。我们在 callable 中调用 `SSEParser.feed(chunk)` 解析出 SSE 事件，emit 后返回原始 chunk（透明代理）。

### parser.py — SSE 解析器

`SSEParser` 是有状态解析器，解决 TCP chunk 不对齐 SSE 事件边界的问题：

- 内部维护 `_buffer`（未处理的文本）
- `feed(chunk)` 按 `\n` 分行处理
- `event:` 行设置当前事件类型
- `data:` 行追加数据
- 空行触发事件提交
- 返回本次 feed 解析出的 `list[SSEEvent]`

### collector.py — 事件收集器

`EventCollector` 是 addon 和 web 之间的桥梁：

- `emit(event)` — 从任意线程安全调用，写 JSONL + 投递到 asyncio 循环
- `_dispatch(event)` — 在 asyncio 循环中执行，追加到内存列表，推送到所有订阅者
- `subscribe()` / `unsubscribe()` — Web SSE 连接管理，每个浏览器连接一个 `asyncio.Queue`
- `get_history()` — 返回全部事件快照

### web.py — Web 服务器

三个路由：

| 路由 | 方法 | 功能 |
|------|------|------|
| `/` | GET | 返回 `static/index.html` |
| `/events` | GET | SSE 端点。创建订阅队列，循环 `await queue.get()` 并写入 `data: ...\n\n` |
| `/history` | GET | 返回 JSON 数组，包含当前 session 全部事件 |

### static/index.html — 前端

单文件实现，无第三方依赖：

- **数据获取**：页面加载时 `fetch('/history')` 拉取历史，然后 `new EventSource('/events')` 实时监听
- **渲染**：每个事件渲染为一个卡片，按 type 着色（蓝=request，青=headers，绿=SSE，橙=response，红=stream_end）
- **交互**：点击展开 JSON 详情，过滤按钮切换事件类型显示，auto-scroll 控制
- **JSON 高亮**：正则替换实现简单的语法着色

## 数据流

### 非 streaming 响应

```
request → addon.request() → emit("request")
       → addon.responseheaders() → emit("response_headers", streaming=false)
       → addon.response() → emit("response", body=完整JSON)
```

### streaming 响应（SSE）

```
request → addon.request() → emit("request")
       → addon.responseheaders() → emit("response_headers", streaming=true)
                                 → 设置 flow.response.stream = callback
       → callback(chunk1) → parser.feed() → emit("sse", event="message_start")
       → callback(chunk2) → parser.feed() → emit("sse", event="content_block_delta") × N
       → callback(chunkN) → parser.feed() → emit("sse", event="message_stop")
       → addon.response() → emit("stream_end")
```

## 线程安全

```
mitmproxy 线程                     asyncio 事件循环
     │                                    │
     │ stream callback                    │
     │ → collector.emit()                 │
     │   → jsonl 写入（同步）              │
     │   → loop.call_soon_threadsafe() ──►│ _dispatch()
     │                                    │ → events.append()
     │                                    │ → queue.put_nowait() × N 个订阅者
     │                                    │
     │                                    │ handle_sse()
     │                                    │ → await queue.get()
     │                                    │ → response.write()
```

## 扩展点

### 添加新的事件处理

在 `addon.py` 的 `ClaudeInterceptor` 中添加新钩子或修改现有钩子。所有事件通过 `collector.emit(dict)` 发送，只需要保证有 `ts`、`type`、`flow_id` 字段。

### 添加新的 Web API

在 `web.py` 的 `create_app()` 中注册新路由。collector 实例在 `request.app["collector"]` 中。

### 修改前端

`static/index.html` 是单文件，直接编辑。`renderEvent()` 函数决定每种事件的渲染方式，`getSummary()` 决定摘要文本。

### 添加事件过滤/搜索

EventCollector 当前存储所有事件在内存列表中。可以添加索引结构（如按 flow_id 分组的 dict）来支持过滤查询。Web API 添加查询参数即可。

### API key 脱敏

如果需要分享日志，可以在 `addon.py` 的 `request()` 中对 `x-api-key` header 做脱敏处理。
