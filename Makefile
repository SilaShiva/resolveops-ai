.PHONY: seed run tests evals smoke lint clean

# Windows-native dev path (no Docker on this machine; see ADR-001)

seed:
	python -m resolveops.data.generator

run:
	python -m uvicorn resolveops.api.app:app --reload --port 8400
	@echo Console: http://127.0.0.1:8400/app  (demo creds seeded)

tests:
	python -m pytest tests/ -q

evals:
	python scripts/run_evals.py

smoke:
	python scripts/smoke_mcp_all.py
	python scripts/smoke_api.py
	python scripts/smoke_pipeline.py

lint:
	ruff check resolveops/ tests/ || true
