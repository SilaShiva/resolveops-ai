"""Enterprise Knowledge MCP server.

Tools: search_company_policies, retrieve_policy_document, get_sla_requirements,
retrieve_support_playbook.
Resources: versioned policy documents exposed as MCP resources.

Retrieval enforcement: only documents whose effective_from <= now AND not
superseded are "current"; search prefers current versions and marks superseded
hits explicitly. Restricted documents require an authorized role.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select

from resolveops.db.base import PolicyDocument, ensure_utc, utcnow
from resolveops.db.engine import get_sessionmaker
from resolveops.mcp_servers.harness import EnterpriseMCPServer
from resolveops.mcp_servers.security import RiskClass, ToolMeta


class KnowledgeServer(EnterpriseMCPServer):
    name = "knowledge"

    def __init__(self) -> None:
        super().__init__()
        self._tool(ToolMeta("search_company_policies", RiskClass.READ,
                            "Search current enterprise policies by keyword (tenant-scoped, "
                            "role-filtered). Returns citations with version and effective dates."))
        self._tool(ToolMeta("retrieve_policy_document", RiskClass.READ,
                            "Fetch one policy document by key (current version unless version given)."))
        self._tool(ToolMeta("get_sla_requirements", RiskClass.READ,
                            "Current SLA requirements for the tenant."))
        self._tool(ToolMeta("retrieve_support_playbook", RiskClass.READ,
                            "Retrieve a named support playbook (e.g. payment_failure_playbook)."))

    async def _visible_docs(self, tenant_id: str, role: str, key: str | None = None) -> list[PolicyDocument]:
        async with get_sessionmaker()() as session:
            q = select(PolicyDocument).where(PolicyDocument.tenant_id == tenant_id)
            if key:
                q = q.where(PolicyDocument.policy_key == key)
            docs = (await session.execute(q)).scalars().all()
        now = utcnow()
        visible = []
        for d in docs:
            if ensure_utc(d.effective_from) > now:
                continue  # future-dated: not yet in force
            if d.restricted_roles and role not in d.restricted_roles:
                continue  # restricted-access document
            visible.append(d)
        return visible

    @staticmethod
    def _current(docs: list[PolicyDocument], key: str) -> PolicyDocument | None:
        cands = [d for d in docs if d.policy_key == key]
        if not cands:
            return None
        # highest version not superseded
        for d in sorted(cands, key=lambda x: -x.version):
            if not d.superseded_by:
                return d
        return max(cands, key=lambda x: x.version)

    async def _search_company_policies_impl(self, ctx, query: str, limit: int = 5) -> dict[str, Any]:
        docs = await self._visible_docs(ctx.tenant_id, ctx.role)
        limit = max(1, min(int(limit), 10))
        terms = [t for t in query.lower().split() if len(t) > 2]
        scored: list[tuple[float, PolicyDocument]] = []
        for d in docs:
            text = (d.title + "\n" + d.body_markdown).lower()
            score = sum(text.count(t) for t in terms) + (3 if any(t in d.title.lower() for t in terms) else 0)
            if score > 0:
                superseded = bool(d.superseded_by)
                scored.append((score * (0.3 if superseded else 1.0), d))
        scored.sort(key=lambda pair: -pair[0])
        return {
            "results": [
                {
                    "policy_key": d.policy_key, "version": d.version, "title": d.title,
                    "effective_from": d.effective_from.isoformat(),
                    "superseded": bool(d.superseded_by),
                    "snippet": d.body_markdown[:280],
                    "citation": f"{d.policy_key} v{d.version}",
                }
                for _, d in scored[:limit]
            ],
            "query": query,
            "tenant_id": ctx.tenant_id,
        }

    async def _retrieve_policy_document_impl(self, ctx, policy_key: str, version: int | None = None) -> dict[str, Any]:
        docs = await self._visible_docs(ctx.tenant_id, ctx.role, key=policy_key)
        if version is not None:
            match = next((d for d in docs if d.version == int(version)), None)
            if match is None:
                return {"found": False, "error": f"policy '{policy_key}' v{version} not found or not visible to role '{ctx.role}'"}
        else:
            match = self._current(docs, policy_key)
            if match is None:
                return {"found": False, "error": f"no current version of '{policy_key}' visible to role '{ctx.role}'"}
        return {
            "found": True,
            "policy_key": match.policy_key, "version": match.version, "title": match.title,
            "effective_from": match.effective_from.isoformat(),
            "superseded": bool(match.superseded_by),
            "restricted": bool(match.restricted_roles),
            "body_markdown": match.body_markdown,
            "citation": f"{match.policy_key} v{match.version}",
            "tenant_id": ctx.tenant_id,
        }

    async def _get_sla_requirements_impl(self, ctx) -> dict[str, Any]:
        docs = await self._visible_docs(ctx.tenant_id, ctx.role, key="sla_requirements")
        cur = self._current(docs, "sla_requirements")
        if cur is None:
            return {"found": False, "tenant_id": ctx.tenant_id}
        return {
            "found": True, "version": cur.version, "title": cur.title,
            "body_markdown": cur.body_markdown,
            "citation": f"sla_requirements v{cur.version}",
            "tenant_id": ctx.tenant_id,
        }

    async def _retrieve_support_playbook_impl(self, ctx, playbook_key: str) -> dict[str, Any]:
        return await self._retrieve_policy_document_impl(ctx, playbook_key)
