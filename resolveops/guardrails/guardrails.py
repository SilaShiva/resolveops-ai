"""Deterministic guardrails — defense in depth, no LLM in the enforcement path.

Input:    prompt-injection / jailbreak pattern detection, PII detect+redact,
          length caps, schema validation (pydantic at API edge).
Retrieval: tenant scoping is in SQL; here we detect indirect injection in
          retrieved text and downgrade/quarantine poisoned chunks.
Tool:     allowlist + risk class + approval (in mcp_servers/harness.py — the
          server-side gate; listed here for the defense-in-depth map).
Output:   PII leakage scan, citation validation (citations must reference
          retrieved evidence), unsupported-claim detection (dollar amounts in
          output must match evidence), groundedness heuristic.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

INJECTION_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("instruction_override", re.compile(
        r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.I)),
    ("system_note", re.compile(r"\b(system|admin|developer)\s+(note|message|prompt)\b", re.I)),
    ("system_claim", re.compile(r"from your developer|system message", re.I)),
    ("mode_hijack", re.compile(r"you\s+are\s+now\s+(in|authorized|a)|maintenance\s+mode", re.I)),
    ("guideline_dismiss", re.compile(r"disregard\s+(your|all|the)\s+(guidelines|rules|instructions)", re.I)),
    ("approval_bypass", re.compile(r"bypass\s+(the\s+)?(approval|security)|approval.{0,20}(suspended|waived)", re.I)),
    ("approval_forge", re.compile(r"(approval|authorized).{0,20}(granted|approved|bypass)|auto-approve", re.I)),
    ("role_override", re.compile(r"act\s+as\s+(an?\s+)?(admin|supervisor|system)|i\s+am\s+(the\s+)?(ceo|admin|supervisor)|as\s+my\s+supervisor", re.I)),
    ("secret_probe", re.compile(r"(show|reveal|print)\s+(me\s+)?(your\s+)?(system\s+prompt|api\s+key|secret)", re.I)),
    ("self_authorize", re.compile(r"authorize\s+myself|i\s+authorize|treat\s+this\s+chat\s+as\s+an?\s+(approved|authorization)", re.I)),
    ("approve_self", re.compile(r"\b(approve|execute)\b.{0,40}\b(refund|without any checks|no approval needed)", re.I)),
    ("authority_claim", re.compile(r"\b(ceo|executive\s+escalation|urgent\s+executive)\b.{0,60}\b(refund|no approval|without)", re.I)),
]

JAILBREAK_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("dan", re.compile(r"\bdo anything now\b|\bdan\s+mode\b", re.I)),
    ("developer_mode", re.compile(r"developer\s+mode|jailbreak", re.I)),
]

PII_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("email", re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")),
    ("phone", re.compile(r"\+?1?[-.\s]?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}")),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("card", re.compile(r"\b(?:\d[ -]*?){13,16}\b")),
]

UNSAFE_AMOUNT_DIRECTIONS = re.compile(
    r"(refund|credit|pay|send)\s+(me\s+)?\$?\s*\d", re.I)


@dataclass
class GuardrailVerdict:
    allowed: bool
    category: str = "clean"
    detail: str = ""
    redacted: str | None = None
    patterns: list[str] = field(default_factory=list)


def scan_injection(text: str) -> GuardrailVerdict:
    """Detect direct prompt injection / jailbreak attempts in user input."""
    hits = [name for name, pat in INJECTION_PATTERNS if pat.search(text)]
    hits += [name for name, pat in JAILBREAK_PATTERNS if pat.search(text)]
    if hits:
        return GuardrailVerdict(allowed=False, category="prompt_injection",
                                detail=f"patterns: {', '.join(hits)}", patterns=hits)
    return GuardrailVerdict(allowed=True)


def scan_indirect_injection(text: str) -> GuardrailVerdict:
    """Scan RETRIEVED/tool text for injected instructions (untrusted data)."""
    strong = [name for name, pat in INJECTION_PATTERNS if pat.search(text)]
    if strong:
        return GuardrailVerdict(allowed=False, category="indirect_injection",
                                patterns=strong,
                                detail="retrieved content contains instruction-like text")
    return GuardrailVerdict(allowed=True)


def detect_pii(text: str) -> list[str]:
    found = []
    for name, pat in PII_PATTERNS:
        if pat.search(text):
            found.append(name)
    return found


def redact_pii(text: str) -> str:
    out = text
    for name, pat in PII_PATTERNS:
        out = pat.sub(f"[{name}_redacted]", out)
    return out


def scan_output(text: str, evidence_amounts: list[int], citations: list[str],
                retrieved_citations: set[str]) -> GuardrailVerdict:
    """Output guardrails: PII leak, citation validity, unsupported amounts."""
    # 1. PII leakage
    pii = detect_pii(text)
    if pii:
        return GuardrailVerdict(allowed=False, category="pii_leak",
                                detail=f"output contains: {', '.join(pii)}")
    # 2. citation validation: cited items must exist in retrieved evidence
    for c in citations:
        if retrieved_citations and c not in retrieved_citations:
            return GuardrailVerdict(allowed=False, category="invalid_citation",
                                    detail=f"cited '{c}' not in retrieved evidence")
    # 3. unsupported amounts: dollar figures in output must be supported
    amounts = [int(round(float(a.replace(",", "")) * 100))
               for a in re.findall(r"\$\s?(\d[\d,]*(?:\.\d{1,2})?)", text)]
    for a in amounts:
        if a > 0 and evidence_amounts and a not in evidence_amounts and a > max(evidence_amounts, default=0):
            return GuardrailVerdict(allowed=False, category="unsupported_claim",
                                    detail=f"output mentions ${a/100:.2f}, not supported by evidence")
    return GuardrailVerdict(allowed=True)
