# ADR-004: Official MCP SDK 2.4.1 with task-per-session client architecture

## Status
Accepted (2026-12-27)

## Context
The official `mcp` Python SDK released 2.x with breaking API changes from 1.x
(FastMCP → MCPServer, camelCase → snake_case fields, in-memory transport moved
to `mcp.client._memory`). Tutorials and older docs describe 1.x. Anyio's
cancel-scope model also constrains how client sessions may be opened/closed
(a session must be entered and exited from the same task).

## Decision
1. Target SDK 2.4.1 (current) and verify the actual installed API surface by
   inspection before writing server code (no 1.x assumptions).
2. All domain servers subclass a shared `EnterpriseMCPServer` harness that
   wraps `MCPServer` and implements server-side authorization uniformly.
3. The platform client runs one MCP `Client` session per server, each in its
   own asyncio task with a request queue (anyio cancel-scope affinity); callers
   await futures instead of sharing transport handles across tasks.
4. CallContext (tenant, role, approval token) is passed per-call as a tool
   argument and coerced in the harness — the same mechanism works over
   streamable-HTTP in the compose deployment.

## Consequences
- Immune to the 1.x/2.x doc confusion; verified by real client↔server tests.
- Risk: private-ish paths (`mcp.client._memory`) — acceptable for the SDK
  version pinned in requirements; revisited on upgrade.
