# Frontend: Chat UI + model settings

An nginx container that serves the chat page on `UI_PORT` (default **8080**) and forwards `/api` requests to the Ollama backend at `OLLAMA_URL`.
No GPU needed. It can run on the backend machine or on any other server.

```
frontend/
├── docker-compose.yml
├── .env                  UI port + where the backend is
├── nginx.conf.template   OLLAMA_URL is filled in at startup
├── html/
│   ├── index.html        the chat app
│   └── models.json       the model list shown in Settings (with capabilities)
└── README.md
```

## Requirements
- Docker with Compose v2
- A running backend (see `../backend/README.md`) that this server can reach

## 1. Point it at the backend
Edit `.env`:
```
# Backend on the same machine (default):
OLLAMA_URL=http://host.docker.internal:11434

# Backend on another server:
OLLAMA_URL=http://10.0.0.5:11434
```
The port must match `OLLAMA_PORT` in the backend's `.env`.

Check that this server can reach the backend:
```bash
curl http://10.0.0.5:11434/api/version
```

## 2. Start
```bash
cd frontend
docker compose up -d
```
Open `http://<this-server>:8080`. The green dot in Settings means it reached Ollama.

## Settings (`.env`)
| Variable | Default | Meaning |
|---|---|---|
| `UI_PORT` | `8080` | Port the UI is served on |
| `UI_BIND` | `0.0.0.0` | Use `127.0.0.1` to allow only this machine |
| `OLLAMA_URL` | `http://host.docker.internal:11434` | Backend address |

After changing `.env`, run `docker compose up -d`. After editing `nginx.conf.template`, run `docker compose restart`.

## Using the UI
- **Top bar**: choose the model for the next message. Each entry lists its capabilities (e.g. `qwen3:4b · tools, thinking, rag`). The bar also shows how much of the loaded model is on the GPU.
- **Settings sidebar**:
  - Each model in `models.json` with **Pull** (with progress), **Use** and **✕ delete**
  - **Capability badges** on every model, and **filter buttons** to show only models with that capability
  - *Pull another tag*: any model from the Ollama library
  - System prompt, temperature, context window, and "show reasoning" for thinking models
- **Images**: the Image button appears only for models with Vision.
- Settings are saved in your browser. Chat history only lasts for the current page session.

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

**Where the badges come from:** for **installed** models, the UI asks Ollama (`/api/show`), so they're always accurate.
For models **not yet pulled**, they come from `html/models.json`.

> The badges show what each model **can** do. This chat page does plain chat, images and reasoning.
> Tool calling, MCP and RAG need extra code (a tool runner, an MCP client, or a document index) on top.

## Changing the model list
Edit `html/models.json` and refresh the page. No restart needed.
```json
{ "tag": "qwen3:4b", "size": "~2.5 GB", "ctx": 262144, "caps": ["tools", "thinking"], "note": "Reasoning and general chat" }
```
- `caps`: any of `tools`, `vision`, `thinking`, `embedding`. MCP and RAG are worked out automatically.
- `ctx`: maximum context window in tokens (used for the RAG badge and the `ctx` label).
- Both are only used until the model is installed. After that, Ollama's own data takes over.

## Security
The UI has no login, and anyone who can open it can pull and delete models on the backend.
To use it outside your own network, put it behind a reverse proxy with authentication (e.g. Caddy or nginx with basic auth), or set `UI_BIND=127.0.0.1`.

## Troubleshooting
- **Red dot / "Ollama not reachable"**: `OLLAMA_URL` is wrong, the backend is down, or a firewall blocks the backend port.
- **Container keeps restarting**: nginx couldn't resolve the host in `OLLAMA_URL`. Use an IP address. Check with `docker compose logs frontend`.
- **Replies arrive all at once instead of streaming**: another proxy in front of this one is buffering. Turn buffering off there.
