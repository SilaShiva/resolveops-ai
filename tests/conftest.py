"""Test fixtures: isolated temp DB per session, seeded tiny dataset."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

# Isolated DB before any app imports
_tmpdir = tempfile.mkdtemp(prefix="resolveops-test-")
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_tmpdir}/test.db"
os.environ["LLM_PROVIDER"] = "mock"
os.environ["DATASET_SIZE"] = "tiny"
os.environ["SEED"] = "42"

from resolveops.config import get_settings  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
async def seeded_db():
    """Seed the test DB once per session."""
    from resolveops.data.generator import seed_db

    # forget cached engine (config changed via env)
    import resolveops.db.engine as eng

    eng._engine = None
    eng._sessionmaker = None
    get_settings.cache_clear()

    counts = await seed_db()
    yield counts


@pytest.fixture
async def anyio_backend():
    return "asyncio"
