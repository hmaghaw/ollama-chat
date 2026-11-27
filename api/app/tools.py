"""
Tools the models can call.

Three kinds, all configured in data/tools.json (editable from the UI):
  - built-in:  implemented here (time, calculator, fetch a web page)
  - HTTP:      any REST endpoint you describe (URL, method, parameters)
  - MCP:       every tool from an MCP server reachable over streamable HTTP

The chat endpoint offers the enabled tools to the model, runs whatever it calls
(run_tool), and sends the results back.
"""

from __future__ import annotations

import ast
import asyncio
import datetime as dt
import json
import math
import operator
import os
import re
import ssl
import time
from html import unescape
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from pydantic import BaseModel, Field

DATA_DIR = Path(os.getenv("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
CONFIG_PATH = DATA_DIR / "tools.json"
TOOL_TIMEOUT = float(os.getenv("TOOL_TIMEOUT", "30"))
MAX_RESULT_CHARS = int(os.getenv("TOOL_MAX_RESULT_CHARS", "6000"))
MCP_CACHE_SECONDS = 60
NAME_PATTERN = r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$"


# ---------------------------------------------------------------------------
# Configuration (data/tools.json)
# ---------------------------------------------------------------------------
class HttpTool(BaseModel):
    """A REST endpoint the model can call. {placeholders} in the URL are filled from the arguments;
    remaining arguments go in the query string (GET/DELETE) or the JSON body (POST/PUT/PATCH)."""
    name: str = Field(pattern=NAME_PATTERN, examples=["get_weather"])
    description: str = Field(examples=["Current weather for a city"])
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    url: str = Field(examples=["https://wttr.in/{city}?format=3"])
    headers: dict[str, str] = Field(default_factory=dict,
                                    description="Values may use ${ENV_VAR} to read secrets from the API's environment")
    parameters: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}, "required": []},
        description="JSON Schema of the arguments",
    )
    enabled: bool = True


class McpServer(BaseModel):
    """An MCP server reachable over streamable HTTP (e.g. http://host:8765/mcp)."""
    name: str = Field(pattern=NAME_PATTERN, examples=["my_tools"])
    url: str = Field(examples=["http://host.docker.internal:8765/mcp"])
    headers: dict[str, str] = Field(default_factory=dict,
                                    description="e.g. {\"Authorization\": \"Bearer ${MY_TOKEN}\"}")
    enabled: bool = True
    disabled_tools: list[str] = Field(default_factory=list, description="Tools of this server to hide")


class ToolsConfig(BaseModel):
    builtin: dict[str, bool] = Field(default_factory=dict, description="Built-in tool name → enabled")
    http_tools: list[HttpTool] = Field(default_factory=list)
    mcp_servers: list[McpServer] = Field(default_factory=list)


def load_config() -> ToolsConfig:
    if CONFIG_PATH.exists():
        return ToolsConfig.model_validate_json(CONFIG_PATH.read_text(encoding="utf-8"))
    return ToolsConfig()


def save_config(cfg: ToolsConfig) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(cfg.model_dump_json(indent=2), encoding="utf-8")
    tmp.replace(CONFIG_PATH)            # atomic: never leaves a half-written file
    _mcp_cache.clear()


def validate_config(cfg: ToolsConfig) -> None:
    """Names must be unique across built-in and HTTP tools, and across MCP servers."""
    seen = set(BUILTINS)
    for t in cfg.http_tools:
        if t.name in seen:
            raise ValueError(f"Tool name '{t.name}' is already used")
        seen.add(t.name)
    servers = [s.name for s in cfg.mcp_servers]
    dupes = {n for n in servers if servers.count(n) > 1}
    if dupes:
        raise ValueError(f"MCP server name used twice: {', '.join(sorted(dupes))}")
    unknown = set(cfg.builtin) - set(BUILTINS)
    if unknown:
        raise ValueError(f"Unknown built-in tool(s): {', '.join(sorted(unknown))}")


def expand_env(headers: dict[str, str]) -> dict[str, str]:
    """'Bearer ${TOKEN}' → 'Bearer <value of TOKEN>', so secrets can live in .env."""
    return {k: re.sub(r"\$\{(\w+)\}", lambda m: os.getenv(m.group(1), ""), v) for k, v in headers.items()}


def clip(text: str) -> str:
    return text if len(text) <= MAX_RESULT_CHARS else text[:MAX_RESULT_CHARS] + f"\n…[cut at {MAX_RESULT_CHARS} characters]"


# Outgoing HTTPS uses the system certificate store (includes certificates added in certs/).
_ssl = ssl.create_default_context()


# ---------------------------------------------------------------------------
# Built-in tools
# ---------------------------------------------------------------------------
async def tool_time(args: dict[str, Any]) -> str:
    tz_name = (args.get("timezone") or "UTC").strip()
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        return f"Unknown timezone '{tz_name}'. Use an IANA name such as 'Africa/Cairo' or 'Europe/London'."
    now = dt.datetime.now(tz)
    return f"{now:%A %d %B %Y, %H:%M:%S} ({tz_name}, UTC{now:%z})"


