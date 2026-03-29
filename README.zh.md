# trace_claude

拦截并可视化 Claude Code CLI 与 Anthropic API 的全部交互——包括请求、响应、SSE 流式事件。

## 安装依赖

```bash
pip3 install mitmproxy aiohttp
```

## 快速开始

### 1. 启动代理 + Web UI

```bash
./bin/trace_claude listen
```

输出：
```
✓ Proxy listening on http://127.0.0.1:8000
✓ Web UI at http://127.0.0.1:8001
✓ Logs: sessions/session_20260329_112707.jsonl

  Run claude with:
    trace_claude_run claude -p "hello"

  Press Ctrl+C to stop.
```

### 2. 通过代理运行 Claude Code（另开一个终端）

```bash
./bin/trace_claude_run claude -p "hello"
```

`trace_claude_run` 会自动设置 `ANTHROPIC_BASE_URL=http://127.0.0.1:8000`，然后 exec 你指定的命令。所有 Claude Code 的参数照常传递：

```bash
# 交互模式
./bin/trace_claude_run claude

# 指定模型
./bin/trace_claude_run claude --model opus -p "explain this code"

# 带工具限制
./bin/trace_claude_run claude --allowedTools "Read,Grep" -p "find all TODOs"
```

也可以不用 `trace_claude_run`，手动设置环境变量：

```bash
ANTHROPIC_BASE_URL=http://127.0.0.1:8000 claude -p "hello"
```

### 3. 打开浏览器查看事件流

访问 http://127.0.0.1:8001

页面功能：
- 实时时间线：每个 API 事件按时间顺序展示，新事件自动追加
- 事件类型过滤：REQ（请求）、HDR（响应头）、SSE（流式事件）、RES（完整响应）、END（流结束）
- 点击卡片展开/折叠 JSON 详情
- Auto-scroll 按钮控制自动滚动
- Expand All / Collapse All 批量展开/折叠
- Clear 清空当前显示

## 命令参考

### trace_claude listen

```
trace_claude listen [--port PORT] [--web-port WEB_PORT] [--sessions-dir DIR]
```

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `--port` | 8000 | mitmproxy 反向代理监听端口 |
| `--web-port` | 8001 | Web UI 监听端口 |
| `--sessions-dir` | `./sessions` | JSONL 日志文件存放目录 |

### trace_claude_run

```
trace_claude_run <command> [args...]
```

自动注入 `ANTHROPIC_BASE_URL` 后执行指定命令。通过 `TRACE_CLAUDE_PORT` 环境变量可以指定非默认代理端口：

```bash
TRACE_CLAUDE_PORT=9000 ./bin/trace_claude_run claude -p "hello"
```

### python -m 方式运行

```bash
# 等价于 ./bin/trace_claude listen
python3 -m trace_claude listen

# trace_claude_run 需要用 bin 脚本或直接运行模块
python3 trace_claude/trace_claude_run.py claude -p "hello"
```

## JSONL 日志格式

每次 `listen` 启动会在 `sessions/` 目录下创建一个 `session_YYYYMMDD_HHMMSS.jsonl` 文件。每行一个 JSON 事件：

```jsonl
{"ts":"...","type":"request","flow_id":"...","method":"POST","path":"/v1/messages","headers":{...},"body":{...}}
{"ts":"...","type":"response_headers","flow_id":"...","status_code":200,"headers":{...},"streaming":true}
{"ts":"...","type":"sse","flow_id":"...","event":"message_start","data":{...}}
{"ts":"...","type":"sse","flow_id":"...","event":"content_block_delta","data":{"delta":{"type":"text_delta","text":"Hello"}}}
{"ts":"...","type":"sse","flow_id":"...","event":"message_stop","data":{}}
{"ts":"...","type":"stream_end","flow_id":"..."}
```

### 事件类型

| type | 含义 |
|------|------|
| `request` | 发往 Anthropic API 的请求（headers + body） |
| `response_headers` | 响应头到达（含 `streaming` 布尔字段） |
| `sse` | 一个 SSE 事件（streaming 响应中的每个事件） |
| `response` | 完整响应（非 streaming 的响应 body） |
| `stream_end` | streaming 响应结束 |

### SSE 事件类型（`event` 字段）

| event | 含义 |
|-------|------|
| `message_start` | 响应开始，含 model、input_tokens |
| `content_block_start` | 内容块开始（text 或 tool_use） |
| `content_block_delta` | 增量内容（text_delta 或 input_json_delta） |
| `content_block_stop` | 内容块结束 |
| `message_delta` | stop_reason、output_tokens |
| `message_stop` | 响应结束 |
| `ping` | 心跳 |

## 用 jq 分析日志

```bash
# 查看所有请求的 model 和消息数
jq 'select(.type=="request") | {model: .body.model, msgs: (.body.messages | length)}' sessions/*.jsonl

# 提取所有文本输出
jq -r 'select(.type=="sse" and .event=="content_block_delta") | .data.delta.text // empty' sessions/*.jsonl

# 查看 token 用量
jq 'select(.type=="sse" and .event=="message_start") | .data.message.usage' sessions/*.jsonl
jq 'select(.type=="sse" and .event=="message_delta") | .data.usage' sessions/*.jsonl

# 查看所有工具调用
jq 'select(.type=="sse" and .event=="content_block_start" and .data.content_block.type=="tool_use") | .data.content_block.name' sessions/*.jsonl

# 统计每种 SSE 事件的数量
jq -r 'select(.type=="sse") | .event' sessions/*.jsonl | sort | uniq -c | sort -rn
```

## 注意事项

- 代理使用 mitmproxy 反向代理模式，客户端到代理是 HTTP（不是 HTTPS），**不需要安装证书**
- 一个代理可以同时服务多个 Claude Code 实例，所有流量通过 `flow_id` 区分
- JSONL 文件不截断大 body（system prompt 可能很长），可以用 jq 按需过滤
- API key 会出现在 request headers 中，注意日志文件的安全性
