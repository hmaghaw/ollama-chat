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
│   └── models.json       the model list shown in Settings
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
- **Top bar**: choose the model for the next message, and see how much of the loaded model is on the GPU.
- **Settings sidebar**:
  - Each model in `models.json` with **Pull** (with progress), **Use** and **✕ delete**
  - *Pull another tag*: any model from the Ollama library
  - System prompt, temperature, context window, and "show reasoning" for thinking models (qwen3)
- **Images**: the Image button appears only for models marked `"vision": true` (gemma3:4b).
- Settings are saved in your browser. Chat history only lasts for the current page session.

## Changing the model list
Edit `html/models.json` and refresh the page. No restart needed.
```json
{ "tag": "gemma3:4b", "size": "3.3 GB", "note": "Reads images", "vision": true }
```
Optional flags: `"vision": true` turns on image upload. `"thinking": true` turns on the reasoning toggle.

## Security
The UI has no login, and anyone who can open it can pull and delete models on the backend.
To use it outside your own network, put it behind a reverse proxy with authentication (e.g. Caddy or nginx with basic auth), or set `UI_BIND=127.0.0.1`.

## Troubleshooting
- **Red dot / "Ollama not reachable"**: `OLLAMA_URL` is wrong, the backend is down, or a firewall blocks the backend port.
- **Container keeps restarting**: nginx couldn't resolve the host in `OLLAMA_URL`. Use an IP address. Check with `docker compose logs frontend`.
- **Replies arrive all at once instead of streaming**: another proxy in front of this one is buffering. Turn buffering off there.