_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}
_UNARY = {ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS: dict[str, Callable[..., Any]] = {
    **{n: getattr(math, n) for n in ["sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "log", "log10", "log2",
                                    "exp", "floor", "ceil", "fabs", "radians", "degrees", "factorial"]},
    "abs": abs, "round": round, "min": min, "max": max,
}
_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


def _calc(node: ast.AST) -> Any:
    """Evaluate arithmetic only: numbers, + - * / // % **, and a list of math functions. Nothing else runs."""
    if isinstance(node, ast.Expression):
        return _calc(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        left, right = _calc(node.left), _calc(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 1000:
            raise ValueError("exponent too large")
        return _BIN[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_calc(node.operand))
    if isinstance(node, ast.Name) and node.id in _CONSTS:
        return _CONSTS[node.id]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS and not node.keywords:
        args = [_calc(a) for a in node.args]
        if node.func.id == "factorial" and args and args[0] > 1000:
            raise ValueError("factorial argument too large")
        return _FUNCS[node.func.id](*args)
    raise ValueError(f"not allowed: {ast.unparse(node) if hasattr(ast, 'unparse') else type(node).__name__}")


async def tool_calculator(args: dict[str, Any]) -> str:
    expr = str(args.get("expression", "")).replace("^", "**").replace("×", "*").replace("÷", "/")
    if len(expr) > 300:
        return "Error: expression too long"
    try:
        result = _calc(ast.parse(expr, mode="eval"))
    except ZeroDivisionError:
        return "Error: division by zero"
    except (SyntaxError, ValueError, TypeError, OverflowError) as e:
        return f"Error: {e}"
    if isinstance(result, float) and result.is_integer() and abs(result) < 1e15:
        result = int(result)
    return f"{expr} = {result}"


def _html_to_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr)>", "\n", html)
    text = unescape(re.sub(r"<[^>]+>", " ", html))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


async def tool_fetch_url(args: dict[str, Any]) -> str:
    url = str(args.get("url", "")).strip()
    if not re.match(r"^https?://", url, re.I):
        return "Error: only http:// and https:// URLs are allowed"
    async with httpx.AsyncClient(verify=_ssl, follow_redirects=True, timeout=15,
                                 headers={"User-Agent": "LocalChat/1.0 (+fetch_url tool)"}) as c:
        r = await c.get(url)
    ctype = r.headers.get("content-type", "")
    body = r.text[:2_000_000]
    text = _html_to_text(body) if "html" in ctype else body
    return clip(f"HTTP {r.status_code} · {url}\n\n{text}")


BUILTINS: dict[str, dict[str, Any]] = {
    "get_current_time": {
        "description": "Get the current date and time, optionally in a given timezone.",
        "parameters": {"type": "object", "properties": {
            "timezone": {"type": "string", "description": "IANA timezone, e.g. 'Africa/Cairo'. Default UTC."}}},
        "default": True, "run": tool_time,
    },
    "calculator": {
        "description": "Evaluate a math expression exactly, e.g. '(17.5 * 3) / 4' or 'sqrt(2) * pi'. "
                       "Use this for any arithmetic instead of calculating in your head.",
        "parameters": {"type": "object", "properties": {
            "expression": {"type": "string", "description": "The expression to evaluate"}},
            "required": ["expression"]},
        "default": True, "run": tool_calculator,
    },
    "fetch_url": {
        "description": "Download a web page and return its text. Use it to read a URL the user gives you.",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string", "description": "Full http(s) URL"}}, "required": ["url"]},
        # Off by default: it lets the model make requests from the API server, including to your local network.
        "default": False, "run": tool_fetch_url,
    },
}


# ---------------------------------------------------------------------------
# HTTP tools
# ---------------------------------------------------------------------------
async def run_http_tool(tool: HttpTool, args: dict[str, Any]) -> str:
    args = dict(args)
    url = tool.url
    for key in re.findall(r"\{(\w+)\}", url):
        url = url.replace("{" + key + "}", quote(str(args.pop(key, "")), safe=""))
    kw: dict[str, Any] = {"params": args} if tool.method in ("GET", "DELETE") else {"json": args}
    async with httpx.AsyncClient(verify=_ssl, follow_redirects=True, timeout=TOOL_TIMEOUT) as c:
        r = await c.request(tool.method, url, headers=expand_env(tool.headers), **kw)
    return clip(f"HTTP {r.status_code}\n{r.text}")


# ---------------------------------------------------------------------------
# MCP servers (streamable HTTP transport)
# ---------------------------------------------------------------------------
_mcp_cache: dict[str, tuple[float, list[dict[str, Any]] | None, str | None]] = {}  # name → (time, tools, error)


async def _mcp_call(server: McpServer, fn: Callable[[Any], Awaitable[Any]]) -> Any:
    from mcp import ClientSession
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

    async def go() -> Any:
        async with create_mcp_http_client(headers=expand_env(server.headers)) as http:
            async with streamable_http_client(server.url, http_client=http) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    return await fn(session)

    return await asyncio.wait_for(go(), timeout=TOOL_TIMEOUT)


def _err(e: BaseException) -> str:
    # anyio wraps failures in exception groups; show the first real cause
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    return f"{type(e).__name__}: {e}" if str(e) else type(e).__name__


async def mcp_list(server: McpServer, refresh: bool = False) -> tuple[list[dict[str, Any]], str | None]:
    cached = _mcp_cache.get(server.name)
    if cached and not refresh and time.time() - cached[0] < MCP_CACHE_SECONDS:
        return cached[1] or [], cached[2]

    async def fetch(session: Any) -> list[dict[str, Any]]:
        res = await session.list_tools()
        return [{
            "name": t.name,
            "description": t.description or "",
            "parameters": getattr(t, "input_schema", None) or getattr(t, "inputSchema", None)
                          or {"type": "object", "properties": {}},
        } for t in res.tools]

    try:
        tools, error = await _mcp_call(server, fetch), None
    except Exception as e:  # noqa: BLE001 - report any connection problem to the UI
        tools, error = [], _err(e)
    _mcp_cache[server.name] = (time.time(), tools, error)
    return tools, error


async def run_mcp_tool(server: McpServer, tool: str, args: dict[str, Any]) -> tuple[bool, str]:
    async def call(session: Any) -> Any:
        return await session.call_tool(tool, args)

    res = await _mcp_call(server, call)
    parts = []
    for c in res.content:
        parts.append(c.text if getattr(c, "type", "") == "text" else f"[{getattr(c, 'type', 'content')} content]")
    is_error = bool(getattr(res, "is_error", getattr(res, "isError", False)))
    return not is_error, clip("\n".join(parts) or "(no output)")


# ---------------------------------------------------------------------------
# All tools, resolved
# ---------------------------------------------------------------------------
async def resolve(cfg: ToolsConfig | None = None, refresh: bool = False) -> dict[str, Any]:
    """Every tool with its source and on/off state, plus the status of each MCP server."""
    cfg = cfg or load_config()
    tools: list[dict[str, Any]] = []
    for name, b in BUILTINS.items():
        tools.append({"name": name, "description": b["description"], "parameters": b["parameters"],
                      "source": "builtin", "server": None, "enabled": cfg.builtin.get(name, b["default"])})
    for t in cfg.http_tools:
        tools.append({"name": t.name, "description": t.description, "parameters": t.parameters,
                      "source": "http", "server": None, "enabled": t.enabled})

    servers = []
    listed = await asyncio.gather(*(mcp_list(s, refresh) for s in cfg.mcp_servers if s.enabled))
    results = dict(zip([s.name for s in cfg.mcp_servers if s.enabled], listed))
    taken = {t["name"] for t in tools}
    for s in cfg.mcp_servers:
        found, error = results.get(s.name, ([], None))
        servers.append({"name": s.name, "url": s.url, "enabled": s.enabled, "error": error,
                        "tool_count": len(found), "status": "off" if not s.enabled else "error" if error else "ok"})
        for t in found:
            name = t["name"] if t["name"] not in taken else f"{s.name}__{t['name']}"   # avoid clashes
            taken.add(name)
            tools.append({**t, "name": name, "mcp_tool": t["name"], "source": "mcp", "server": s.name,
                          "enabled": t["name"] not in s.disabled_tools})
    return {"tools": tools, "servers": servers}


def to_ollama(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ollama's tool format."""
    return [{"type": "function", "function": {
        "name": t["name"], "description": t["description"],
        "parameters": t["parameters"] or {"type": "object", "properties": {}}}} for t in tools]


async def run_tool(name: str, args: dict[str, Any], tools: list[dict[str, Any]],
                   cfg: ToolsConfig | None = None) -> tuple[bool, str]:
    """Run one tool. Returns (ok, result text). Never raises: errors become text the model can read."""
    cfg = cfg or load_config()
    tool = next((t for t in tools if t["name"] == name), None)
    if not tool:
        return False, f"Error: there is no tool called '{name}'"
    if not isinstance(args, dict):
        return False, "Error: arguments must be a JSON object"
    try:
        if tool["source"] == "builtin":
            result = await asyncio.wait_for(BUILTINS[name]["run"](args), timeout=TOOL_TIMEOUT)
            return not result.startswith(("Error", "Unknown timezone")), result
        if tool["source"] == "http":
            http = next(t for t in cfg.http_tools if t.name == name)
            return True, await run_http_tool(http, args)
        server = next(s for s in cfg.mcp_servers if s.name == tool["server"])
        return await run_mcp_tool(server, tool["mcp_tool"], args)
    except asyncio.TimeoutError:
        return False, f"Error: '{name}' timed out after {TOOL_TIMEOUT:.0f} s"
    except Exception as e:  # noqa: BLE001 - give the model a readable error instead of failing the chat
        return False, f"Error running '{name}': {_err(e)}"
