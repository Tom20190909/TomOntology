# Project Memory

## Mission

This project builds an ontology-based enterprise operating semantics platform. The current runnable scaffold is `ontology-platform/`; the architecture and implementation specs live one directory above it.

## Non-Negotiable Invariants

- ObjectSet first: the public read interface is composable, permission-aware, lazily evaluated ObjectSet. Do not expose raw graph query languages as the main API.
- All writes are Edits: every mutation must go through Action -> Function -> Edits -> Apply. Do not write production paths that directly update the database.
- Security is intrinsic: policy decisions are part of ObjectSet evaluation and Action execution, not application-layer patches.
- Permissions are mandatory markings intersected with discretionary grants. Markings can only narrow access.
- Derived and aggregated classifications use HIGH_WATER_MARK and cannot be manually lowered.
- No fetch-then-filter for authorization. Push predicates into the query or index path, including PostgreSQL RLS and OpenSearch token filters.
- `write_mode` is a hard constraint: a property cannot be both pipeline-backed and action-backed, and derived properties cannot be written directly by Actions.
- Every Edit, Action, and derived conclusion must be explainable and auditable with source, rule version, time, and decision trace. Audit is immutable.
- Keep the domain narrow until the MVP is productionized: enterprise access-risk governance with Person, Asset, RiskFinding, and the three current Actions.

## Locked Technology Stack

- Python 3.12, FastAPI, SQLAlchemy 2.0, Alembic, PostgreSQL 16.
- Cedar or OPA/Rego for policy.
- OpenSearch 2.17, Redis 7, pgvector, OpenTelemetry.
- Later frontend: React, TypeScript, Cytoscape.
- Database changes must be Alembic migrations with upgrade and downgrade paths. Do not rely on `create_all` in production paths.
- Do not hard-code secrets.

## Validation

The only green/red exit signal is:

```bash
cd ontology-platform
make check
```

`make check` runs, in order:

```bash
ruff check .
ruff format --check .
mypy app
pytest -q
```

Every inner-loop increment must start from a test expectation, fail red for the new behavior, pass green with the smallest implementation, run `make check`, then commit one Conventional Commit.

## Directory Conventions

- `ontology-platform/app/` is the backend service.
- `ontology-platform/tests/` contains the current e2e safety net.
- Future migrations belong in `ontology-platform/migrations/`.
- Future policy packages belong in `ontology-platform/policy/`.
- Future mapping DSL files belong in `ontology-platform/mapping/`.
- Future CQRS projection workers belong in `ontology-platform/projections/`.
- `PROGRESS.md` is the durable backlog and must be updated after each green increment.

