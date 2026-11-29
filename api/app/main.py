"""
Local Chat API: a FastAPI server between the chat UI and Ollama.

    browser → frontend (nginx) → this API → Ollama

Endpoints (all under /api, interactive docs at /docs):
    GET    /api/health             API + Ollama status
    GET    /api/models             model list: catalog + installed, with capabilities
    POST   /api/models/pull        download a model (streams progress)
    DELETE /api/models/{tag}       delete a model
    POST   /api/models/load        load a model into memory now (GPU or CPU)
    GET    /api/loaded             models in memory, and whether they're on GPU or CPU
    POST   /api/chat               chat (streams the reply; can call tools)
    POST   /api/benchmark          one speed-test run on GPU or CPU
    GET    /api/tools              all tools (built-in, HTTP, MCP) and MCP server status
    GET    /api/tools/config       the tool configuration (data/tools.json)
    PUT    /api/tools/config       replace the tool configuration
    PATCH  /api/tools/{name}       switch one tool on or off
    POST   /api/tools/{name}/test  run one tool with given arguments
    GET    /api/prompts            saved system prompts
    POST   /api/prompts            save a new system prompt
    PUT    /api/prompts/{id}       change a saved prompt
    DELETE /api/prompts/{id}       delete a saved prompt
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Literal

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import tools as tl

# ---------------------------------------------------------------------------
# Settings (environment variables, see example.env)
# ---------------------------------------------------------------------------
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
API_KEY = os.getenv("API_KEY", "").strip()
CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]
CATALOG_PATH = Path(os.getenv("MODELS_CATALOG", Path(__file__).resolve().parent.parent / "models.json"))
RAG_MIN_CTX = int(os.getenv("RAG_MIN_CONTEXT", "32768"))

CAP_ORDER = ["tools", "mcp", "rag", "embedding", "vision", "thinking"]
MAX_TOOL_ROUNDS = int(os.getenv("MAX_TOOL_ROUNDS", "5"))   # tool call → answer cycles per message
BENCH_PROMPT = "Explain in about 150 words how a refrigerator keeps food cold."

client: httpx.AsyncClient  # created at startup
_show_cache: dict[str, dict[str, Any]] = {}  # model digest -> {"caps": [...], "ctx": int}


@asynccontextmanager
async def lifespan(_: FastAPI):
    global client
    # read=None: chat replies and model downloads can stream for a long time
    client = httpx.AsyncClient(base_url=OLLAMA_URL, timeout=httpx.Timeout(10.0, read=None))
    yield
    await client.aclose()


app = FastAPI(
    title="Local Chat API",
    version="1.0.0",
    description="Chat and model management on top of Ollama. "
    "If API_KEY is set, send it in the `X-API-Key` header.",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


async def require_key(x_api_key: str | None = Header(default=None)) -> None:
    """If API_KEY is set, every /api call (except /api/health) needs the X-API-Key header."""
    if API_KEY and x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Missing or wrong X-API-Key header")


api = APIRouter(prefix="/api", dependencies=[Depends(require_key)])


# ---------------------------------------------------------------------------
# Request / response models (these also drive the /docs page)
# ---------------------------------------------------------------------------
Device = Literal["gpu", "cpu"]


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    images: list[str] | None = Field(default=None, description="Base64 images, without the data: prefix")
    tool_calls: list[dict[str, Any]] | None = Field(default=None, description="Assistant messages: tools it called")
    tool_name: str | None = Field(default=None, description="Tool messages: which tool this result is from")


class ChatRequest(BaseModel):
    model: str = Field(examples=["qwen3:4b"])
    messages: list[ChatMessage]
    system: str | None = Field(default=None, description="System prompt, added before the messages")
    temperature: float = Field(default=0.7, ge=0, le=2)
    num_ctx: int = Field(default=4096, ge=256, description="Context window in tokens")
    device: Device = "gpu"
    think: bool | None = Field(default=None, description="Show reasoning. Ignored for models without thinking")
    use_tools: bool = Field(default=False, description="Let the model call the enabled tools")
    tools: list[str] | None = Field(default=None, description="Only offer these tools (default: all enabled tools)")


class ModelRef(BaseModel):
    model: str = Field(examples=["gemma3:4b"])


class LoadRequest(BaseModel):
    model: str = Field(examples=["gemma3:4b"])
    device: Device = "gpu"
    num_ctx: int = Field(default=4096, ge=256)


class BenchmarkRequest(BaseModel):
    model: str = Field(examples=["gemma3:4b"])
    device: Device = "gpu"


class DeviceInfo(BaseModel):
    name: str
    kind: Literal["gpu", "cpu", "mixed"]
    gpu_percent: int
    label: str
    size_bytes: int = 0
    expires_at: str | None = None


class ModelInfo(BaseModel):
    tag: str
    installed: bool
    can_chat: bool
    size: str
    note: str = ""
    capabilities: list[str]
    context_length: int
    loaded: DeviceInfo | None = None


class BenchmarkResult(BaseModel):
    model: str
    device: Device
    ran_on: DeviceInfo | None
    tokens: int
    tokens_per_second: float
    prompt_tokens_per_second: float
    load_seconds: float
    total_seconds: float


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def norm(tag: str) -> str:
    """'phi4-mini' and 'phi4-mini:latest' are the same model."""
    return tag if ":" in tag else f"{tag}:latest"


def device_options(device: Device) -> dict[str, Any]:
    """Ollama's num_gpu = layers on the GPU. 0 forces CPU; leaving it out lets Ollama use the GPU."""
    return {"num_gpu": 0} if device == "cpu" else {}


