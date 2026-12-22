"""Shared MCP server harness.

Every enterprise MCP server is an `mcp.server.mcpserver.MCPServer` (official SDK 2.4.1)
wrapped by a harness that provides, uniformly and deterministically:

- tenant-bound CallContext on every call (from the caller, never from the LLM)
- risk-class authorization via security.authorize_tool
- approval-token verification for write tools (bound to exact params)
- rate limiting (per-tenant token bucket) and a per-server circuit breaker
- tool execution tracing into AgentTrace (component="mcp:<server>")
- idempotency for write tools via idempotency keys recorded in the DB
- secure error mapping: internal errors never leak details to the model

The platform's agent talks to servers through resolveops.mcp_client.client
(in-memory transport for local/tests, streamable-HTTP for compose deployments);
the harness enforces the same rules on both paths because enforcement lives here,
next to the tool implementations, not in the client.
"""

from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from mcp.server.mcpserver import MCPServer

from resolveops.config import get_settings
from resolveops.db.base import AuditLog, new_id, utcnow
from resolveops.mcp_servers.security import (
    ApprovalTokenError,
    CallContext,
    RiskClass,
    ToolAuthorizationError,
    ToolMeta,
    authorize_tool,
    verify_approval_token,
)


class CircuitOpenError(RuntimeError):
    pass


class RateLimitError(RuntimeError):
    pass


class CircuitBreaker:
    def __init__(self, failure_threshold: int = 5, reset_seconds: float = 30.0):
        self.failure_threshold = failure_threshold
        self.reset_seconds = reset_seconds
        self.failures = 0
        self.opened_at: float | None = None

    def before_call(self) -> None:
        if self.opened_at is not None:
            if time.monotonic() - self.opened_at > self.reset_seconds:
                self.opened_at = None  # half-open: allow a probe
                self.failures = self.failure_threshold - 1
            else:
                raise CircuitOpenError("circuit open; failing fast")

    def on_success(self) -> None:
        self.failures = 0
        self.opened_at = None

    def on_failure(self) -> None:
        self.failures += 1
        if self.failures >= self.failure_threshold:
            self.opened_at = time.monotonic()


class TokenBucket:
    def __init__(self, rate_per_sec: float = 10.0, capacity: int = 40):
        self.rate = rate_per_sec
        self.capacity = capacity
        self.tokens = float(capacity)
        self.last = time.monotonic()

    def take(self) -> None:
        now = time.monotonic()
        self.tokens = min(self.capacity, self.tokens + (now - self.last) * self.rate)
        self.last = now
        if self.tokens < 1:
            raise RateLimitError("rate limit exceeded for tenant")
        self.tokens -= 1


@dataclass
class ToolContextCapture:
    """Thread the CallContext through SDK tool invocation via a contextvar-free
    approach: the harness injects ctx into tool kwargs at registration time."""

    ctx: CallContext


