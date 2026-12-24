# Architecture — ResolveOps AI

## High-level system

```mermaid
flowchart LR
    subgraph client["Browser"]
        UI["Console SPA<br/>(8 pages, live APIs)"]
    end
    subgraph backend["FastAPI"]
        AUTH["JWT AuthN / RBAC"]
        API["REST API"]
        ORCH["Orchestrator<br/>(state machine)"]
    end
    subgraph agents["Agent layer"]
        GW["Model Gateway<br/>mock | openai | anthropic"]
        RAG["Hybrid RAG<br/>BM25 + vectors + RRF"]
        COMP["Compliance Gate<br/>(deterministic)"]
    end
    subgraph mcp["MCP servers (SDK 2.4.1)"]
        M1["orders"]
        M2["payments"]
        M3["knowledge"]
        M4["support"]
        M5["analytics"]
    end
    subgraph data["Persistence"]
        DB[("SQLite / Postgres<br/>+ vector chunks")]
        AUD[("Audit log")]
        TRC[("Agent traces")]
    end
    subgraph human["Human-in-the-loop"]
        APR["Approval Center"]
    end

    UI --> AUTH --> API
    API --> ORCH
    ORCH --> GW
    ORCH --> RAG
    ORCH -->|tool calls + ctx| mcp
    ORCH --> COMP
    COMP -->|sensitive| APR
    APR -->|bound token| M2
    mcp --> DB
    ORCH --> TRC
    API --> DB
    ORCH --> AUD
```

## Agent execution lifecycle

```mermaid
flowchart TD
    START([Case created]) --> IN[Input guardrail<br/>injection + PII scan]
    IN -->|blocked| BLOCKED([Status: blocked<br/>security event logged])
    IN -->|clean| CLS[classify: intent + complexity]
    CLS --> RET[hybrid retrieval<br/>+ indirect-injection scan]
    RET --> PLAN[plan: tool trajectory]
    PLAN --> INV[investigate: MCP tool calls<br/>tenant-scoped, capped, budgeted]
    INV --> RES[resolve: LLM proposes]
    RES --> GATE{Compliance gate<br/>deterministic}
    GATE -->|refused| ESC[escalated / refused<br/>with policy reason]
    GATE -->|allowed, low risk| DONE([resolved])
    GATE -->|allowed, sensitive| APR[Create ApprovalRequest]
    APR --> RESPOND[respond: grounded generation<br/>output guardrails]
    RESPOND --> PERSIST([awaiting_approval<br/>supervisor decides])
```

## MCP communication

```mermaid
sequenceDiagram
    participant O as Orchestrator
    participant C as PlatformMCPClient
    participant S as MCP server (orders)
    participant DB as Database

    O->>C: call("orders", "get_order_details", ctx, args)
    C->>S: call_tool (in-memory / streamable-HTTP)
    S->>S: authorize_tool(risk, role ceiling, tenant)
    S->>S: rate limit (per-tenant bucket) + circuit breaker
    S->>DB: SQL (WHERE tenant_id = ctx.tenant_id)
    S->>S: _assert_tenant_isolation(result)
    S-->>C: JSON result (or ToolError denial, reason safe)
    S->>DB: audit + trace rows
    C-->>O: structured payload (MCPToolDenied on denial)
```

## RAG pipeline

```mermaid
flowchart LR
    subgraph ingestion["Ingestion (offline)"]
        P["parse<br/>md/html/csv/json/pdf"] --> C["structure-aware<br/>chunking"]
        C --> E["embed<br/>(hashing / OpenAI)"]
        E --> D[("chunks + checksums<br/>dedup on re-ingest")]
    end
    subgraph query["Query (online)"]
        Q[query] --> K["BM25<br/>keyword"]
        Q --> V["cosine<br/>vector"]
        K --> R["RRF fusion"]
        V --> R
        R --> RR["lexical rerank"]
        RR --> F["role + version filters"]
        F --> H["hits + citations<br/>(superseded flagged)"]
    end
    D --> query
```

