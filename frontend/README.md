# Frontend: Chat UI + model settings

An nginx container that serves the chat page on `UI_PORT` (default **8080**) and forwards `/api` requests
to the **FastAPI server** (`../api`) at `API_URL`. It never talks to Ollama directly.

```
browser ──► frontend (nginx :8080) ──/api──► api/ (FastAPI :8000) ──► backend/ (Ollama :11434)
```
No GPU needed. It can run on any machine that can reach the API server.

```
frontend/
├── docker-compose.yml
├── example.env           settings template: copy to .env (UI port, API address, API key)
├── nginx.conf.template   API_URL and API_KEY are filled in at startup
├── html/
│   └── index.html        the chat app (calls the API at /api/...)
└── README.md
```
The model list (`models.json`) is now in `api/`.

## Requirements
- Docker with Compose v2
- A running API server (see `../api/README.md`) that this machine can reach

## 1. Point it at the API server
Create your settings file from the template, then edit it:
```bash
cd frontend
cp example.env .env        # Windows: copy example.env .env
```
In `.env`:
```
# API server on the same machine (default):
API_URL=http://host.docker.internal:8000

# API server on another machine:
API_URL=http://10.0.0.6:8000

# Only if API_KEY is set in api/.env. Use the same value:
API_KEY=
```
Check that this machine can reach the API: `curl http://10.0.0.6:8000/api/health`

## 2. Start
```bash
docker compose up -d
```
Without a `.env`, the defaults are used (API on the same machine at port 8000). `.env` isn't included in the code (see `.gitignore`).
Open `http://<this-server>:8080`. A green dot in Settings means the UI reached the API **and** the API reached Ollama.

## Settings (`.env`, created from `example.env`)
| Variable | Default | Meaning |
|---|---|---|
| `UI_PORT` | `8080` | Port the UI is served on |
| `UI_BIND` | `0.0.0.0` | Use `127.0.0.1` to allow only this machine |
| `API_URL` | `http://host.docker.internal:8000` | FastAPI server address |
| `API_KEY` | *(empty)* | Same value as `API_KEY` in `api/.env`. nginx adds it to each request, so the browser never sees it |

After changing `.env`, run `docker compose up -d`. After editing `nginx.conf.template`, run `docker compose restart`.

## Using the UI
- **Top bar**: GPU/CPU switch with a live indicator (see below), and the model for the next message. Each entry lists its capabilities (e.g. `qwen3:4b · tools, thinking, rag`). The bar also shows how much of the loaded model is on the GPU.
- **Settings sidebar**:
  - Each model in `api/models.json` with **Pull** (with progress), **Use** and **✕ delete**
  - **Capability badges** on every model, and **filter buttons** to show only models with that capability
  - *Pull another tag*: any model from the Ollama library
  - Temperature, context window, and "show reasoning" for thinking models
- **Images**: the Image button appears only for models with Vision.
- Settings are saved in your browser. Chat history only lasts for the current page session.

## System prompt
The **System prompt** bar at the top of the chat sets how the model behaves for the whole conversation.
It's sent before your messages with every request.
- **Dropdown:** pick a saved prompt, or **None** for the model's default behaviour.
- **Edit** (or click the text): change it. **Use** applies it to this chat only, **Save** updates the selected
  saved prompt, **Save as new…** stores it under a new name, and **Delete** removes the saved prompt.
  Ctrl+Enter applies, Esc cancels.
- Edited text that isn't saved shows as **(edited)** or **Custom**. If you send a message while the editor is
  open, the edited text is used.
- **Changing it mid-conversation** adds a line in the chat ("System prompt changed to …"), and it applies from the next reply.
  **New chat** keeps the current system prompt.

Saved prompts are stored by the API (`api/data/prompts.json`), so they're the same in every browser.
Your current choice is remembered in this browser.

## Model loading
A model is loaded into memory **as soon as you pick it**, so your first question doesn't wait for it to load:
- **Use** in Settings, or choosing a model in the top-bar dropdown → loads it now (the button shows *Loading…*)
- Flipping **GPU | CPU** or changing the **Context window** → reloads it now with the new setting

The preload uses the same settings as chat, so the first message doesn't trigger a second load.
The status next to the GPU/CPU switch shows *Loading…*, then where the model ended up.
Ollama unloads it after `OLLAMA_KEEP_ALIVE` without use (10 minutes by default, set in `backend/.env`).

## GPU or CPU
**Top bar → `GPU | CPU` switch.** Chooses where the model runs for the next message.
- **GPU** (default): Ollama puts as many model layers on the GPU as fit.
- **CPU**: the API sends Ollama `num_gpu: 0`, so no layers go on the GPU.

