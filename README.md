# Local Chat

```
browser ──► frontend/ (nginx, :8080) ──/api──► backend/ (Ollama, :11434, NVIDIA GPU)
```

- **`backend/`**: Ollama on the GPU. Setup and NVIDIA requirements are in [backend/README.md](backend/README.md).
- **`frontend/`**: chat UI and model picker. Setup is in [frontend/README.md](frontend/README.md).

Start the backend first, then the frontend. Each folder has its own `docker-compose.yml` and `.env`, and they can run on the same machine or on different servers.
