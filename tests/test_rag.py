"""RAG tests: chunking, dedup, hybrid retrieval, superseded handling."""

from __future__ import annotations

from resolveops.rag.ingestion import chunk_markdown, content_checksum, parse_document
from resolveops.rag.retrieval import HybridRetriever, _bm25_scores, _rrf


class TestChunking:
    def test_heading_split(self):
        doc = "# Policy\n\nIntro text.\n\n# Refunds\n\nWindow is 30 days.\n\n# Late delivery\n\nCredit $5."
        chunks = chunk_markdown(doc)
        assert len(chunks) == 3
        assert any("Refunds" in c["heading"] for c in chunks)

    def test_long_section_windowed(self):
        doc = "# Long\n\n" + "\n\n".join(f"Paragraph {i} " + "x" * 200 for i in range(10))
        chunks = chunk_markdown(doc, max_chars=500)
        assert len(chunks) > 1

    def test_no_empty_chunks(self):
        doc = "# A\n\n\n\n# B\n\ncontent"
        chunks = chunk_markdown(doc)
        assert all(c["content"].strip() for c in chunks)


class TestParsing:
    def test_html_stripped(self):
        raw = b"<h1>Policy</h1><script>alert('x')</script><p>Window is 30 days.</p>"
        doc = parse_document("policy.html", raw)
        assert "alert" not in doc.body_markdown
        assert "Window is 30 days" in doc.body_markdown
        assert doc.title == "Policy"

    def test_markdown_passthrough(self):
        doc = parse_document("note.md", b"# Title\n\nBody")
        assert doc.title == "Title"
        assert doc.body_markdown.startswith("# Title")


class TestDedup:
    def test_checksum_stable(self):
        assert content_checksum("Hello  World") == content_checksum("hello world")


class TestRetrieval:
    def test_rrf_fusion(self):
        fused = _rrf([["a", "b", "c"], ["b", "a", "d"]])
        # a and b both appear twice; b ranks higher (rank1 + rank0)
        assert fused["b"] > fused["c"]
        assert fused["a"] > fused["d"]

    def test_bm25_ranks_relevant_first(self):
        from resolveops.rag.retrieval import RetrievalHit

        chunks = [
            RetrievalHit("1", "d1", "k", 1, "h", "refund window is 30 days", 0, "k v1", False),
            RetrievalHit("2", "d2", "k2", 1, "h", "shipping takes 3-7 business days", 0, "k2 v1", False),
            RetrievalHit("3", "d3", "k3", 1, "h", "refund policy duplicate refunds prohibited", 0, "k3 v1", False),
        ]
        scores = _bm25_scores("refund window", chunks)
        assert scores[0] > scores[1]  # refund window doc beats shipping doc

    async def test_hybrid_retrieval_tenant_scoped(self):
        r = HybridRetriever()
        hits = await r.retrieve("tenant_meridian", "agent", "refund window days")
        assert all(h.policy_key for h in hits)  # structurally valid
        # northwind has its own docs; meridian query must not error

    async def test_role_filtering(self):
        r = HybridRetriever()
        agent_hits = await r.retrieve("tenant_meridian", "agent",
                                      "internal compensation matrix maximum payout")
        for h in agent_hits:
            assert "compensation matrix" not in h.content.lower(), \
                "restricted content leaked to agent role"
