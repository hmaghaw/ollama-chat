# API: FastAPI server

A FastAPI server between the chat UI and Ollama, on its own port (default **8000**).
The UI calls only this API, and only this API talks to Ollama.

```
browser ──► frontend (nginx :8080) ──/api──► api (FastAPI :8000) ──► backend (Ollama :11434)
```

```
api/
├── app/main.py         endpoints: models, chat (with the tool loop), speed test
├── app/tools.py        tools: built-ins, HTTP tools, MCP client
├── data/tools.json     your tool settings (created on first save, kept across restarts)
├── data/prompts.json   saved system prompts (created on first use)
├── models.json         the model list shown in the UI (with capabilities)
├── requirements.txt    fastapi, uvicorn, httpx
├── Dockerfile
├── docker-compose.yml
├── example.env         settings template: copy to .env
├── certs/              extra root certificates for the build (Kaspersky / company proxy)
└── README.md
```

## Start
```bash
cd api
cp example.env .env              # Windows: copy example.env .env
docker compose up -d --build
```
- Interactive docs (Swagger): **http://localhost:8000/docs**. You can try every endpoint there.
- Health check: `curl http://localhost:8000/api/health`

Use `--build` the first time and after changing `app/` or `requirements.txt`.
Needs Docker Compose 2.24 or newer (`docker compose version`). Docker Desktop has it.
Changes to `models.json` don't need a rebuild: refresh the page.

### Kaspersky / certificate errors during the build
If `pip install` fails with `SSL: CERTIFICATE_VERIFY_FAILED`, copy the same certificate you made for the backend
into `api/certs/` (it must end in `.crt`), then rebuild:
```powershell
copy ..\backend\certs\kaspersky-root.crt .\certs\
docker compose build --no-cache
docker compose up -d
```

## Settings (`.env`, created from `example.env`)
| Variable | Default | Meaning |
|---|---|---|
| `API_PORT` | `8000` | Port on this server |
| `API_BIND` | `0.0.0.0` | `127.0.0.1` = this machine only |
| `OLLAMA_URL` | `http://host.docker.internal:11434` | Where Ollama is. Another server: `http://<gpu-server-ip>:11434` |
| `API_KEY` | *(empty)* | When set, every `/api` call needs the header `X-API-Key: <value>`. Put the same value in `frontend/.env` |
| `CORS_ORIGINS` | `*` | Websites allowed to call the API from a browser, comma-separated |
| `MAX_TOOL_ROUNDS` | `5` | Tool call → result cycles allowed per message |
| `TOOL_TIMEOUT` | `30` | Seconds before one tool call is cancelled |

## Endpoints
| Method | Path | What it does |
|---|---|---|
| `GET` | `/api/health` | API and Ollama status (no key needed) |
| `GET` | `/api/models` | Model list: `models.json` + everything installed, with capabilities, context size and load state. Installed first |
| `POST` | `/api/models/pull` | Download a model. Streams progress |
| `DELETE` | `/api/models/{tag}` | Delete a model, e.g. `/api/models/qwen3:4b` |
| `POST` | `/api/models/load` | Load a model into memory now, on GPU or CPU |
| `GET` | `/api/loaded` | Models in memory, and how much of each is on the GPU |
| `POST` | `/api/chat` | Chat. Streams the reply |
| `POST` | `/api/benchmark` | One speed-test run on GPU or CPU |
| `GET` | `/api/tools` | All tools with on/off state, and each MCP server's status |
| `GET` / `PUT` | `/api/tools/config` | Read or replace the tool settings (`data/tools.json`) |
| `PATCH` | `/api/tools/{name}` | Switch a tool (or a whole MCP server) on or off: `{"enabled": false}` |
| `POST` | `/api/tools/{name}/test` | Run one tool directly: `{"arguments": {...}}` |
| `GET` / `POST` | `/api/prompts` | List saved system prompts / save a new one: `{"name": "...", "text": "..."}` |
| `PUT` / `DELETE` | `/api/prompts/{id}` | Change or delete a saved prompt |