## Human approval workflow

```mermaid
sequenceDiagram
    participant OR as Orchestrator
    participant G as Compliance gate
    participant A as Approval service
    participant SUP as Supervisor (UI)
    participant M as MCP payments server

    OR->>G: propose refund (order, amount, evidence)
    G->>G: eligibility? max-refundable? auto-approve limit?
    G->>A: requires approval -> create ApprovalRequest(pending)
    SUP->>A: approve (decision bound to approval_id)
    A->>A: mint HMAC token: (id, tenant, tool, params, exp)
    SUP->>A: execute
    A->>M: invoke(tool, ctx+token)
    M->>M: verify token vs EXACT params (drift fails)
    M->>M: idempotency check (replay blocked)
    M->>M: write simulated refund txn + audit
    M-->>A: success -> status=executed, case=resolved
```

## Security & trust boundaries

```mermaid
flowchart TD
    subgraph untrusted["Untrusted"]
        U1[User input]
        U2[Retrieved documents]
        U3[Tool responses]
        U4[LLM output]
    end
    subgraph deterministic["Deterministic enforcement (no LLM)"]
        D1[Input guardrails]
        D2[Indirect-injection scan]
        D3[Server-side tool authz]
        D4[Compliance gate]
        D5[Output guardrails]
        D6[Approval tokens]
    end
    subgraph trusted["Trusted core"]
        T1[(Tenant-scoped DB)]
        T2[(Audit log)]
    end
    U1 --> D1 --> T1
    U2 --> D2
    U3 --> D3 --> T1
    U4 --> D5
    D4 --> D6 --> T1
```

## CI/CD pipeline

```mermaid
flowchart LR
    GH[git push] --> L[ruff lint]
    GH --> T[pytest matrix<br/>py3.12 + py3.14]
    GH --> E[eval suite<br/>quality gates]
    T --> J{all green?}
    E --> J
    J -->|no| F[fail PR]
    J -->|yes| D[build image<br/>ECR scan-on-push]
    D --> STG[deploy staging<br/>ECS circuit breaker]
    STG --> ROLLOUT[canary / shadow<br/>documented strategy]
```

## Data flow (case lifecycle)

```mermaid
flowchart LR
    C[Customer message] --> CS[(support_cases)]
    CS --> O[Orchestrator run]
    O --> T[(agent_traces<br/>every step)]
    O --> A[(audit_logs<br/>security events)]
    O --> M[(MCP tool results)]
    M --> O
    O --> R[(case resolution<br/>response + citations)]
    O --> P[(approval_requests)]
    P --> X[(refund transactions<br/>simulated + idempotent)]
```

## Key decisions (ADRs)

- [ADR-001](../adr/ADR-001-runtime-pivot-native-windows.md): native-Windows dev runtime; Docker/Terraform shipped as artifacts.
- [ADR-002](../adr/ADR-002-llm-gateway-mock-default.md): deterministic mock provider default; real adapters isolated.
- [ADR-003](../adr/ADR-003-frontend-served-by-fastapi.md): build-free SPA served by FastAPI (npm blocked by proxy).
- ADR-004: MCP SDK 2.4.1 (current major) — verified 2.x API (MCPServer, snake_case, in-memory transport) before writing any server code; each client session runs in its own asyncio task for anyio cancel-scope affinity.
- ADR-005: deterministic compliance gate between LLM proposals and executions — the structural guarantee behind "zero unauthorized financial actions".

## Evaluation architecture

- **Datasets** (`resolveops/evaluations/datasets/`): 101 versioned cases with expected outcomes, tool trajectories, policy expectations, risk categories.
- **Evaluators** (`.../evaluators/`): deterministic rule judges per criterion; LLM-judge stub gated behind provider availability + documented calibration requirement.
- **Runner**: seeds fixtures, executes cases through the *real* orchestrator (no mocks of the pipeline under test), aggregates metrics, applies gates, writes timestamped reports + `latest.json`.
- **Quality gates**: enforced in CI; security gate is zero-tolerance.
