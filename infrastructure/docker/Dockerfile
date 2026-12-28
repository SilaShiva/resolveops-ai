# ResolveOps AI — multi-stage build
# Tested runtime on the dev machine is native Windows (no Docker there);
# this compose stack is the reference deployment path.

FROM python:3.12-slim AS backend-builder
WORKDIR /build
COPY pyproject.toml ./
RUN pip install --no-cache-dir --prefix=/install \
    fastapi "uvicorn[standard]" pydantic pydantic-settings \
    "sqlalchemy[asyncio]" asyncpg alembic httpx "python-jose[cryptography]" \
    "passlib[bcrypt]" python-multipart "mcp>=2.0" numpy faker greenlet

FROM python:3.12-slim AS runtime
WORKDIR /app
ENV PYTHONUNBUFFERED=1

# non-root user
RUN useradd --create-home --shell /bin/bash resolveops

COPY --from=backend-builder /install /usr/local
COPY resolveops/ ./resolveops/
COPY scripts/ ./scripts/
# policy seed files live in resolveops/rag + generator; no separate data/policies dir

USER resolveops

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"

CMD ["uvicorn", "resolveops.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