def human_size(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def device_info(m: dict[str, Any] | None) -> DeviceInfo | None:
    """/api/ps gives size (total) and size_vram (on GPU). 100% → GPU, 0% → CPU, else mixed."""
    if not m:
        return None
    size = m.get("size") or 0
    pct = round(m.get("size_vram", 0) / size * 100) if size else 0
    kind = "gpu" if pct >= 99 else "cpu" if pct <= 1 else "mixed"
    label = "GPU 100%" if kind == "gpu" else "CPU" if kind == "cpu" else f"Mixed · {pct}% GPU"
    return DeviceInfo(name=m["name"], kind=kind, gpu_percent=pct, label=label,
                      size_bytes=size, expires_at=m.get("expires_at"))


def ollama_error(r: httpx.Response, body: bytes | None = None) -> HTTPException:
    raw = body if body is not None else r.content
    try:
        msg = json.loads(raw).get("error") or raw.decode()
    except Exception:
        msg = raw.decode(errors="replace") or r.reason_phrase
    status = r.status_code if 400 <= r.status_code < 500 else 502
    return HTTPException(status_code=status, detail=f"Ollama: {msg}")


async def ollama(method: str, path: str, **kw: Any) -> httpx.Response:
    try:
        r = await client.request(method, path, **kw)
    except httpx.HTTPError as e:
        raise HTTPException(status_code=503, detail=f"Ollama not reachable at {OLLAMA_URL}: {e}") from e
    if r.status_code >= 400:
        raise ollama_error(r)
    return r


async def ollama_stream(path: str, payload: dict[str, Any]) -> httpx.Response:
    """Open a streaming request. Errors are raised before any data is sent to the browser."""
    try:
        r = await client.send(client.build_request("POST", path, json=payload), stream=True)
    except httpx.HTTPError as e:
        raise HTTPException(status_code=503, detail=f"Ollama not reachable at {OLLAMA_URL}: {e}") from e
    if r.status_code >= 400:
        body = await r.aread()
        await r.aclose()
        raise ollama_error(r, body)
    return r


async def ndjson_lines(r: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    async for line in r.aiter_lines():
        if line.strip():
            yield json.loads(line)


def emit(obj: dict[str, Any]) -> bytes:
    return (json.dumps(obj) + "\n").encode()


def load_catalog() -> list[dict[str, Any]]:
    """Read models.json on every request, so edits show up without a restart."""
    try:
        return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except json.JSONDecodeError as e:
        raise HTTPException(status_code=500, detail=f"models.json is not valid JSON: {e}") from e


async def show(name: str, digest: str = "") -> dict[str, Any]:
    """Capabilities and context length straight from Ollama, cached per model version."""
    if digest and digest in _show_cache:
        return _show_cache[digest]
    try:
        j = (await ollama("POST", "/api/show", json={"model": name})).json()
    except HTTPException:
        return {"caps": [], "ctx": 0}
    ctx = next((v for k, v in (j.get("model_info") or {}).items() if k.endswith(".context_length")), 0)
    info = {"caps": j.get("capabilities") or [], "ctx": int(ctx or 0)}
    if digest:
        _show_cache[digest] = info
    return info


def build_capabilities(live_caps: list[str], catalog_caps: list[str], ctx: int) -> tuple[list[str], bool]:
    """Returns (capabilities, can_chat). Installed models use Ollama's list; others use models.json."""
    caps = set(live_caps or catalog_caps)
    embed_only = ("embedding" in caps and "completion" not in caps) if live_caps else "embedding" in caps
    if "tools" in caps:
        caps.add("mcp")                     # MCP servers provide tools: any tool-calling model can use them
    if not embed_only and ctx >= RAG_MIN_CTX:
        caps.add("rag")                     # enough context to fit retrieved document passages
    return [c for c in CAP_ORDER if c in caps], not embed_only


async def loaded_models() -> list[DeviceInfo]:
    ps = (await ollama("GET", "/api/ps")).json().get("models") or []
    return [d for d in (device_info(m) for m in ps) if d]


async def loaded_one(model: str) -> DeviceInfo | None:
    try:
        return next((d for d in await loaded_models() if norm(d.name) == norm(model)), None)
    except HTTPException:
        return None


async def supports_thinking(model: str) -> bool:
    return "thinking" in (await show(model))["caps"]


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@app.get("/", include_in_schema=False)
async def root() -> RedirectResponse:
    return RedirectResponse("/docs")


@app.get("/api/health", tags=["status"])
async def health() -> dict[str, Any]:
    """API status and whether Ollama is reachable. No API key needed."""
    try:
        version = (await ollama("GET", "/api/version")).json().get("version", "")
        return {"status": "ok", "ollama": "ok", "ollama_version": version, "ollama_url": OLLAMA_URL,
                "auth": bool(API_KEY)}
    except HTTPException as e:
        raise HTTPException(status_code=503, detail=e.detail) from e


@api.get("/models", response_model=list[ModelInfo], tags=["models"])
async def list_models() -> list[ModelInfo]:
    """Every model from models.json plus anything else installed. Installed models are listed first."""
    tags = (await ollama("GET", "/api/tags")).json().get("models") or []
    installed = {norm(m["name"]): m for m in tags}
    try:
        loaded = {norm(d.name): d for d in await loaded_models()}
    except HTTPException:
        loaded = {}
    lives = await asyncio.gather(*(show(m["name"], m.get("digest", "")) for m in installed.values()))
    live = dict(zip(installed.keys(), lives))

    catalog = load_catalog()
    entries: list[tuple[str, dict[str, Any]]] = [(e["tag"], e) for e in catalog if e.get("tag")]
    in_catalog = {norm(t) for t, _ in entries}
    entries += [(m["name"], {}) for k, m in installed.items() if k not in in_catalog]

    out: list[ModelInfo] = []
    for tag, entry in entries:
        key = norm(tag)
        inst = installed.get(key)
        lv = live.get(key) or {"caps": [], "ctx": 0}
        ctx = lv["ctx"] or int(entry.get("ctx") or 0)
        caps, can_chat = build_capabilities(lv["caps"], entry.get("caps", []), ctx)
        out.append(ModelInfo(
            tag=inst["name"] if inst else tag,
            installed=bool(inst),
            can_chat=can_chat,
            size=human_size(inst["size"]) if inst else entry.get("size", ""),
            note=entry.get("note", ""),
            capabilities=caps,
            context_length=ctx,
            loaded=loaded.get(key),
        ))
    out.sort(key=lambda m: not m.installed)  # stable: keeps models.json order within each group
    return out


@api.post("/models/pull", tags=["models"])
async def pull_model(req: ModelRef) -> StreamingResponse:
    """Download a model. Streams NDJSON lines: {"status", "completed", "total", "percent"}, ending with
    {"status": "success"} or {"error": "..."}."""
    r = await ollama_stream("/api/pull", {"model": req.model, "stream": True})

    async def gen() -> AsyncIterator[bytes]:
        try:
            async for ev in ndjson_lines(r):
                if ev.get("error"):
                    yield emit({"error": ev["error"]})
                    return
                total, done = ev.get("total") or 0, ev.get("completed") or 0
                yield emit({"status": ev.get("status", ""), "completed": done, "total": total,
                            "percent": round(done / total * 100) if total else None})
        except httpx.HTTPError as e:
            yield emit({"error": f"Download interrupted: {e}"})
        finally:
            await r.aclose()

    return StreamingResponse(gen(), media_type="application/x-ndjson")


@api.delete("/models/{tag:path}", tags=["models"])
async def delete_model(tag: str) -> dict[str, str]:
    """Delete a model's files from the backend."""
    await ollama("DELETE", "/api/delete", json={"model": tag})
    return {"deleted": tag}


@api.post("/models/load", tags=["models"])
async def load_model(req: LoadRequest) -> dict[str, Any]:
    """Load a model into memory now, so the first chat message doesn't wait. Uses the same
    num_ctx and device as chat, so chatting afterwards doesn't trigger a reload."""
    t0 = time.perf_counter()
    await ollama("POST", "/api/generate", json={
        "model": req.model, "options": {"num_ctx": req.num_ctx, **device_options(req.device)},
    })
    return {"model": req.model, "load_seconds": round(time.perf_counter() - t0, 2),
            "loaded": await loaded_one(req.model)}


@api.get("/loaded", response_model=list[DeviceInfo], tags=["status"])
async def get_loaded() -> list[DeviceInfo]:
    """Models currently in memory, and how much of each is on the GPU."""
    return await loaded_models()


@api.post("/chat", tags=["chat"])
async def chat(req: ChatRequest) -> StreamingResponse:
    """Chat with a model. Streams NDJSON events, one per line:

    - `{"type": "thinking", "text": "..."}`: reasoning (thinking models, when think is true)
    - `{"type": "content", "text": "..."}`: part of the answer
    - `{"type": "done", "stats": {...}}`: speed, token counts and where the model ran
    - `{"type": "error", "message": "..."}`: something failed mid-reply
    """
    messages = [m.model_dump(exclude_none=True) for m in req.messages]
    if req.system:
        messages.insert(0, {"role": "system", "content": req.system})
    payload: dict[str, Any] = {
        "model": req.model,
        "messages": messages,
        "stream": True,
        "options": {"temperature": req.temperature, "num_ctx": req.num_ctx, **device_options(req.device)},
    }
    if req.think is not None and await supports_thinking(req.model):
        payload["think"] = req.think

    # Tools: only for models that support them, and only the enabled ones
    notices: list[str] = []
    offered: list[dict[str, Any]] = []
    tool_cfg = None
    if req.use_tools:
        if "tools" not in (await show(req.model))["caps"]:
            notices.append(f"{req.model} can't use tools, so it will answer without them.")
        else:
            tool_cfg = tl.load_config()
            resolved = await tl.resolve(tool_cfg)
            offered = [t for t in resolved["tools"] if t["enabled"] and (req.tools is None or t["name"] in req.tools)]
            for srv in resolved["servers"]:
                if srv["status"] == "error":
                    notices.append(f"MCP server '{srv['name']}' is unreachable: {srv['error']}")
            if offered:
                payload["tools"] = tl.to_ollama(offered)
            else:
                notices.append("No tools are enabled.")

    async def open_stream() -> httpx.Response:
        try:
            return await ollama_stream("/api/chat", payload)
        except HTTPException as e:
            if "think" in payload and "think" in str(e.detail).lower():   # model rejected the think flag
                payload.pop("think")
                return await ollama_stream("/api/chat", payload)
            raise

    first = await open_stream()   # errors here become proper HTTP errors (e.g. 404 model not found)

    async def gen() -> AsyncIterator[bytes]:
        convo = payload["messages"]
        added: list[dict[str, Any]] = []      # messages this turn produced, for the client's history
        totals = {"tokens": 0, "eval_ns": 0, "prompt_tokens": 0, "prompt_ns": 0, "load_ns": 0, "total_ns": 0}
        r: httpx.Response | None = first
        for n in notices:
            yield emit({"type": "notice", "text": n})
        try:
            rounds = 0
            while True:
                content, calls = "", []
                async for ev in ndjson_lines(r):
                    if ev.get("error"):
                        yield emit({"type": "error", "message": ev["error"]})
                        return
                    msg = ev.get("message") or {}
                    if msg.get("thinking"):
                        yield emit({"type": "thinking", "text": msg["thinking"]})
                    if msg.get("content"):
                        content += msg["content"]
                        yield emit({"type": "content", "text": msg["content"]})
                    if msg.get("tool_calls"):
                        calls += msg["tool_calls"]
                    if ev.get("done"):
                        totals["tokens"] += ev.get("eval_count") or 0
                        totals["eval_ns"] += ev.get("eval_duration") or 0
                        totals["prompt_tokens"] += ev.get("prompt_eval_count") or 0
                        totals["prompt_ns"] += ev.get("prompt_eval_duration") or 0
                        totals["load_ns"] += ev.get("load_duration") or 0
                        totals["total_ns"] += ev.get("total_duration") or 0
                await r.aclose()
                r = None

                if calls and rounds < MAX_TOOL_ROUNDS:
                    # The model asked for tools: run them, add the results, and let it continue
                    assistant = {"role": "assistant", "content": content, "tool_calls": calls}
                    convo.append(assistant)
                    added.append(assistant)
                    for call in calls:
                        fn = call.get("function") or {}
                        name, args = fn.get("name", ""), fn.get("arguments") or {}
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except json.JSONDecodeError:
                                args = {}
                        yield emit({"type": "tool_call", "name": name, "arguments": args})
                        t0 = time.perf_counter()
                        ok, result = await tl.run_tool(name, args, offered, tool_cfg)
                        yield emit({"type": "tool_result", "name": name, "ok": ok, "result": result,
                                    "seconds": round(time.perf_counter() - t0, 2)})
                        tool_msg = {"role": "tool", "tool_name": name, "content": result}
                        convo.append(tool_msg)
                        added.append(tool_msg)
                    rounds += 1
                    try:
                        r = await open_stream()
                    except HTTPException as e:
                        yield emit({"type": "error", "message": str(e.detail)})
                        return
                    continue

                if calls:   # hit the limit: stop looping
                    yield emit({"type": "notice", "text": f"Stopped after {MAX_TOOL_ROUNDS} rounds of tool calls."})
                added.append({"role": "assistant", "content": content})
                ran_on = await loaded_one(req.model)
                yield emit({"type": "done", "messages": added, "stats": {
                    "tokens": totals["tokens"],
                    "tokens_per_second": round(totals["tokens"] / (totals["eval_ns"] / 1e9), 1) if totals["eval_ns"] else 0,
                    "prompt_tokens": totals["prompt_tokens"],
                    "prompt_tokens_per_second":
                        round(totals["prompt_tokens"] / (totals["prompt_ns"] / 1e9), 1) if totals["prompt_ns"] else 0,
                    "load_seconds": round(totals["load_ns"] / 1e9, 2),
                    "total_seconds": round(totals["total_ns"] / 1e9, 2),
                    "tool_rounds": rounds,
                    "ran_on": ran_on.model_dump() if ran_on else None,
                }})
                return
        except httpx.HTTPError as e:
            yield emit({"type": "error", "message": f"Connection to Ollama lost: {e}"})
        finally:
            if r is not None:
                await r.aclose()   # also stops generation if the browser pressed Stop

    return StreamingResponse(gen(), media_type="application/x-ndjson")


@api.post("/benchmark", response_model=BenchmarkResult, tags=["chat"])
async def benchmark(req: BenchmarkRequest) -> BenchmarkResult:
    """One speed-test run: a fixed prompt, seed and length, on the GPU or the CPU.
    Call it once with device=gpu and once with device=cpu to compare."""
    payload: dict[str, Any] = {
        "model": req.model, "prompt": BENCH_PROMPT, "stream": False,
        "options": {"temperature": 0, "seed": 42, "num_predict": 160, "num_ctx": 2048,
                    **device_options(req.device)},
    }
    if await supports_thinking(req.model):
        payload["think"] = False     # skip hidden reasoning so both runs write the same kind of text
    j = (await ollama("POST", "/api/generate", json=payload)).json()
    n, dur = j.get("eval_count") or 0, j.get("eval_duration") or 0
    pn, pdur = j.get("prompt_eval_count") or 0, j.get("prompt_eval_duration") or 0
    return BenchmarkResult(
        model=req.model, device=req.device, ran_on=await loaded_one(req.model), tokens=n,
        tokens_per_second=round(n / (dur / 1e9), 1) if dur else 0,
        prompt_tokens_per_second=round(pn / (pdur / 1e9), 1) if pdur else 0,
        load_seconds=round((j.get("load_duration") or 0) / 1e9, 2),
        total_seconds=round((j.get("total_duration") or 0) / 1e9, 2),
    )


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
class ToolToggle(BaseModel):
    enabled: bool


class ToolTest(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict, examples=[{"expression": "2 ** 10"}])


@api.get("/tools", tags=["tools"])
async def list_tools(refresh: bool = False) -> dict[str, Any]:
    """All tools (built-in, HTTP and from MCP servers) with their on/off state, plus each MCP server's status.
    MCP tool lists are cached for a minute; `?refresh=true` asks the servers again."""
    return await tl.resolve(refresh=refresh)


@api.get("/tools/config", response_model=tl.ToolsConfig, tags=["tools"])
async def get_tools_config() -> tl.ToolsConfig:
    """The raw tool configuration, as stored in data/tools.json."""
    return tl.load_config()


@api.put("/tools/config", tags=["tools"])
async def put_tools_config(cfg: tl.ToolsConfig) -> dict[str, Any]:
    """Replace the whole tool configuration (add or remove HTTP tools and MCP servers)."""
    try:
        tl.validate_config(cfg)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    tl.save_config(cfg)
    return await tl.resolve(cfg, refresh=True)


@api.patch("/tools/{name}", tags=["tools"])
async def toggle_tool(name: str, body: ToolToggle) -> dict[str, Any]:
    """Switch one tool on or off. For MCP servers, use the server name to switch the whole server."""
    cfg = tl.load_config()
    if name in tl.BUILTINS:
        cfg.builtin[name] = body.enabled
    elif (t := next((t for t in cfg.http_tools if t.name == name), None)) is not None:
        t.enabled = body.enabled
    elif (srv := next((s for s in cfg.mcp_servers if s.name == name), None)) is not None:
        srv.enabled = body.enabled
    else:
        found = next((t for t in (await tl.resolve(cfg))["tools"] if t["name"] == name and t["source"] == "mcp"), None)
        if not found:
            raise HTTPException(status_code=404, detail=f"No tool or MCP server called '{name}'")
        srv = next(s for s in cfg.mcp_servers if s.name == found["server"])
        hidden = set(srv.disabled_tools)
        (hidden.discard if body.enabled else hidden.add)(found["mcp_tool"])
        srv.disabled_tools = sorted(hidden)
    tl.save_config(cfg)
    return await tl.resolve(cfg)


@api.post("/tools/{name}/test", tags=["tools"])
async def test_tool(name: str, body: ToolTest) -> dict[str, Any]:
    """Run one tool directly with the given arguments, without a model. Works even if the tool is switched off."""
    cfg = tl.load_config()
    tools = (await tl.resolve(cfg))["tools"]
    if not any(t["name"] == name for t in tools):
        raise HTTPException(status_code=404, detail=f"No tool called '{name}'")
    t0 = time.perf_counter()
    ok, result = await tl.run_tool(name, body.arguments, tools, cfg)
    return {"name": name, "ok": ok, "result": result, "seconds": round(time.perf_counter() - t0, 2)}


# ---------------------------------------------------------------------------
# Saved system prompts (data/prompts.json)
# ---------------------------------------------------------------------------
PROMPTS_PATH = tl.DATA_DIR / "prompts.json"

STARTER_PROMPTS = [
    {"name": "Helpful assistant",
     "text": "You are a helpful, friendly assistant. Answer clearly and accurately. "
             "If you don't know something, say so."},
    {"name": "Short answers",
     "text": "Answer in at most three sentences. No introductions, no summaries, no lists unless asked."},
    {"name": "Code reviewer",
     "text": "You are a senior software engineer reviewing code. Point out bugs first, then risky patterns, "
             "then style. For each issue, quote the line and show the fix."},
    {"name": "Translator (English ↔ Arabic)",
     "text": "Translate the user's message. If it is in English, translate it to Arabic; if it is in Arabic, "
             "translate it to English. Reply with the translation only."},
]


class PromptIn(BaseModel):
    name: str = Field(min_length=1, max_length=80, examples=["Short answers"])
    text: str = Field(max_length=20000, examples=["Answer in at most three sentences."])


class Prompt(PromptIn):
    id: str


def load_prompts() -> list[Prompt]:
    if not PROMPTS_PATH.exists():
        return [Prompt(id=uuid.uuid4().hex[:8], **p) for p in STARTER_PROMPTS]
    return [Prompt.model_validate(p) for p in json.loads(PROMPTS_PATH.read_text(encoding="utf-8"))]


def save_prompts(prompts: list[Prompt]) -> None:
    tl.DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = PROMPTS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps([p.model_dump() for p in prompts], indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(PROMPTS_PATH)


def _check_name(prompts: list[Prompt], name: str, skip_id: str | None = None) -> str:
    name = name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="The name can't be empty")
    if any(p.name.lower() == name.lower() and p.id != skip_id for p in prompts):
        raise HTTPException(status_code=409, detail=f"A prompt called '{name}' already exists")
    return name


@api.get("/prompts", response_model=list[Prompt], tags=["prompts"])
async def list_prompts() -> list[Prompt]:
    """Saved system prompts. A few starter prompts are included until you save your own changes."""
    prompts = load_prompts()
    if not PROMPTS_PATH.exists():
        save_prompts(prompts)          # keep the starter prompts' ids stable from now on
    return prompts


@api.post("/prompts", response_model=Prompt, status_code=201, tags=["prompts"])
async def create_prompt(body: PromptIn) -> Prompt:
    prompts = load_prompts()
    p = Prompt(id=uuid.uuid4().hex[:8], name=_check_name(prompts, body.name), text=body.text)
    save_prompts([*prompts, p])
    return p


@api.put("/prompts/{prompt_id}", response_model=Prompt, tags=["prompts"])
async def update_prompt(prompt_id: str, body: PromptIn) -> Prompt:
    prompts = load_prompts()
    p = next((x for x in prompts if x.id == prompt_id), None)
    if not p:
        raise HTTPException(status_code=404, detail="Prompt not found")
    p.name, p.text = _check_name(prompts, body.name, skip_id=prompt_id), body.text
    save_prompts(prompts)
    return p


@api.delete("/prompts/{prompt_id}", tags=["prompts"])
async def delete_prompt(prompt_id: str) -> dict[str, str]:
    prompts = load_prompts()
    if not any(p.id == prompt_id for p in prompts):
        raise HTTPException(status_code=404, detail="Prompt not found")
    save_prompts([p for p in prompts if p.id != prompt_id])
    return {"deleted": prompt_id}


app.include_router(api)
