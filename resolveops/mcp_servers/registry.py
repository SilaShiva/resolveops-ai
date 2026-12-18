"""MCP server registry: builds all five domain servers and documents how a
new enterprise customer connects additional servers without core rewrites.

Extending: subclass EnterpriseMCPServer, register tools with metadata, add
the instance here. The platform client discovers tools dynamically via MCP
list_tools — no orchestrator changes required for new read tools.
"""

from __future__ import annotations

from resolveops.mcp_servers.analytics_server import OperationalAnalyticsServer
from resolveops.mcp_servers.knowledge_server import KnowledgeServer
from resolveops.mcp_servers.orders_server import OrderManagementServer
from resolveops.mcp_servers.payments_server import PaymentsRefundsServer
from resolveops.mcp_servers.support_server import CustomerSupportServer

SERVER_FACTORIES = {
    "orders": OrderManagementServer,
    "payments": PaymentsRefundsServer,
    "knowledge": KnowledgeServer,
    "support": CustomerSupportServer,
    "analytics": OperationalAnalyticsServer,
}

_cache: dict[str, object] = {}


def get_server(name: str):
    """Process-wide singleton per server (tools carry no state; ctx is per-call)."""
    if name not in _cache:
        _cache[name] = SERVER_FACTORIES[name]()
    return _cache[name]


def all_servers() -> dict[str, object]:
    return {name: get_server(name) for name in SERVER_FACTORIES}