### Chat
```bash
curl -N http://localhost:8000/api/chat -H "Content-Type: application/json" -d '{
  "model": "qwen3:4b",
  "messages": [{"role": "user", "content": "What is Docker?"}],
  "system": "Answer in one paragraph.",
  "temperature": 0.7,
  "num_ctx": 4096,
  "device": "gpu",
  "think": false
}'
```
Only `model` and `messages` are required. The reply streams as one JSON object per line:
```
{"type": "content", "text": "Docker "}
{"type": "content", "text": "is a tool..."}
{"type": "done", "stats": {"tokens": 152, "tokens_per_second": 84.3, "load_seconds": 0.1,
                           "ran_on": {"name": "qwen3:4b", "kind": "gpu", "gpu_percent": 100, "label": "GPU 100%"}}}
```
- `{"type": "thinking", ...}` lines appear for thinking models when `think` is `true`. For other models, `think` is ignored.
- Images (vision models): add `"images": ["<base64>"]` to a user message.
- If the client disconnects (the UI's Stop button), the API stops Ollama generating.

### Other examples
```bash
curl http://localhost:8000/api/models
curl http://localhost:8000/api/loaded
curl -X POST http://localhost:8000/api/models/load -H "Content-Type: application/json" -d '{"model":"gemma3:4b","device":"cpu"}'
curl -N -X POST http://localhost:8000/api/models/pull -H "Content-Type: application/json" -d '{"model":"llama3.2:3b"}'
curl -X DELETE http://localhost:8000/api/models/llama3.2:3b
curl -X POST http://localhost:8000/api/benchmark -H "Content-Type: application/json" -d '{"model":"gemma3:4b","device":"gpu"}'
```
With `API_KEY` set, add `-H "X-API-Key: <your key>"` to each command.
In PowerShell, use `curl.exe`. For POST requests, `Invoke-RestMethod` is easier.

### Errors
Errors come back as `{"detail": "..."}` with a matching HTTP status:
- `401`: missing or wrong API key
- `404`: model not found
- `422`: invalid request body (the detail lists the fields)
- `503`: Ollama not reachable (check `OLLAMA_URL`)

## System prompts
`/api/chat` takes the system prompt as `"system": "..."` and puts it before the conversation in **every** request,
so the whole conversation follows it. Changing it mid-conversation applies from the next reply.

Saved prompts are stored in `data/prompts.json`. The first time, four starter prompts are created
(Helpful assistant, Short answers, Code reviewer, Translator English ↔ Arabic). Names must be unique.

## Tools
Models with the **Tools** badge can call tools. Turn on **Settings → Tools → "Let models use tools"** in the UI,
or send `"use_tools": true` to `/api/chat`. The API then:
1. offers the model every tool that's switched on,
2. runs whatever the model asks for and sends it the result,
3. repeats until the model writes its answer (at most `MAX_TOOL_ROUNDS` times).

The chat stream reports each step, so the UI can show it:
```
{"type": "tool_call",   "name": "calculator", "arguments": {"expression": "17.5*3/4"}}
{"type": "tool_result", "name": "calculator", "ok": true, "result": "17.5*3/4 = 13.125", "seconds": 0.0}
{"type": "content",     "text": "That's 13.125."}
{"type": "done",        "messages": [...], "stats": {..., "tool_rounds": 1}}
```
`done.messages` contains the turn's assistant/tool messages. Send them back in the next request's
`messages`, so follow-up questions can refer to tool results. Add `"tools": ["calculator"]` to offer only some tools.

### Kinds of tools
**Built-in** (in `app/tools.py`):
| Tool | Default | What it does |
|---|---|---|
| `get_current_time` | on | Date and time, in any timezone |
| `calculator` | on | Exact arithmetic. Only numbers, operators and math functions run, never other code |
| `fetch_url` | **off** | Reads a web page. Off by default because the model could use it to reach machines on your network |

**HTTP tools:** describe any REST endpoint and the model can call it:
```json
{
  "name": "get_weather",
  "description": "Get the current weather for a city. Use it when the user asks about the weather.",
  "method": "GET",
  "url": "https://wttr.in/{city}?format=3",
  "headers": { "Authorization": "Bearer ${WEATHER_TOKEN}" },
  "parameters": {
    "type": "object",
    "properties": { "city": { "type": "string", "description": "City name" } },
    "required": ["city"]
  }
}
```
- `{city}` in the URL is filled from the arguments. Other arguments go in the query string (GET/DELETE) or the JSON body (POST/PUT/PATCH).
- `${WEATHER_TOKEN}` in headers is read from the API's environment. Put secrets in `api/.env`, not in the tool.
- `description` matters most: it's how the model decides when to use the tool.

**MCP servers:** connect a server and all its tools appear:
```json
{ "name": "my_server", "url": "http://host.docker.internal:8765/mcp", "headers": {} }
```
- Supports MCP's **streamable HTTP** transport (URLs usually end in `/mcp`). Servers that only run over stdio
  (launched as a command) need a bridge such as `mcp-proxy` to expose them over HTTP.
- A server on the API machine is `host.docker.internal`, not `localhost` (the API runs in a container).
- Tool lists are cached for a minute. **↻ Refresh** in the UI, or `GET /api/tools?refresh=true`, asks again.
- If an MCP tool has the same name as another tool, it's renamed `<server>__<tool>`.
- Switch off single tools of a server, or the whole server.

### Where tools are configured
- **In the UI:** Settings → Tools. Switch tools on and off, test them, and add, edit or remove HTTP tools and MCP servers.
- **Over the API:** `GET`/`PUT /api/tools/config` (full settings), `PATCH /api/tools/{name}` (on/off).
- **On disk:** `api/data/tools.json`. It's kept across restarts and rebuilds. Back it up to keep your tools,
  and if you edit it by hand, restart the API afterwards.

### Tips
- Small models call tools less reliably than large ones. In the model list, qwen3, granite4.2, llama3.2 and
  lfm3 are good choices. Keep only the tools you need switched on; fewer tools means better choices.
- A tool's result goes back to the model as text (cut at 6000 characters), so a short, clear result works best.
- Tools run on the **API server**, so URLs in HTTP tools and MCP servers must be reachable from there.

## The model list (`models.json`)
```json
{ "tag": "qwen3:4b", "size": "~2.5 GB", "ctx": 262144, "caps": ["tools", "thinking"], "note": "Reasoning and general chat" }
```
- `caps`: any of `tools`, `vision`, `thinking`, `embedding`.
- `ctx`: maximum context window in tokens.
- The API adds `mcp` to every model with `tools`, and `rag` to chat models with a context of at least 32K.
- These values are used only until a model is installed. After that, the API asks Ollama.

## Running without Docker (development)
```bash
cd api
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
OLLAMA_URL=http://localhost:11434 uvicorn app.main:app --reload --port 8000
# Windows PowerShell:  $env:OLLAMA_URL="http://localhost:11434"; uvicorn app.main:app --reload --port 8000
```

## Adding your own endpoints or built-in tools
- **Endpoint:** add a function to `app/main.py` with `@api.get(...)` or `@api.post(...)`. It automatically gets the
  `/api` prefix and the API-key check, and appears in `/docs`. Use the `ollama(...)` helper to call Ollama.
- **Built-in tool:** add an `async def` to `app/tools.py` that takes the arguments dict and returns text, then add it to
  `BUILTINS` with a description and a JSON-schema `parameters`. Rebuild with `docker compose up -d --build`.