Switching makes Ollama **reload** the model, so the first reply after a switch includes a few seconds of loading time.

**The indicator next to the switch** shows where the loaded model is *actually* running, as reported by the API (`GET /api/loaded`, which reads Ollama's `/api/ps`):

| Indicator | Meaning |
|---|---|
| 🟢 `GPU 100%` | Whole model is on the GPU |
| 🟡 `Mixed · 60% GPU` | Didn't fully fit in VRAM. The rest runs on the CPU, which is slower. Use a smaller model or a smaller context window |
| 🟠 `CPU` | Running on the CPU (expected in CPU mode) |
| 🔴 `CPU (GPU not used!)` | GPU mode is on, but Ollama can't use the GPU. See `backend/README.md` → Troubleshooting |

**Every reply** shows its device and speed, e.g. `GPU 100% · 160 tokens · 85.0 tok/s`.

**Settings → GPU vs CPU speed test** runs the same prompt (same seed, 160 tokens) with the current model on the GPU and then on the CPU. It shows:
- **Gen tok/s**: how fast the answer is written. This is the speed you notice while chatting.
- **Prompt tok/s**: how fast your input is read. This matters for long prompts and RAG.
- **Load**: time to load the model into memory.
- A summary such as "GPU generates 9× faster than CPU".

The CPU run can take 20–60 seconds with 4B models.

## Tools
**Settings → Tools** controls which tools the models can call:
- **"Let models use tools"** turns tool use on or off for your chats. It only works with models that have the
  **Tools** badge, and the panel tells you if the current model doesn't.
- Each tool has a **checkbox** (on/off) and **Test** (run it yourself with arguments you type).
- **+ HTTP tool** and **+ MCP server** open an editor with a ready-made example to change.
  **Edit** and **✕** change or remove them. MCP servers also have **Turn off/on**.
- **↻ Refresh** asks MCP servers for their current tools.

In a chat, every tool call appears in the reply as `🔧 name(arguments) ✓`. Click it to see the result.
The settings are stored by the API server (`api/data/tools.json`), so they're the same in every browser.
See `api/README.md` → Tools for the formats and examples.

## Capability badges
| Badge | Meaning |
|---|---|
| **Tools** | Function calling: the model can ask your app to run a tool (search, database, API). Needed for agents. |
| **MCP** | Shown on every Tools model. MCP servers are a standard way to give models tools, and any tool-calling model can use them through an MCP client. It isn't a separate model feature. |
| **RAG** | Context window of 32K tokens or more, enough to fit passages retrieved from your documents. Any chat model can do RAG; small context windows make it harder. |
| **Embeddings** | Embedding model: turns text into vectors for document search (the retrieval half of RAG). Can't chat, so it's left out of the chat model picker. |
| **Vision** | Reads attached images. |
| **Thinking** | Can reason step by step before answering. |
| **128K ctx** | Maximum context window. The amount actually used is the *Context window* setting. |

**Where the badges come from:** the API works them out (`GET /api/models`). For **installed** models it asks Ollama, so they're always accurate.
For models **not yet pulled**, they come from `api/models.json`.

> The badges show what each model **can** do. This chat page does plain chat, images and reasoning.
> Tool calling, MCP and RAG need extra code (a tool runner, an MCP client, or a document index) on top.

## Changing the model list
The list now lives in the API server: edit `api/models.json` and refresh the page. See `api/README.md`.

## Security
The UI has no login, and anyone who can open it can pull and delete models.
- Setting `API_KEY` stops other programs from calling the API directly, but anyone who can open the UI can still use it.
- To use the UI outside your own network, put it behind a reverse proxy with authentication (e.g. Caddy or nginx with basic auth), or set `UI_BIND=127.0.0.1`.

## Troubleshooting
- **"API not reachable: 502 Bad Gateway"**: the API server is down or `API_URL` is wrong. Check with `curl <API_URL>/api/health`.
- **"Ollama not reachable at …"**: the UI reached the API, but the API can't reach Ollama. Fix `OLLAMA_URL` in `api/.env`.
- **"Missing or wrong X-API-Key header"**: `API_KEY` in `frontend/.env` doesn't match `api/.env`. Fix it and run `docker compose up -d`.
- **Container keeps restarting**: nginx couldn't resolve the host in `API_URL`. Use an IP address. Check with `docker compose logs frontend`.
- **Replies arrive all at once instead of streaming**: another proxy in front of this one is buffering. Turn buffering off there.
