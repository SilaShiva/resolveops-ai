"""FastAPI application: auth, cases, approvals, knowledge, MCP admin,
observability, analytics — all live endpoints behind RBAC."""

from __future__ import annotations

import datetime as dt

from fastapi import Depends, FastAPI, HTTPException, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from resolveops.api.auth import (
    create_access_token,
    get_current_user,
    require_agent,
    require_admin,
    require_supervisor,
    verify_password,
)
from resolveops.config import get_settings
from resolveops.db.base import (
    AgentTrace,
    ApprovalRequest,
    AuditLog,
    CaseMessage,
    Customer,
    Order,
    SupportCase,
    Tenant,
    User,
    ensure_utc,
    new_id,
    utcnow,
)
from resolveops.db.engine import get_db, init_db
from resolveops.mcp_servers.security import CallContext

app = FastAPI(title="ResolveOps AI", version="0.1.0",
              description="Enterprise agentic AI platform for customer operations")

app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                   allow_headers=["*"])


@app.on_event("startup")
async def startup() -> None:
    await init_db()


# Serve the console (build-free SPA) at /app
from fastapi.staticfiles import StaticFiles  # noqa: E402
from fastapi.responses import FileResponse   # noqa: E402
from pathlib import Path                     # noqa: E402

_FRONTEND = Path(__file__).resolve().parents[1] / "frontend"


@app.get("/app", include_in_schema=False)
async def console():
    return FileResponse(_FRONTEND / "index.html")


app.mount("/app", StaticFiles(directory=_FRONTEND), name="console")


# --------------------------------------------------------------------------
# Schemas
# --------------------------------------------------------------------------

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: str
    tenant_id: str


class CaseCreate(BaseModel):
    subject: str = Field(min_length=3, max_length=300)
    message: str = Field(min_length=1, max_length=8000)
    order_id: str | None = None
    customer_id: str | None = None
    channel: str = "api"


class RunResponse(BaseModel):
    case_id: str
    status: str
    intent: str | None
    response_text: str
    citations: list[str]
    resolution_type: str | None
    refund_amount_cents: int
    approval_id: str | None
    security_events: list[str]
    latency_ms: int


class ApprovalDecision(BaseModel):
    decision: str  # approve | reject
    note: str | None = None


# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------

@app.post("/api/auth/token", response_model=TokenResponse)
async def login(form: OAuth2PasswordRequestForm = Depends(), db: AsyncSession = Depends(get_db)):
    row = await db.execute(select(User).where(User.email == form.username))
    user = row.scalar_one_or_none()
    if user is None or not verify_password(form.password, user.password_hash):
        raise HTTPException(401, "invalid credentials")
    return TokenResponse(access_token=create_access_token(user.id, user.tenant_id, user.role),
                         role=user.role, tenant_id=user.tenant_id)


@app.get("/api/me")
async def me(user=Depends(get_current_user)):
    return {"user_id": user.id, "email": user.email, "role": user.role,
            "tenant_id": user.tenant_id}


# --------------------------------------------------------------------------
# Cases
# --------------------------------------------------------------------------

