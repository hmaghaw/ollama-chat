# Local Chat

Three parts, each in its own folder with its own `docker-compose.yml`, `example.env` and README:

```
browser ──► frontend/ (nginx :8080) ──/api──► api/ (FastAPI :8000) ──► backend/ (Ollama :11434, NVIDIA GPU)
```

| Folder | What it is | Docs |
|---|---|---|
| `backend/` | Ollama on the GPU. Stores and runs the models | [backend/README.md](backend/README.md) |
| `api/` | FastAPI server: chat, tools (built-in, HTTP, MCP), model management, GPU/CPU, speed test. Swagger docs at `:8000/docs` | [api/README.md](api/README.md) |
| `frontend/` | Chat UI and settings, served by nginx | [frontend/README.md](frontend/README.md) |

**Start order:** backend → api → frontend. In each folder:
```bash
cp example.env .env        # Windows: copy example.env .env   (edit if needed)
docker compose up -d       # api: docker compose up -d --build
```
With the defaults, all three run on one machine. To spread them over several servers, change
`OLLAMA_URL` in `api/.env` and `API_URL` in `frontend/.env`.
