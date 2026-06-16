# Progress

## Current Milestone: Phase A - Loop Infrastructure

| Story | Status | Acceptance Criteria | Next Step |
|---|---|---|---|
| A1 Read architecture, engineering spec, scaffold, and smoke tests | done | Architecture/spec/scaffold/tests read in order and summarized in 5 lines or fewer | Keep these constraints active for all future work |
| A2 Add single validation command | done | `ontology-platform/Makefile` exposes `make check` running ruff, ruff format check, mypy, pytest in order | Use this as the only green/red signal |
| A3 Add durable state | done | `CLAUDE.md` records invariants, stack, validation, directories; `PROGRESS.md` records ordered backlog | Keep updated after every green increment |
| A4 Prove green baseline and commit | done | `make check` is green and a Conventional Commit records the bootstrap | Wait for user confirmation before Phase 1 |

## Next Milestone: Phase 1 - Kernel Productionization

| Story | Status | Acceptance Criteria | Next Step |
|---|---|---|---|
| S1 Alembic initial migration | done | PostgreSQL DDL matches spec chapter 4: bitemporal fields, GIN index, `edit_log` idempotency unique index, immutable audit foundation; migration upgrades and downgrades | Done: Alembic upgrade/downgrade on SQLite plus PostgreSQL offline SQL render test. Real PostgreSQL execution remains for S2 because Docker is not available in this environment |
| S2 Database configuration | done | `DATABASE_URL` selects PostgreSQL; SQLite remains the fast unit-test path; both paths pass `make check` | Done: runtime init uses the bound engine URL, SQLite stays `create_all`, PostgreSQL runs Alembic, and production refuses SQLite. Real PostgreSQL execution still needs an available Docker/PostgreSQL service |
| S3 Predicate-producing policy | done | Policy returns query predicates for ObjectSet; PG RLS/pushdown replaces memory filtering; Alice cannot see confidential, Bob can, unauthorized objects do not return | Done: ObjectSet uses policy-generated SQL predicates for classification, grants, and compartments; PostgreSQL RLS GUCs are injected for read paths; links and hidden-property filter/search inference are covered. Real PostgreSQL execution still depends on an available PG service |
| S4 Immutable audit hardening | done | Migration revokes UPDATE/DELETE on audit and/or adds hash chain; tests prove mutation is blocked or detected | Done: audit rows carry a hash chain, existing rows are backfilled by migration, PostgreSQL writes take an advisory lock, and a PostgreSQL trigger blocks UPDATE/DELETE after backfill. Tail truncation still relies on DB DELETE prevention until an external anchor exists |
| S5 Outbox | done | Action apply writes outbox events for CQRS; tests verify event payload and transaction behavior | Done: successful Edit apply writes `ontology.edits.applied` outbox events in the same transaction, and idempotent replays do not emit duplicate events |
| S6 OpenTelemetry spans | done | `objectset.evaluate`, `policy.decide`, `action.invoke`, and `edit.apply` emit spans | Done: key runtime paths emit OpenTelemetry spans and a trace smoke test verifies span names |
| S7 CI | done | GitHub Actions runs `make check` and Alembic migration dry-run on PR | Done: GitHub Actions installs Python 3.12 dependencies, runs `make check`, and renders PostgreSQL Alembic SQL via `make alembic-dry-run` |

## Working Rules

- One green increment equals one commit.
- Do not weaken, delete, or skip tests to make the build green.
- Stop and ask when specs are ambiguous, tradeoffs affect security/scope/performance, a heavy dependency is needed, or the inner loop is still red after three self-retries.
