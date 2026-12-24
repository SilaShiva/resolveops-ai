"""Document ingestion: parsing, structure-aware chunking, embedding, dedup.

Supports markdown (primary), plus text extraction for txt/html/csv/json/pdf
(basic extraction; PDF via pypdf when installed). Chunking splits on markdown
headings then falls back to paragraph windows with overlap. Dedup via content
checksum per tenant — re-ingesting identical content is a no-op.
"""

from __future__ import annotations

import hashlib
import html as html_mod
import json
import re
import uuid
from dataclasses import dataclass

from sqlalchemy import select

from resolveops.db.base import IngestionJob, PolicyDocument, RetrievedChunk, new_id, utcnow
from resolveops.db.engine import get_sessionmaker
from resolveops.rag.embeddings import HashingVectorizer


@dataclass
class ParsedDoc:
    title: str
    body_markdown: str
    source_type: str


def parse_document(filename: str, raw: bytes) -> ParsedDoc:
    """Extract markdown-ish text from common formats."""
    suffix = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if suffix in ("md", "markdown", "txt"):
        body = raw.decode("utf-8", errors="replace")
    elif suffix == "html" or suffix == "htm":
        text = raw.decode("utf-8", errors="replace")
        text = re.sub(r"<script.*?</script>", " ", text, flags=re.S | re.I)
        text = re.sub(r"<style.*?</style>", " ", text, flags=re.S | re.I)
        text = re.sub(r"<h([1-6])[^>]*>(.*?)</h\1>",
                      lambda m: "\n" + "#" * int(m.group(1)) + " " + m.group(2).strip() + "\n",
                      text, flags=re.S | re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        body = html_mod.unescape(re.sub(r"\n{3,}", "\n\n", text))
    elif suffix == "json":
        data = json.loads(raw.decode("utf-8", errors="replace"))
        body = json.dumps(data, indent=2)[:100_000]
    elif suffix == "csv":
        text = raw.decode("utf-8", errors="replace")
        body = "\n".join(" | ".join(line.split(",")) for line in text.splitlines()[:500])
    elif suffix == "pdf":
        try:
            from io import BytesIO

            from pypdf import PdfReader

            reader = PdfReader(BytesIO(raw))
            body = "\n\n".join(page.extract_text() or "" for page in reader.pages)
        except ImportError:
            raise ValueError("PDF ingestion requires pypdf (pip install pypdf)") from None
    else:
        body = raw.decode("utf-8", errors="replace")
    title = filename.rsplit(".", 1)[0]
    m = re.search(r"^#\s+(.+)$", body, re.M)
    if m:
        title = m.group(1).strip()
    return ParsedDoc(title=title, body_markdown=body.strip(), source_type=suffix or "txt")


def chunk_markdown(body: str, max_chars: int = 900, overlap: int = 120) -> list[dict]:
    """Split on markdown headings; long sections become paragraph windows."""
    sections: list[tuple[str, str]] = []
    heading = ""
    buf: list[str] = []
    for line in body.splitlines():
        if line.startswith("#"):
            if buf:
                sections.append((heading, "\n".join(buf).strip()))
                buf = []
            heading = line.lstrip("#").strip()
            buf = [line]
        else:
            buf.append(line)
    if buf:
        sections.append((heading, "\n".join(buf).strip()))

    chunks: list[dict] = []
    for heading, text in sections:
        if len(text) <= max_chars:
            if text.strip():
                chunks.append({"heading": heading, "content": text})
            continue
        # sliding window over paragraphs
        paras = text.split("\n\n")
        window: list[str] = []
        size = 0
        for p in paras:
            if size + len(p) > max_chars and window:
                chunks.append({"heading": heading, "content": "\n\n".join(window)})
                window = [window[-1][-overlap:]] if overlap else []  # carry overlap
                size = sum(len(w) for w in window)
            window.append(p)
            size += len(p)
        if window:
            chunks.append({"heading": heading, "content": "\n\n".join(window)})
    return [c for c in chunks if c["content"].strip()]


def content_checksum(text: str) -> str:
    normalized = " ".join(text.lower().split())
    return hashlib.sha256(normalized.encode()).hexdigest()


async def ingest_markdown(
    tenant_id: str,
    filename: str,
    raw: bytes,
    policy_key: str | None = None,
    effective_from=None,
    version: int = 1,
    restricted_roles: list[str] | None = None,
    backend=None,
) -> dict:
    """Parse -> chunk -> embed -> dedup -> persist (document + chunks + job)."""
    parsed = parse_document(filename, raw)
    backend = backend or HashingVectorizer()
    checksum = content_checksum(parsed.body_markdown)
    job_id = new_id("ing")

    async with get_sessionmaker()() as session:
        # dedup: identical body already present for tenant?
        dup = (await session.execute(
            select(PolicyDocument).where(
                PolicyDocument.tenant_id == tenant_id,
                PolicyDocument.checksum == checksum)
        )).scalar_one_or_none()
        if dup is not None:
            session.add(IngestionJob(
                id=job_id, tenant_id=tenant_id, filename=filename,
                source_type=parsed.source_type, status="parsed",
                chunks_created=0, duplicates_skipped=1,
            ))
            await session.commit()
            return {"job_id": job_id, "document_id": dup.id, "duplicates_skipped": 1, "chunks": 0}

        doc = PolicyDocument(
            id=new_id("pol"), tenant_id=tenant_id,
            policy_key=policy_key or re.sub(r"[^a-z0-9_]+", "_", parsed.title.lower())[:60],
            version=version, title=parsed.title, body_markdown=parsed.body_markdown,
            effective_from=effective_from or utcnow(),
            restricted_roles=restricted_roles or [],
            source_type=parsed.source_type, checksum=checksum,
        )
        session.add(doc)

        n_chunks = 0
        for i, chunk in enumerate(chunk_markdown(parsed.body_markdown)):
            emb = await backend.embed(chunk["content"])
            session.add(RetrievedChunk(
                id=new_id("chk"), tenant_id=tenant_id, document_id=doc.id,
                policy_key=doc.policy_key, version=doc.version, chunk_index=i,
                heading=chunk["heading"], content=chunk["content"],
                embedding=emb, restricted_roles=doc.restricted_roles,
                checksum=checksum,
            ))
            n_chunks += 1

        session.add(IngestionJob(
            id=job_id, tenant_id=tenant_id, filename=filename,
            source_type=parsed.source_type, status="indexed",
            chunks_created=n_chunks, duplicates_skipped=0,
        ))
        await session.commit()
        return {"job_id": job_id, "document_id": doc.id, "chunks": n_chunks,
                "duplicates_skipped": 0}