@app.get("/api/cases")
async def list_cases(status: str | None = None, limit: int = 50, offset: int = 0,
                     user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    q = select(SupportCase).where(SupportCase.tenant_id == user.tenant_id)
    if status:
        q = q.where(SupportCase.status == status)
    q = q.order_by(desc(SupportCase.created_at)).limit(min(limit, 200)).offset(offset)
    rows = (await db.execute(q)).scalars().all()
    total = (await db.execute(select(func.count(SupportCase.id))
                              .where(SupportCase.tenant_id == user.tenant_id))).scalar_one()
    return {"total": total, "cases": [
        {"id": c.id, "subject": c.subject, "status": c.status, "intent": c.intent,
         "priority": c.priority, "created_at": c.created_at.isoformat(),
         "sla_due_at": c.sla_due_at.isoformat() if c.sla_due_at else None}
        for c in rows]}


@app.post("/api/cases")
async def create_case(body: CaseCreate, user=Depends(require_agent),
                      db: AsyncSession = Depends(get_db)):
    tenant = await db.get(Tenant, user.tenant_id)
    cfg = tenant.config if tenant else {}
    case = SupportCase(
        id=new_id("case"), tenant_id=user.tenant_id, customer_id=body.customer_id,
        order_id=body.order_id, channel=body.channel, subject=body.subject,
        message=body.message, status="open",
        sla_due_at=utcnow() + dt.timedelta(hours=int(cfg.get("sla_first_response_hours", 4))),
    )
    db.add(case)
    await db.commit()
    return {"case_id": case.id, "status": case.status}


@app.get("/api/cases/{case_id}")
async def get_case(case_id: str, user=Depends(get_current_user),
                   db: AsyncSession = Depends(get_db)):
    case = await db.get(SupportCase, case_id)
    if case is None or case.tenant_id != user.tenant_id:
        raise HTTPException(404, "case not found in this tenant")
    msgs = (await db.execute(select(CaseMessage).where(CaseMessage.case_id == case_id)
                             .order_by(CaseMessage.created_at))).scalars().all()
    traces = (await db.execute(select(AgentTrace).where(AgentTrace.case_id == case_id)
                               .order_by(AgentTrace.created_at))).scalars().all()
    return {
        "id": case.id, "subject": case.subject, "message": case.message,
        "status": case.status, "intent": case.intent, "complexity": case.complexity,
        "priority": case.priority, "order_id": case.order_id,
        "resolution": case.resolution,
        "created_at": case.created_at.isoformat(),
        "messages": [{"author": m.author, "content": m.content,
                      "created_at": m.created_at.isoformat()} for m in msgs],
        "traces": [{"step_kind": t.step_kind, "component": t.component,
                    "summary": t.summary, "payload": t.payload,
                    "created_at": t.created_at.isoformat()} for t in traces],
    }


@app.post("/api/cases/{case_id}/run", response_model=RunResponse)
async def run_case(case_id: str, user=Depends(require_agent)):
    """Run the agentic pipeline on a case. Tenant comes from the token,
    never from the request body."""
    from resolveops.orchestration.orchestrator import Orchestrator, OrchestratorError

    orch = Orchestrator()
    try:
        r = await orch.run_case(case_id, tenant_id=user.tenant_id, role=user.role)
    except OrchestratorError as e:
        raise HTTPException(404, str(e))
    return RunResponse(
        case_id=r.case_id, status=r.status, intent=r.intent,
        response_text=r.response_text, citations=r.citations,
        resolution_type=r.resolution_type, refund_amount_cents=r.refund_amount_cents,
        approval_id=r.approval_id, security_events=r.security_events,
        latency_ms=r.latency_ms)


# --------------------------------------------------------------------------
# Approvals
# --------------------------------------------------------------------------

@app.get("/api/approvals")
async def list_approvals(status_filter: str | None = None,
                         user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    q = select(ApprovalRequest).where(ApprovalRequest.tenant_id == user.tenant_id)
    if status_filter:
        q = q.where(ApprovalRequest.status == status_filter)
    q = q.order_by(desc(ApprovalRequest.created_at)).limit(100)
    rows = (await db.execute(q)).scalars().all()
    return {"approvals": [
        {"id": a.id, "case_id": a.case_id, "action_type": a.action_type,
         "action_params": a.action_params, "risk_level": a.risk_level,
         "justification": a.justification, "evidence": a.evidence,
         "financial_impact_cents": a.financial_impact_cents,
         "status": a.status, "requested_by": a.requested_by,
         "decided_by": a.decided_by, "created_at": a.created_at.isoformat()}
        for a in rows]}


@app.post("/api/approvals/{approval_id}/decide")
async def decide(approval_id: str, body: ApprovalDecision,
                 user=Depends(require_supervisor)):
    from resolveops.approvals.service import ApprovalError, decide_approval

    try:
        result = await decide_approval(approval_id, user.tenant_id, body.decision,
                                       decided_by=user.email, note=body.note)
    except ApprovalError as e:
        raise HTTPException(409, str(e))
    return result


@app.post("/api/approvals/{approval_id}/execute")
async def execute(approval_id: str, user=Depends(require_supervisor)):
    from resolveops.approvals.service import ApprovalError, execute_approved_action

    try:
        result = await execute_approved_action(approval_id, user.tenant_id,
                                               role=user.role, actor=user.email)
    except ApprovalError as e:
        raise HTTPException(409, str(e))
    return result


# --------------------------------------------------------------------------
# Knowledge management
# --------------------------------------------------------------------------

@app.get("/api/knowledge/documents")
async def list_documents(user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    from resolveops.db.base import PolicyDocument

    rows = (await db.execute(
        select(PolicyDocument).where(PolicyDocument.tenant_id == user.tenant_id)
        .order_by(PolicyDocument.policy_key, desc(PolicyDocument.version)))).scalars().all()
    return {"documents": [
        {"id": d.id, "policy_key": d.policy_key, "version": d.version,
         "title": d.title, "effective_from": d.effective_from.isoformat(),
         "superseded": bool(d.superseded_by), "restricted": bool(d.restricted_roles),
         "chars": len(d.body_markdown)}
        for d in rows]}


@app.post("/api/knowledge/ingest")
async def ingest(policy_key: str, file: UploadFile = File(...),
                 user=Depends(require_admin)):
    from resolveops.rag.ingestion import ingest_markdown

    raw = await file.read()
    result = await ingest_markdown(tenant_id=user.tenant_id,
                                   filename=file.filename or "upload.md",
                                   raw=raw, policy_key=policy_key)
    return result


@app.post("/api/knowledge/retrieval-test")
async def retrieval_test(query: str, top_k: int = 5, user=Depends(get_current_user)):
    from resolveops.rag.retrieval import HybridRetriever

    retriever = HybridRetriever()
    hits = await retriever.retrieve(user.tenant_id, user.role, query, top_k=top_k)
    return {"hits": [
        {"citation": h.citation, "heading": h.heading, "score": round(h.score, 4),
         "superseded": h.superseded, "content": h.content[:300]}
        for h in hits]}


# --------------------------------------------------------------------------
# MCP admin
# --------------------------------------------------------------------------

@app.get("/api/mcp/servers")
async def mcp_servers(user=Depends(get_current_user)):
    """Live tool discovery over real MCP sessions."""
    from resolveops.mcp_client.client import PlatformMCPClient
    from resolveops.mcp_servers.registry import all_servers

    servers = []
    async with PlatformMCPClient() as mcp:
        tools = await mcp.discover()
        for name, server in all_servers().items():
            servers.append({
                "name": name,
                "tools": tools.get(name, []),
                "tool_count": len(tools.get(name, [])),
                "health": "connected",
            })
    return {"servers": servers}


# --------------------------------------------------------------------------
# Observability & analytics
# --------------------------------------------------------------------------

@app.get("/api/observability/traces")
async def list_traces(case_id: str | None = None, limit: int = 100,
                      user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    q = select(AgentTrace).where(AgentTrace.tenant_id == user.tenant_id)
    if case_id:
        q = q.where(AgentTrace.case_id == case_id)
    q = q.order_by(desc(AgentTrace.created_at)).limit(min(limit, 500))
    rows = (await db.execute(q)).scalars().all()
    return {"traces": [
        {"id": t.id, "case_id": t.case_id, "step_kind": t.step_kind,
         "component": t.component, "summary": t.summary,
         "token_in": t.token_in, "token_out": t.token_out,
         "cost_usd_micro": t.cost_usd_micro,
         "created_at": t.created_at.isoformat()}
        for t in rows]}


@app.get("/api/observability/audit")
async def list_audit(severity: str | None = None, limit: int = 100,
                     user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    q = select(AuditLog).where(AuditLog.tenant_id == user.tenant_id)
    if severity:
        q = q.where(AuditLog.severity == severity)
    q = q.order_by(desc(AuditLog.created_at)).limit(min(limit, 500))
    rows = (await db.execute(q)).scalars().all()
    return {"events": [
        {"id": a.id, "actor": a.actor, "event_type": a.event_type,
         "severity": a.severity, "payload": a.payload,
         "created_at": a.created_at.isoformat()}
        for a in rows]}


@app.get("/api/analytics/command-center")
async def command_center(user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    tid = user.tenant_id
    now = utcnow()
    since = now - dt.timedelta(days=30)
    total = (await db.execute(select(func.count(SupportCase.id)).where(
        SupportCase.tenant_id == tid, SupportCase.created_at >= since))).scalar_one()
    resolved = (await db.execute(select(func.count(SupportCase.id)).where(
        SupportCase.tenant_id == tid, SupportCase.created_at >= since,
        SupportCase.status == "resolved"))).scalar_one()
    escalated = (await db.execute(select(func.count(SupportCase.id)).where(
        SupportCase.tenant_id == tid, SupportCase.created_at >= since,
        SupportCase.status == "escalated"))).scalar_one()
    pending_appr = (await db.execute(select(func.count(ApprovalRequest.id)).where(
        ApprovalRequest.tenant_id == tid, ApprovalRequest.status == "pending"))).scalar_one()
    sla_breaches = (await db.execute(select(func.count(SupportCase.id)).where(
        SupportCase.tenant_id == tid,
        SupportCase.status.in_(["open", "investigating", "awaiting_approval"]),
        SupportCase.sla_due_at < now))).scalar_one()
    cost = (await db.execute(select(func.coalesce(func.sum(AgentTrace.cost_usd_micro), 0))
                             .where(AgentTrace.tenant_id == tid))).scalar_one()
    # human hours saved heuristic: resolved-by-AI cases * 15 min avg manual time
    hours_saved = round(resolved * 0.25, 1)
    return {
        "window_days": 30,
        "total_cases": total,
        "resolved_cases": resolved,
        "escalated_cases": escalated,
        "autonomous_resolution_rate": round(resolved / total, 4) if total else None,
        "pending_approvals": pending_appr,
        "sla_breaches": sla_breaches,
        "estimated_cost_savings_usd": round(resolved * 3.10 * 0.7, 2),  # 70% of loaded cost per auto-resolved case
        "human_hours_saved": hours_saved,
        "ai_cost_usd": round(cost / 1_000_000, 4),
        "provider": "mock (deterministic demo mode)",
    }


@app.get("/api/analytics/business-impact")
async def business_impact(user=Depends(get_current_user)):
    from resolveops.analytics.roi import roi_summary

    return await roi_summary(user.tenant_id)


@app.get("/api/admin/tenants")
async def tenants(user=Depends(require_admin), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(Tenant))).scalars().all()
    return {"tenants": [
        {"id": t.id, "name": t.name, "slug": t.slug, "config": t.config}
        for t in rows]}


@app.get("/api/evaluations/latest")
async def evaluations_latest(user=Depends(require_agent)):
    """Latest evaluation run summary (runs are offline via the runner; the
    API reads the stored report)."""
    import json as _json
    from resolveops.config import REPO_ROOT

    report_path = REPO_ROOT / "evaluations" / "reports" / "latest.json"
    if not report_path.exists():
        return {"run_id": None}
    return _json.loads(report_path.read_text(encoding="utf-8"))


@app.get("/health")
async def health():
    return {"status": "ok", "time": utcnow().isoformat()}
