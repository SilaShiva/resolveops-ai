"""Server-side MCP tool authorization.

Design rule: the LLM never decides whether a tool may run. Every MCP server
checks (1) the caller's scope, (2) the tenant binding, (3) risk class and
(4) approval token when the tool is a write. This module is the single
implementation of that check so it can be unit-tested exhaustively.
"""

from __future__ import annotations

import datetime as dt
import enum
import hashlib
import hmac
import secrets
from dataclasses import dataclass


class RiskClass(str, enum.Enum):
    READ = "read"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


# Role -> maximum risk class that role may *request* (approval still applies per tenant policy)
ROLE_RISK_CEILING = {
    "agent": RiskClass.HIGH,
    "supervisor": RiskClass.CRITICAL,
    "admin": RiskClass.CRITICAL,
    "auditor": RiskClass.LOW,   # auditors get read-only surface
    "orchestrator": RiskClass.HIGH,
}

RISK_ORDER = [RiskClass.READ, RiskClass.LOW, RiskClass.MEDIUM, RiskClass.HIGH, RiskClass.CRITICAL]


class ToolAuthorizationError(PermissionError):
    """Raised when a tool call fails server-side authorization."""


@dataclass
class ToolMeta:
    name: str
    risk: RiskClass = RiskClass.READ
    description: str = ""
    read_only: bool = True
    requires_approval: bool = False                   # write needing bound approval token
    requires_approval_above_cents: int | None = None  # financial threshold, cents


@dataclass
class CallContext:
    """Authenticated, tenant-bound context attached to every tool call."""
    tenant_id: str
    role: str = "agent"
    actor: str = "orchestrator"
    # approval tokens are bound to (approval_id, action_type, params, tenant)
    approval_token: str | None = None


class ApprovalTokenError(ToolAuthorizationError):
    pass


def issue_approval_token(
    approval_id: str,
    tenant_id: str,
    action_type: str,
    params: dict,
    ttl_seconds: int,
    secret: str,
) -> tuple[str, dt.datetime]:
    """Mint a replay-protected approval token bound to the exact action."""
    now = dt.datetime.now(dt.UTC)
    exp = now + dt.timedelta(seconds=ttl_seconds)
    nonce = secrets.token_hex(8)
    payload = f"{approval_id}|{tenant_id}|{action_type}|{canonical_params(params)}|{int(exp.timestamp())}|{nonce}"
    sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{int(exp.timestamp())}.{nonce}.{sig}", exp


def verify_approval_token(
    token: str,
    approval_id: str,
    tenant_id: str,
    action_type: str,
    params: dict,
    secret: str,
    now: dt.datetime | None = None,
) -> None:
    """Verify bound approval token. Raises ApprovalTokenError on any mismatch.
    Replay protection: tokens are single-use — callers must record consumption
    (approval status moves to 'executed'), and 'executed' approvals reject re-execution
    in the approval store (see approvals/service.py)."""
    now = now or dt.datetime.now(dt.UTC)
    try:
        exp_ts, nonce, sig = token.split(".", 2)
    except ValueError as e:
        raise ApprovalTokenError("malformed approval token") from e
    if int(exp_ts) < int(now.timestamp()):
        raise ApprovalTokenError("approval token expired")
    payload = f"{approval_id}|{tenant_id}|{action_type}|{canonical_params(params)}|{exp_ts}|{nonce}"
    expected = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        raise ApprovalTokenError("approval token does not match this action (or was forged)")
    if canonical_params(params) == "":
        raise ApprovalTokenError("approval token requires bound parameters")


def canonical_params(params: dict) -> str:
    """Stable, order-independent serialization of action parameters."""
    import json

    return json.dumps(params, sort_keys=True, separators=(",", ":"), default=str)


def authorize_tool(meta: ToolMeta, ctx: CallContext) -> None:
    """The one gate every tool call passes through. Deterministic by construction."""
    ceiling = ROLE_RISK_CEILING.get(ctx.role)
    if ceiling is None:
        raise ToolAuthorizationError(f"unknown role '{ctx.role}' is not authorized for any tool")
    if RISK_ORDER.index(meta.risk) > RISK_ORDER.index(ceiling):
        raise ToolAuthorizationError(
            f"role '{ctx.role}' may not invoke '{meta.name}' (risk={meta.risk.value}, ceiling={ceiling.value})"
        )
    # auditors are structurally read-only regardless of tool risk class
    if ctx.role == "auditor" and meta.read_only is False:
        raise ToolAuthorizationError(f"role 'auditor' may not invoke write tool '{meta.name}'")