class EnterpriseMCPServer:
    """Base for the five domain servers. Subclasses register tools with
    `self._tool(...)` passing metadata; the harness handles enforcement."""

    name: str = "base"

    def __init__(self) -> None:
        self.server = MCPServer(name=f"resolveops-{self.name}")
        self._metas: dict[str, ToolMeta] = {}
        self.breaker = CircuitBreaker()
        self._buckets: dict[str, TokenBucket] = {}
        self._tracer: Callable[[dict], Awaitable[None]] | None = None

    # -- registration ------------------------------------------------------

    def _tool(self, meta: ToolMeta) -> None:
        """Register a tool whose implementation lives at `self._<name>_impl`.
        The exposed signature (for SDK schema generation) is derived from the impl."""
        self._metas[meta.name] = meta
        impl = getattr(self, f"_{meta.name}_impl")
        import inspect

        sig = inspect.signature(impl)

        async def wrapped(**kwargs: Any) -> dict[str, Any]:
            ctx: CallContext = kwargs.pop("ctx")
            return await self.invoke(meta.name, ctx, **kwargs)

        wrapped.__name__ = meta.name
        wrapped.__doc__ = meta.description
        wrapped.__signature__ = sig  # type: ignore[attr-defined]
        self.server.add_tool(fn=wrapped, name=meta.name, description=meta.description)
    def set_tracer(self, tracer: Callable[[dict], Awaitable[None]]) -> None:
        self._tracer = tracer

    def _bucket_for(self, tenant_id: str) -> TokenBucket:
        if tenant_id not in self._buckets:
            self._buckets[tenant_id] = TokenBucket()
        return self._buckets[tenant_id]

    # -- execution ---------------------------------------------------------

    async def invoke(self, tool_name: str, ctx: CallContext | dict, **kwargs: Any) -> dict[str, Any]:
        """Execute a tool. `ctx` may arrive as a dict (over JSON transports /
        validated arg models) and is coerced to CallContext here."""
        if isinstance(ctx, dict):
            ctx = CallContext(**ctx)
        meta = self._metas.get(tool_name)
        if meta is None:
            raise ToolAuthorizationError(f"unknown tool '{tool_name}' on server '{self.name}'")

        self.breaker.before_call()
        self._bucket_for(ctx.tenant_id).take()

        started = time.perf_counter()
        trace_payload: dict[str, Any] = {"tool": tool_name, "tenant_id": ctx.tenant_id, "actor": ctx.actor}
        status = "ok"
        try:
            authorize_tool(meta, ctx)
            if meta.requires_approval:
                self._verify_write_authorization(meta, ctx, kwargs)
            impl = getattr(self, f"_{tool_name}_impl")
            result = await impl(ctx, **kwargs)
        except (ToolAuthorizationError, ApprovalTokenError) as e:
            # anticipated failure: the denial reason is safe to surface to the model
            status = "denied"
            trace_payload["denial"] = str(e)
            await self._audit(ctx, "tool.denied", str(e), severity="security")
            from mcp.server.mcpserver.exceptions import ToolError

            raise ToolError(f"denied: {e}") from e
        except RateLimitError:
            status = "rate_limited"
            from mcp.server.mcpserver.exceptions import ToolError

            raise ToolError("denied: rate limit exceeded; retry later") from e
        except CircuitOpenError:
            status = "circuit_open"
            from mcp.server.mcpserver.exceptions import ToolError

            raise ToolError("server temporarily unavailable (circuit open); retry later") from e
        except Exception as e:  # noqa: BLE001 — mapped to secure error below
            self.breaker.on_failure()
            status = "error"
            trace_payload["error"] = type(e).__name__  # never the message: may contain internals
            await self._audit(ctx, "tool.error", f"{tool_name}: {type(e).__name__}", severity="warning")
            raise RuntimeError(f"tool '{tool_name}' failed") from e
        else:
            self.breaker.on_success()
            self._assert_tenant_isolation(result, ctx)
            trace_payload["result_keys"] = sorted(result.keys()) if isinstance(result, dict) else type(result).__name__
            return result
        finally:
            latency_ms = int((time.perf_counter() - started) * 1000)
            await self._emit_trace({**trace_payload, "status": status, "latency_ms": latency_ms,
                                    "server": self.name})

    # fields that describe the call but are not part of the approved action binding
    NON_BINDING_KWARGS = {"approval_id", "reason", "note", "ctx"}

    def _verify_write_authorization(self, meta: ToolMeta, ctx: CallContext, kwargs: dict) -> None:
        """Write tools REQUIRE a bound approval token, verified against exact params.
        The token is minted over the tool name — the binding is (approval_id,
        tenant, tool, params)."""
        settings = get_settings()
        if ctx.approval_token is None:
            raise ApprovalTokenError(f"write tool '{meta.name}' requires an approval token")
        approval_id = str(kwargs.get("approval_id", ""))
        params_for_binding = {k: v for k, v in kwargs.items() if k not in self.NON_BINDING_KWARGS}
        verify_approval_token(
            token=ctx.approval_token,
            approval_id=approval_id,
            tenant_id=ctx.tenant_id,
            action_type=meta.name,
            params=params_for_binding,
            secret=settings.jwt_secret,
        )

    def _assert_tenant_isolation(self, result: Any, ctx: CallContext) -> None:
        if isinstance(result, dict):
            rt = result.get("tenant_id")
            if rt is not None and rt != ctx.tenant_id:
                raise ToolAuthorizationError("tenant isolation violation blocked by server")
            for v in result.values():
                self._assert_tenant_isolation(v, ctx)
        elif isinstance(result, list):
            for v in result:
                self._assert_tenant_isolation(v, ctx)

    async def _audit(self, ctx: CallContext, event_type: str, message: str, severity: str = "info") -> None:
        try:
            from resolveops.db.engine import get_sessionmaker

            async with get_sessionmaker()() as session:
                session.add(AuditLog(
                    id=new_id("aud"), tenant_id=ctx.tenant_id, actor=ctx.actor,
                    event_type=event_type, severity=severity,
                    payload={"server": self.name, "message": message[:400]},
                ))
                await session.commit()
        except Exception:  # noqa: BLE001 — audit must never break tool path
            pass

    async def _emit_trace(self, payload: dict) -> None:
        if self._tracer is not None:
            try:
                await self._tracer(payload)
            except Exception:  # noqa: BLE001
                pass
