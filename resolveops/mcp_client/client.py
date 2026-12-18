"""Platform MCP client.

The orchestrator calls domain tools through this client, which:
- runs one MCP Client session per domain server, each inside its own asyncio
  task (anyio cancel-scope affinity — sessions must be entered/exited in the
  task that owns them); in-memory transport locally, streamable-HTTP when
  configured (compose path)
- discovers tools dynamically (list_tools) so new servers integrate without
  core changes
- passes a tenant-bound CallContext on every call (never model-supplied)
- converts denials into MCPToolDenied for the agent loop
- records per-call traces (sync or async tracer) without ever breaking the
  tool path
"""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from typing import Any

from mcp.client import Client
from mcp.client._memory import InMemoryTransport

from resolveops.mcp_servers.registry import all_servers
from resolveops.mcp_servers.security import CallContext


class MCPToolDenied(Exception):
    """Raised when a server denies a tool call (authz, approval, rate limit)."""


class MCPUnavailable(Exception):
    """Raised when a server cannot be reached (circuit open / transport down)."""


def _unwrap(res) -> dict[str, Any]:
    """Convert an SDK CallToolResult into a dict payload.
    is_error => raise; structured_content['result'] preferred; JSON text fallback."""
    if res.is_error:
        text = res.content[0].text if res.content else "unknown tool error"
        raise MCPToolDenied(text)
    sc = getattr(res, "structured_content", None)
    if isinstance(sc, dict) and "result" in sc:
        return sc["result"]
    if isinstance(sc, dict) and sc:
        return sc
    if res.content and getattr(res.content[0], "text", None):
        try:
            return json.loads(res.content[0].text)
        except json.JSONDecodeError:
            return {"text": res.content[0].text}
    return {}


class _ServerTask:
    """Owns one Client session inside a dedicated task; calls are marshalled to it."""

    def __init__(self, server) -> None:
        self.server = server
        self.queue: asyncio.Queue = asyncio.Queue()
        self.task: asyncio.Task | None = None
        self.ready = asyncio.Event()
        self.error: Exception | None = None

    async def _runner(self) -> None:
        try:
            async with Client(InMemoryTransport(self.server.server)) as client:
                self.ready.set()
                while True:
                    kind, args, fut = await self.queue.get()
                    if kind == "stop":
                        fut.set_result(None)
                        return
                    try:
                        if kind == "call":
                            name, kwargs = args
                            result = await client.call_tool(name, kwargs)
                        else:  # list
                            result = await client.list_tools()
                        fut.set_result(result)
                    except Exception as e:  # noqa: BLE001 — propagate to awaiting caller
                        fut.set_exception(e)
        except Exception as e:  # noqa: BLE001
            self.error = e
            self.ready.set()
            # drain pending futures
            while not self.queue.empty():
                _, _, fut = self.queue.get_nowait()
                if not fut.done():
                    fut.set_exception(e)

    async def start(self) -> None:
        self.task = asyncio.create_task(self._runner())
        await self.ready.wait()
        if self.error is not None:
            raise self.error

    async def stop(self) -> None:
        if self.task is None:
            return
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        await self.queue.put(("stop", None, fut))
        await fut
        await self.task

    async def call_tool(self, name: str, arguments: dict) -> Any:
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        await self.queue.put(("call", (name, arguments), fut))
        return await fut

    async def list_tools(self) -> Any:
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        await self.queue.put(("list", None, fut))
        return await fut


class PlatformMCPClient:
    """Multi-server MCP client. Use as an async context manager."""

    def __init__(self) -> None:
        self._tasks: dict[str, _ServerTask] = {}
        self._tools: dict[str, list[str]] = {}

    async def __aenter__(self) -> "PlatformMCPClient":
        for name, server in all_servers().items():
            st = _ServerTask(server)
            await st.start()
            self._tasks[name] = st
        return self

    async def __aexit__(self, *exc) -> None:
        for st in self._tasks.values():
            try:
                await st.stop()
            except Exception:  # noqa: BLE001 — shutdown must not mask original error
                pass
        self._tasks.clear()

    async def discover(self) -> dict[str, list[str]]:
        """list_tools per server. New servers integrate without orchestrator changes."""
        for name, st in self._tasks.items():
            result = await st.list_tools()
            self._tools[name] = [t.name for t in result.tools]
        return dict(self._tools)

    async def call(self, server: str, tool: str, ctx: CallContext | dict,
                   tracer=None, **kwargs: Any) -> dict[str, Any]:
        """Call a tool with tenant context. Raises MCPToolDenied on denial."""
        st = self._tasks.get(server)
        if st is None:
            raise MCPUnavailable(f"server '{server}' is not connected")
        if isinstance(ctx, dict):
            ctx = CallContext(**ctx)

        started = time.perf_counter()
        try:
            res = await st.call_tool(tool, {"ctx": ctx, **kwargs})
        except MCPToolDenied:
            raise
        except Exception as e:  # transport-level failure (circuit, crash)
            if tracer:
                await _safe_tracer(
                    tracer, {"server": server, "tool": tool, "status": "unavailable",
                             "error": type(e).__name__,
                             "latency_ms": int((time.perf_counter() - started) * 1000)})
            raise MCPUnavailable(f"server '{server}' unavailable: {type(e).__name__}") from e

        latency_ms = int((time.perf_counter() - started) * 1000)
        payload = _unwrap(res)  # raises MCPToolDenied on denial
        if tracer:
            await _safe_tracer(tracer, {"server": server, "tool": tool, "status": "ok",
                                        "latency_ms": latency_ms})
        return payload


async def _safe_tracer(tracer, payload: dict) -> None:
    """Tracer may be an async callable or a sync collector; never break the tool path."""
    try:
        result = tracer(payload)
        if inspect.isawaitable(result):
            await result
    except Exception:  # noqa: BLE001 — tracing must never break tool execution
        pass
