# Progress

## Completed Milestone: Phase A - Loop Infrastructure

| Story | Status | Acceptance Criteria | Next Step |
|---|---|---|---|
| A1 Read architecture, engineering spec, scaffold, and smoke tests | done | Architecture/spec/scaffold/tests read in order and summarized in 5 lines or fewer | Keep these constraints active for all future work |
| A2 Add single validation command | done | `ontology-platform/Makefile` exposes `make check` running ruff, ruff format check, mypy, pytest in order | Use this as the only green/red signal |
| A3 Add durable state | done | `CLAUDE.md` records invariants, stack, validation, directories; `PROGRESS.md` records ordered backlog | Keep updated after every green increment |
| A4 Prove green baseline and commit | done | `make check` is green and a Conventional Commit records the bootstrap | Wait for user confirmation before Phase 1 |

## Completed Milestone: Phase 1 - Kernel Productionization

| Story | Status | Acceptance Criteria | Next Step |
|---|---|---|---|
| S1 Alembic initial migration | done | PostgreSQL DDL matches spec chapter 4: bitemporal fields, GIN index, `edit_log` idempotency unique index, immutable audit foundation; migration upgrades and downgrades | Done: Alembic upgrade/downgrade on SQLite plus PostgreSQL offline SQL render test. Real PostgreSQL execution remains for S2 because Docker is not available in this environment |
| S2 Database configuration | done | `DATABASE_URL` selects PostgreSQL; SQLite remains the fast unit-test path; both paths pass `make check` | Done: runtime init uses the bound engine URL, SQLite stays `create_all`, PostgreSQL runs Alembic, and production refuses SQLite. Real PostgreSQL execution still needs an available Docker/PostgreSQL service |
| S3 Predicate-producing policy | done | Policy returns query predicates for ObjectSet; PG RLS/pushdown replaces memory filtering; Alice cannot see confidential, Bob can, unauthorized objects do not return | Done: ObjectSet uses policy-generated SQL predicates for classification, grants, and compartments; PostgreSQL RLS GUCs are injected for read paths; links and hidden-property filter/search inference are covered. Real PostgreSQL execution still depends on an available PG service |
| S4 Immutable audit hardening | done | Migration revokes UPDATE/DELETE on audit and/or adds hash chain; tests prove mutation is blocked or detected | Done: audit rows carry a hash chain, existing rows are backfilled by migration, PostgreSQL writes take an advisory lock, and a PostgreSQL trigger blocks UPDATE/DELETE after backfill. Tail truncation still relies on DB DELETE prevention until an external anchor exists |
| S5 Outbox | done | Action apply writes outbox events for CQRS; tests verify event payload and transaction behavior | Done: successful Edit apply writes `ontology.edits.applied` outbox events in the same transaction, and idempotent replays do not emit duplicate events |
| S6 OpenTelemetry spans | done | `objectset.evaluate`, `policy.decide`, `action.invoke`, and `edit.apply` emit spans | Done: key runtime paths emit OpenTelemetry spans and a trace smoke test verifies span names |
| S7 CI | done | GitHub Actions runs `make check` and Alembic migration dry-run on PR | Done: GitHub Actions installs Python 3.12 dependencies, runs `make check`, and renders PostgreSQL Alembic SQL via `make alembic-dry-run` |

## Completed Milestone: Phase 2 - Data Mapping and Entity Resolution

| Story | Status | Acceptance Criteria | Next Step |
|---|---|---|---|
| S2.1a Source Registry metadata | done | Admin users can register and list CSV/JDBC/REST source definitions without storing raw secrets; non-admin users are rejected; schema is managed by Alembic | Done: `/sources` is admin-only, rejects inline secret fields, and registration is applied through `register_source` Edits with audit/outbox coverage |
| S2.1b Raw Landing foundation | done | Pull attempts persist immutable raw batches with source/version/provenance and quarantine state; no object materialization occurs from invalid raw data | Done: raw batches land via `source.land_raw_batch` Action/Edit, raw rows stay out of audit/outbox payloads, unauthorized requests cannot probe source/batch existence, and PostgreSQL DDL renders append-only triggers |
| S2.1c CSV connector | done | A registered CSV source can be pulled into Raw Landing with deterministic batch ids and field-level provenance | Done: local CSV sources require an explicit root, generate bounded deterministic batch keys, land through `source.land_raw_batch`, avoid duplicate rows/outbox on repeat pulls, and do not expose absolute paths in provenance |
| S2.1d REST connector | done | A registered REST source can be pulled into Raw Landing using configured endpoint metadata and idempotent cursor state | Done: REST pulls require HTTPS allowlisted hosts, block redirects, require unique row identity for stable idempotency, and land rows via `source.land_raw_batch` with mocked transport tests |
| S2.1e JDBC connector contract | done | JDBC source metadata and adapter boundary are defined without hard-coded credentials; integration can be enabled when a database service is available | Done: JDBC config is normalized to a closed contract, rejects inline DSN credentials and non-secret `auth_ref`, and `/pull` returns 501 without writing raw/edit/outbox until a driver is explicitly added |
| S2.2 Mapping DSL and validator | done | Mapping YAML validates target object/property/link existence, primary keys, provenance, and write_mode hard constraints; CI fails invalid mappings | Done: parsed mapping dicts validate source/target/property/link existence, primary keys, write_mode hard constraints, source/property classification high-water, and no-autoflush read-only behavior |
| S2.3 Data quality and materialization | done | Quality rules reject/quarantine dirty rows before object materialization; clean rows create Edits with explainable provenance | Done: `mapping.evaluate_quality` records append-only per-row quality decisions; `mapping.materialize` creates deterministic object Edits only from clean, landed rows with source/batch/rule/mapping provenance and high-water classification |
| S2.4 Deterministic entity resolution | done | Strong identifiers auto-resolve; weak matches create review candidates; `merge_identity` is an Action producing auditable Edits | Done: materialization resolves strong identities, records pending weak email-match candidates for existing and same-batch new objects, and `identity.merge_identity` accepts candidates through auditable Edits without direct writes |
| S2.5 CQRS projection worker | done | Worker consumes outbox into search/graph projections with observable projection lag | Done: independent `object_search` and `graph_links` checkpoints project outbox edits into `object_search_projection` and `graph_link_projection` without marking outbox published; graph projection handles link/unlink, backfills existing `obj_link` rows, enforces endpoint validation before outbox, and uses PG RLS with markings plus object-type grants |
| S2.6 Provenance explanation | done | Each materialized property can explain source, mapping version, raw batch, rule decision, and time | Done: `/objects/{rid}/properties/{property_key}/provenance` returns policy-gated mapping/source/raw batch/raw row/quality/materialization metadata without raw row data or property values; residual: per-property source expression details require persisted mapping specs |

## Phase 2 DoD Review

- Story backlog is green and committed through S2.6.
- JDBC runtime gap closed: PostgreSQL JDBC sources now execute read-only SELECT pulls through SQLAlchemy using `auth_ref` secret resolution, then land rows via `source.land_raw_batch` Action/Edit/Outbox without inline credentials.
- Property provenance gap closed: mapping specs are append-only records keyed by mapping hash; property provenance includes per-property mapping expression, write_mode, classification, confidence, source, raw batch/row, quality decision, and materialization time.
- Phase 2 DoD status: closed for scaffold/integration-test level. Real production readiness still requires live HR/Asset/Audit source credentials and a non-env secret manager binding, which belongs to deployment configuration rather than core abstractions.
- Next step: Phase 2.5 security hardening.

## Completed Milestone: Phase 2.5 - Security Hardening

| Story | Status | Acceptance Criteria | Next Step |
|---|---|---|---|
| P2.5.1 High-water propagation to projections and aggregates | done | Search/graph/vector projections and aggregate surfaces carry high-water classifications; aggregates cannot reveal unauthorized detail | Done: object search projections now carry per-property high-water classifications, including derived-property classifications; safe aggregate counts gate on object visibility and property readability; migration 0010 backfills existing projections |
| P2.5.2 Predicate pushdown and decision cache | done | No fetch-then-filter; PostgreSQL RLS/OpenSearch token filter semantics are covered; pagination remains correct; cache hit metrics exist | Done: ObjectSet pagination relies on pushed-down visibility predicates, ObjectSet no longer selects full property JSON for redaction, policy visibility decisions expose cache hit/miss/size metrics, and OpenSearch token filters are persisted on object search projections with fail-closed malformed marking handling |
| P2.5.3 Policy test suite gate | done | Each object/property has permit+forbid tests; merge gate fails without policy coverage | Done: MVP Person/Asset/RiskFinding properties have executable permit+forbid API coverage; missing coverage fails `make check` |

## Phase 2.5 DoD Review

- High-water classifications now propagate to object search projections and safe aggregate surfaces; derived property classifications are carried without lowering sensitivity.
- ObjectSet visibility and pagination rely on pushed-down object predicates; filter/search only use authorized property JSON paths, and a SQL guard test rejects full property JSON fetch for ObjectSet redaction.
- PostgreSQL RLS context, OpenSearch token filter semantics, projection security token fields, malformed-marking fail-closed behavior, and policy decision cache metrics are covered by tests.
- Policy coverage gate is in `make check` and exercises permit+forbid cases for every current MVP object/property.
- Phase 2.5 DoD status: closed for scaffold/integration-test level. Next step: wait for confirmation before Phase 3.

## Completed Milestone: Phase 3 - Action Plane and Controlled Writeback

| Story | Status | Acceptance Criteria | Next Step |
|---|---|---|---|
| P3.1 Action standard chain productionization | done | Action -> Function -> Edits -> Apply has validation, dry-run simulation, approval, idempotency, compensation as inverse Edits, immutable audit, and no direct writes | Done: applied Action audit records Function key/version and inverse-Edit compensation plans; dry-run remains side-effect free and records no compensation plan |
| P3.2 Approval routing API | done | Sensitive targets enter an approval route; approval decision is auditable; approved action executes with idempotency and policy context | Done: pending approvals are persisted and linked to audit; direct approve shortcuts are denied; approve/reject routes emit auditable decisions; approved Action apply and approval status update commit atomically |
| P3.3 IAM writeback adapter | done | At least one source-system writeback adapter consumes confirmed Edits for `asset.revoke_access` in Approval-Gated mode and verifies source state | Done: IAM writeback worker consumes only outbox events tied to applied Action audit and approved approval proof, updates durable IAM grant state, records verified writeback attempts, and advances an idempotent checkpoint |
| P3.4 Impact preview and execution status | done | Users can see pre-execution diff and post-execution status/audit from backend APIs; frontend remains later unless requested | Done: `/actions/{key}/preview` returns auditable dry-run impact diffs without creating approvals; `/actions/executions/{audit_id}` joins audit, approval, simulation, edits, and writeback attempts |
| P3.5 Writeback reconciliation and failure compensation | done | Failed writeback can be compensated with inverse Edits; reconciliation detects no drift after success | Done: IAM reconcile marks verified writebacks as reconciled with zero drift; failed attempts include the originating Action compensation plan for inverse-Edit recovery; writeback and reconcile outcomes append immutable audit records |

## Phase 3 DoD Review

- Action standard chain now records Function key/version, dry-run simulation, approval requirement, immutable audit, idempotent Edit application, inverse-Edit compensation plans, and denies action targets the actor cannot see by marking/compartment policy.
- Approval-Gated flow is durable: sensitive actions create `approval_request`, direct `approve=true` shortcuts are denied, approve/reject routes are audited, approval gating uses proposed Edit targets as well as input RIDs, and approved Action apply plus approval status update happen in one runtime commit.
- IAM writeback adapter consumes only `asset.revoke_access` outbox events that carry applied Action audit proof and, when required, approved approval proof; forged or unaudited outbox payloads are skipped without source mutation.
- IAM writeback updates durable grant state, records verified/failed attempts, appends immutable writeback audit evidence, and reconciles verified attempts for drift with immutable reconcile audit evidence.
- Impact preview and execution status are available through backend APIs: `/actions/{key}/preview` and `/actions/executions/{audit_id}`.
- Phase 3 DoD status: closed for backend scaffold/integration-test level. Object-page frontend trigger remains deferred to Phase 5 workbench unless pulled forward.

## Completed Milestone: Phase 4 - Derived Properties, Rules, and Alerts

| Story | Status | Acceptance Criteria | Next Step |
|---|---|---|---|
| P4.1 Derived Property framework | done | Derived values have explicit dependency facts, rule/function version, evaluation time, high-water classification, and policy-safe explanation | Done: `Person.riskScore` exposes rule version, dependency facts, evaluation time, high-water classification and compartments; hidden derived markings and dependency facts are redacted by actor permissions |
| P4.2 Rule Function and materialization strategy | done | Rule functions can materialize new facts or conclusions after data changes with real-time or async strategy and audit/provenance | Done: `rule.evaluate_access_risk` materializes high-risk `RiskFinding` conclusions through Action runtime, and `rule_access_risk` worker consumes outbox changes to run the same rule asynchronously |
| P4.3 Conclusion explanation chain | done | A user can trace any risk/eligibility/status conclusion to allowed source facts, hidden-source placeholders, rule version, and time | Done: `/objects/{rid}/explanation` explains rule-conclusion `RiskFinding` objects with rule/version, derived input, evaluation time, visible dependency facts, and hidden-dependency placeholders |
| P4.4 Named ObjectSet alert subscription | done | A named ObjectSet subscription detects new members and enqueues alerts without leaking unauthorized objects | Done: `objectset_subscription` and `alert_event` persist named ObjectSet subscriptions and queued alerts; alert worker evaluates with the subscription actor and enqueues only newly visible members with minimal payload |

## Phase 4 DoD Review

- Derived `Person.riskScore` now carries rule version, dependency facts, evaluation time, high-water classification, and dependency compartments; hidden derived markings and hidden dependency facts are redacted by actor permissions.
- `rule.evaluate_access_risk` materializes high-risk `RiskFinding` conclusions through Action -> Function -> Edits -> Apply with deterministic idempotency, rule provenance, high-water security, and audit/outbox coverage.
- `rule_access_risk` worker consumes outbox changes and invokes the same Action runtime for async rule materialization after data changes.
- `/objects/{rid}/explanation` explains rule-conclusion objects with rule/version, derived input, evaluation time, visible dependency facts, and hidden-dependency placeholders.
- Named ObjectSet subscriptions persist in Alembic-managed tables and alert worker enqueues only subscription-actor-visible new members with minimal alert payload.
- Independent review findings closed: normal object/ObjectSet reads redact rule dependency provenance; Action runtime authorizes create object type grants and provenance dependency RIDs before returning create payloads; alert worker expands beyond the first 1000 visible members instead of permanently skipping later members.
- Phase 4 DoD status: closed for backend scaffold/integration-test level. Next step: wait for confirmation before Phase 4.5 AI plane MVP.

## Completed Milestone: Phase 4.5 - AI Plane MVP

| Story | Status | Acceptance Criteria | Next Step |
|---|---|---|---|
| P4.5.1 AgentToolBinding registry | done | Function/Action bindings expose typed tools with autonomy tier and risk tier; tool list is constrained by actor permissions | Done: `agent_tool_binding` metamodel/migration, MVP Action bindings, and `/ai/tools` permission-gated listing |
| P4.5.2 Ontology RAG projection and retrieval | done | Retrieval returns typed object context with schema, source/provenance, classification, and no unauthorized objects | Done: `ontology_vector_projection` is maintained from outbox without sensitive property text, `/ai/rag/search` uses policy-gated recall plus ObjectSet refinement, and returned contexts include visible text, schema, source, security, and redacted object payloads |
| P4.5.3 T0 read-only Copilot and T1 drafted actions | done | Agent reads only through ObjectSet/RAG, drafts actions through Action preview/approval, and does not apply Edits directly | Done: `/ai/agent/invoke` supports T0 policy-gated RAG and T1 Action preview-to-approval drafts with `is_agent` audit records, no direct Edit application, and DB-enforced pending draft idempotency |
| P4.5.4 Offline Eval gate | done | Eval covers tool accuracy, unauthorized-access attempts, and mis-action prevention; report is required before higher autonomy | Done: `run_offline_eval` gates 11 cases including tool accuracy, function binding forbid, route-level audit/edit access, RAG projection sensitivity, route-level direct RAG audit, unauthorized RAG blocking, denied-action prefetch guard, T0 action blocking, T1 no-apply, duplicate draft reuse, and vector RLS SQL |

## Phase 4.5 DoD Review

- `AgentToolBinding` is persisted through Alembic and `/ai/tools` lists only actor-permitted, explicitly bound tools with autonomy and risk tiers.
- Ontology RAG projection is maintained from outbox without sensitive property text, has PostgreSQL RLS, and `/ai/rag/search` performs policy-gated recall, ObjectSet refinement, audited retrieval, and returns visible text, schema, source, security, and redacted object payloads.
- `/ai/agent/invoke` implements T0 read-only RAG and T1 Action preview-to-approval drafts; T0 cannot draft actions and T1 does not apply Edits directly.
- Agent steps, direct RAG searches, and Action previews can be audited with `is_agent=true`; T1 drafts create pending approvals for human execution through the Action path and reuse identical pending drafts with a DB-enforced pending idempotency key.
- Independent review findings closed: `/audit` and `/edits` require audit/admin roles and redact unauthorized RIDs; vector projection avoids sensitive content and has RLS; direct RAG search is audited; duplicate T1 drafts have database idempotency; function bindings fail closed without grants; denied agent tools are rejected before RAG retrieval; offline eval covers the repaired controls.
- Offline eval is executable and part of `make check`, covering 11 security and correctness cases for the AI plane, including route-level probes for audit/edit access and direct RAG audit.
- Phase 4.5 DoD status: closed for backend scaffold/integration-test level. Next step: wait for confirmation before Phase 5 application workbench.

## Completed Milestone: Phase 5 - Application Workbench

| Story | Status | Acceptance Criteria | Next Step |
|---|---|---|---|
| P5.1 Object list/detail/relationship view | done | Non-technical users can inspect objects and relationships without SQL/Gremlin; hidden objects/properties stay redacted by policy | Done: `/workbench/objects`, `/workbench/objects/{rid}`, and `/workbench/objects/{rid}/graph` expose policy-gated list/detail/Cytoscape contexts with available Actions and recent activity; independent review findings on hidden root probing and hidden property activity leakage were fixed |
| P5.2 Investigation workbench and named ObjectSet sharing | done | Users can visually compose, save, share, and reopen named ObjectSets for investigation and batch action | Done: `workbench_objectset` migration/model and APIs save, list, reopen, share, and batch-preview Actions from named ObjectSets; shared results evaluate under the current actor; owner-scoped keys avoid cross-actor enumeration |
| P5.3 Alert queue, collaboration comments, and report export | done | Investigation -> judgment -> action loop can be handled from queued alerts with collaboration evidence | Done: workbench alert queue lists/triages owner-scoped visible alerts, supports alert comments, and exports JSON reports with visible object context and safe alert payloads; review findings on query crowd-out and raw alert payload leakage were fixed; comment classification is a deferred hardening item |
| P5.4 Action Console with embedded Copilot | done | Users can launch controlled actions from the workbench, with Copilot constrained to ObjectSet/Action permissions | Done: Action Console previews controlled alert-context Actions through dry-run Action runtime, embeds existing T0/T1 Copilot for approval drafts, keeps alert/object/action permissions enforced, and covers denial paths for missing visibility, action grants, and target-type mismatch |

## Phase 5 DoD Review

- Object workbench APIs let users browse object lists, details, relationships, visible history, and Cytoscape-ready graph contexts without SQL/Gremlin; object and relationship visibility is predicate-pushed and properties are redacted by policy.
- Investigation workbench APIs persist named ObjectSets, support owner-scoped keys, sharing, reopening under the current actor's permissions, and batch Action previews without applying Edits.
- Alert workbench APIs list/triage owner-scoped visible alerts, support collaboration comments, and export safe JSON reports with visible object context and sanitized alert payloads.
- Action Console APIs launch controlled dry-run previews and embedded T0/T1 Copilot approval drafts from alert context, reusing Action runtime and Agent runtime without direct writes.
- Independent review findings closed: hidden object probing, hidden activity payloads, saved ObjectSet key enumeration, alert queue crowd-out/raw payload leakage, and Action Console denial-path coverage.
- Deferred hardening item: comment body classification/marking support so user-entered notes can carry explicit security labels beyond current alert-level access control.
- Phase 5 DoD status: closed for backend scaffold/API level. A React/Cytoscape UI shell remains a frontend implementation layer on top of these APIs.

## Completed Milestone: Phase 6 - Platformization and Scale

| Story | Status | Acceptance Criteria | Next Step |
|---|---|---|---|
| P6.1 Multi-tenant foundation and ontology package marketplace | done | Tenant isolation is explicit; ontology packages can be installed and versioned without crossing tenant boundaries | Closed with tenant registry, membership roles, package installs, tenant-scoped ObjectSet/action/projection/materialization/link enforcement |
| P6.2 Branch development, impact analysis, and expand-migrate-contract merge | done | Schema changes can be staged, analyzed, merged, and rolled back by branch without downtime | Done: branch proposals, impact analysis, safe EMC merge, rollback/abandon, audit proof, drift/idempotency guards |
| P6.3 Advanced entity resolution with probabilistic and graph context | done | Entity resolution exposes calibrated candidates with graph-context evidence and measurable recall/precision gates | Done: calibrated ER candidates carry evidence, score bands, four relation states, policy-gated APIs, and scorer-backed eval gates |
| P6.4 Large-scale graph projections and traversal gates | done | Graph projections support scale-triggered traversal with latency evidence and no authorization bypass | Done: ObjectSet, Workbench, object links, and derived risk graph reads use graph projections with fail-closed freshness/fanout gates and traversal evidence |
| P6.5 Federated deployment, disaster recovery, and compliance evidence | done | RPO/RTO and compliance evidence are explicit, testable, and audit-ready | Done: tenant-scoped deployment/DR/compliance evidence with RPO/RTO gates, append-only audit binding, RLS, and review hardening |
| P6.6 T2/T3 AI autonomy eval gates | done | Higher autonomy requires bounded domains, explicit eval thresholds, and audited automatic execution controls | Done: persisted eval gates, service-owned thresholds, bounded T2 automatic execution, T3 fail-closed, audit/RLS hardening, and offline eval coverage |

### P6.1 Completion Notes

- Added tenant, tenant package install, tenant membership, object tenant scope, and projection tenant scope migrations with SQLite checks and PostgreSQL dry-run coverage.
- Default tenant now installs the `enterprise_access_risk` package and seeds explicit membership roles; non-default tenant selection requires membership instead of trusting `X-Tenant-Id` alone.
- Tenant package installation now gates legacy ontology catalogs, ObjectSet base types, direct object reads, AI tools/agent actions, Workbench actions, Action invoke/preview, approvals, RAG, and projections.
- Object rows, projection rows, materialized identity lookup, deterministic materialized RIDs, ER weak candidates, and graph links are tenant-scoped; cross-tenant links are rejected before edit/audit/outbox writes.
- Independent security review findings closed for P6.1: header spoofing, installed-package bypasses, projection leakage, materialization cross-tenant identity conflicts, and cross-tenant link dependencies.

### P6.2 Increment Notes

- Branch metadata and package-scoped schema change proposals are in place with tenant-admin enforcement and impact analysis for expand/migrate/contract changes.
- Compatible optional `add_property` expand changes can merge into the main ontology; incompatible contract changes are blocked before schema mutation.
- Branch merge and rollback now emit immutable audit rows. Merged optional expand properties can be rolled back by branch only while unpopulated; populated rollback attempts are blocked with 409.
- Open branches can be abandoned by tenant admins; proposed changes are rejected, later merge is blocked, and the abandon decision is audited.
- Rollback populated-value checks cover all tenants because `property_type` is still global metamodel state in this phase.
- Duplicate branch schema proposals are rejected before merge and backed by a database uniqueness constraint.
- Branch creation records base object-type schema versions; merge blocks stale branches when main schema drift is detected.
- Rollback audit now records property metadata, global populated-count proof, and schema version before/after evidence.
- Object type schema version bumps now use atomic database updates instead of Python read-modify-write.
- Expand/migrate/contract branch changes can now merge when safe: optional add-property, non-lowering classification migrate, and globally unpopulated remove-property.
- Branch rollback now reverses expand, migrate, and contract changes in reverse order with audit evidence.
- Independent review findings closed: cross-tenant rollback drift, duplicate proposals, stale base schema drift, rollback audit proof, and atomic schema version updates.

### P6.2 Completion Notes

- P6.2 DoD status: closed for backend scaffold/integration-test level. Schema branch operations are tenant-admin gated, package-scoped, audited, and covered by `make check` plus Alembic dry-run.
- Residual production concern: `property_type` remains a global package metamodel in this phase; tenant-local package forks should be handled as a later marketplace/versioning enhancement, not by silently tenant-scoping property metadata mid-phase.
- Next step: P6.3 advanced entity resolution with probabilistic and graph-context evidence.

### P6.3 Increment Notes

- Planned order: candidate schema/evidence metadata -> probabilistic scoring -> graph-context evidence -> eval gate and calibrated thresholds.
- ER candidates now carry P6.3 metadata: relation, score band, probabilistic features, and graph evidence, with Alembic migration coverage.
- Weak email ER candidates now use deterministic probabilistic feature scoring instead of a fixed confidence constant.
- ER scoring now includes graph-context evidence from shared outgoing links and boosts calibrated confidence without crossing tenant boundaries.
- `/entity-resolution/candidates` exposes calibrated candidates only when both sides are visible to the actor, with graph evidence targets redacted by policy.
- Entity resolution now has an offline precision/recall eval gate covered by `make check`.
- ER scoring now emits `same_as`, `possibly_same_as`, `conflicts_with`, and `supersedes` relation states from confidence, status-conflict, and supersession evidence.
- Independent review P2 fixes: graph-context scoring ignores cross-tenant/deleted targets, terminal status conflicts override supersession, and the eval gate now exercises the real scorer.
- ER candidate evidence is now sanitized through a shared allowlist before persistence and again on API output with policy-gated graph targets.
- SQLite ER candidate fast-path column sync now applies relation and score-band CHECK constraints aligned with Alembic metadata.

### P6.3 Completion Notes

- P6.3 DoD status: closed for backend scaffold/integration-test level. ER candidates are calibrated from probabilistic features plus graph context, expose `same_as`/`possibly_same_as`/`conflicts_with`/`supersedes`, and are gated by policy-pushed visible RID subqueries.
- Graph-context evidence cannot raise confidence from cross-tenant or deleted targets, API evidence is allowlisted and graph targets are filtered by actor visibility, and the eval gate calls the real scorer for precision/recall accounting.
- Independent review findings closed: graph scoring contamination, supersession-vs-conflict precedence, static eval fixtures, partial evidence sanitization, and SQLite fast-path constraint drift.
- Next step: P6.4 large-scale graph projections and traversal gates.

### P6.4 Increment Notes

- Planned order: projected ObjectSet traversal -> scale/staleness traversal gates -> traversal latency evidence -> graph projection indexes/migration coverage -> independent security/performance review.
- ObjectSet `searchAround`/`pivotTo` traversal now reads `graph_link_projection` with target visibility predicates pushed into the projection join and returns policy-safe traversal plan evidence.
- ObjectSet traversal now fails closed when graph projection lag exceeds the traversal gate, returning no stale edges and recording blocked plan evidence instead of falling back to `obj_link`.
- ObjectSet traversal plan evidence now includes per-traversal latency, SLO threshold, and SLO pass/fail status.
- Graph traversal scale indexes now cover tenant-scoped outgoing and incoming projection lookups, with Alembic upgrade/downgrade and PostgreSQL dry-run coverage.
- Workbench relationship and graph helpers now read `graph_link_projection` for outgoing/incoming links; seed data backfills graph projection rows for direct scaffold links.
- ObjectSet traversal now enforces a bounded fanout gate via `maxEdges`, records edge limits and truncation in plan evidence, and keeps hidden edges out of counts.
- Independent review High fixes: traversal freshness now fails closed on missing/stale graph checkpoints with pending link/unlink outbox detection, and seed graph backfill is limited to fixed seed links without advancing existing checkpoints.
- Independent review fanout fix: traversal now fails closed on fanout limit exceed instead of returning partial relationship results.
- Object output links and derived risk graph reads now use `graph_link_projection`; rule worker catches graph projection up before evaluating access-risk rules.
- Independent review index fix: Workbench outgoing/incoming relationship scans now have tenant/from/deleted and tenant/to/deleted projection indexes in addition to typed traversal indexes.

### P6.4 Completion Notes

- P6.4 DoD status: closed for backend scaffold/integration-test level. Large-scale traversal paths no longer read raw `obj_link` for ObjectSet traversal, Workbench relationship views, object link output, or derived risk graph inputs.
- Traversal freshness fails closed on missing checkpoints, stale pending link/unlink outbox events, and projection lag beyond the gate; fanout limit exceed also fails closed instead of returning partial graph results.
- Traversal plans expose projection lag, checkpoint and pending outbox evidence, edge limits, truncation/block reasons, latency, SLO threshold, and SLO pass/fail status.
- Alembic migrations 0028 and 0029 add tenant-scoped graph projection indexes for typed traversal and Workbench full relationship scans, with downgrade and PostgreSQL dry-run coverage.
- Independent review findings closed: missing/stale checkpoint fail-open, unsafe seed backfill/checkpoint mutation, partial fanout results, raw-link object/derived-risk surfaces, and missing Workbench projection indexes.
- Next step: P6.5 federated deployment, disaster recovery, and compliance evidence.

### P6.5 Increment Notes

- Planned order: federated deployment site registry and health evidence -> DR plan and backup/restore run evidence -> compliance evidence bundle and audit gate -> independent security/operations review.
- Federated deployment site registry is in place with tenant-admin registration, tenant-scoped listing, explicit RPO/RTO targets, latest health evidence, and immutable audit-linked health evidence rows.
- DR plans now bind primary/recovery deployment sites inside the tenant, and backup/restore drill runs compute RPO/RTO pass-fail status with append-only audit-linked evidence.
- Compliance evidence bundles now aggregate audit-chain integrity, deployment-site health, and DR drill controls into append-only audit-linked attestations gated to auditors/admins.
- Operations hardening added DR site role validation and a freshness gate so stale deployment/DR evidence cannot pass compliance attestation.
- Independent review P1 database hardening added tenant-consistent composite foreign keys and PostgreSQL RLS policies for P6.5 deployment, DR, and compliance evidence tables.
- Independent review P1 health-status hardening now requires latest deployment health evidence to be `healthy`; degraded/unreachable/planned/draining sites fail compliance attestation.
- Independent review P2 fixes restricted resilience topology/DR reads to admin/auditor roles and added an auditable append-only deployment health evidence refresh endpoint.
- Independent review P2 evidence binding now stores stable evidence hashes on health, DR run, and compliance bundle rows and mirrors those hashes into immutable audit simulations.

### P6.5 Completion Notes

- P6.5 DoD status: closed for backend scaffold/integration-test level. Deployment sites, health evidence, DR plans, DR run evidence, and compliance evidence bundles are tenant-scoped and Alembic-managed.
- RPO/RTO evidence is explicit and machine-checked: site health evaluates replication lag/restore duration; DR runs evaluate backup lag/restore duration; compliance bundles aggregate audit-chain, site-health, and DR-run controls.
- Evidence rows are append-only in PostgreSQL, linked to immutable audit rows, and carry stable evidence hashes mirrored into audit simulations for traceability.
- PostgreSQL RLS and tenant-consistent composite foreign keys protect P6.5 tables from cross-tenant evidence contamination; read APIs are gated to admin/auditor roles.
- Independent review findings closed: DB-level tenant integrity/RLS, unhealthy site compliance pass, overbroad topology reads, missing health refresh path, and weak audit/evidence binding.
- Next step: P6.6 T2/T3 AI autonomy eval gates, after confirmation.

### P6.6 Increment Notes

- Planned order: persisted autonomy eval gate records -> T2 bounded automatic execution controls -> T3 fail-closed until stronger eval evidence exists -> independent safety review.
- RED tests added for persisted autonomy eval gate DDL plus T2/T3 fail-closed behavior before RAG/action preview when no passing gate exists.
- Persisted autonomy eval gate schema is in place; T2 action autonomy now denies before RAG/action preview unless a same-tenant passed gate exists, and T3 remains fail-closed.
- RED tests added for autonomy eval gate recording: admin/auditor-only, explicit thresholds/metrics, evidence hash, audit binding, and failed gates not satisfying T2.
- Autonomy eval gates can now be recorded by tenant admin/auditor APIs with explicit metric thresholds, pass/fail status, stable evidence hash, and immutable audit binding.
- RED tests added for bounded T2 automatic execution: passed gate auto-applies `risk.mark_false_positive`, while high-risk `asset.revoke_access` remains denied before RAG/action preview even with a gate.
- T2 bounded automatic execution is enabled only for low/medium risk tool bindings with a passed eval gate; applied actions still go through Action runtime and emit agent/action audit evidence.
- RED test added for T3 fail-closed audit clarity: a recorded T3 gate must be acknowledged in denial audit while T3 execution remains disabled.
- T3 remains execution-disabled in Phase 6, but denial audit now records any matching passed T3 gate id/evidence hash plus `t3_enabled=false`.
- RED test added to fold P6.6 controls into offline eval: T2 no-gate denial, T2 bounded auto-apply, and T3 disabled audit must be reported as eval cases.
- Offline eval now reports 14 cases, including P6.6 T2 no-gate denial, T2 bounded auto-apply through real Action runtime, and T3 disabled audit evidence.
- Independent review High #1 RED tests added: latest failed/revoked gate for the same tenant/tier/scope must override older passed gates and deny before RAG/action preview.
- Review High #1 fixed: agent gate lookup now uses the latest non-expired gate per tenant/tier/scope, and only latest `passed` gates satisfy T2/T3 audit checks.
- Independent review High #2 RED tests added: self-attested unknown thresholds must be rejected, and submitted low thresholds must not lower service minimums.
- Review High #2 fixed: autonomy gate recording now enforces service-owned minimum thresholds, rejects unknown self-attested thresholds, validates finite 0..1 scores, and persists effective thresholds.
- Independent review Medium #3 RED test added: autonomy gate recording must require a dedicated action grant; auditor-only users cannot create passed gates.
- Review Medium #3 fixed: autonomy gate recording now requires `ai.autonomy.eval_gate.record` action permission; auditor-only users remain read-only.
- Independent review Medium #4 RED test added: T2 must rely on structured `needs_approval`, not preview reason text, before any live invoke.
- Review Medium #4 fixed: ActionResult now carries structured `needs_approval`; T2 refuses approval-gated previews before any live invoke without parsing reason text.
- Independent review Medium #5 RED tests added: gate record/lookup must install DB policy context, and PostgreSQL migration SQL must force RLS on autonomy gates.
- Review Medium #5 fixed: autonomy gate record and lookup install database policy context, while migration 0035 enables `FORCE ROW LEVEL SECURITY`.

### P6.6 Completion Notes

- P6.6 DoD status: closed for backend scaffold/integration-test level. Higher autonomy is gated by append-only, tenant-scoped `agent_autonomy_eval_gate` records with stable evidence hashes, audit binding, PostgreSQL RLS, and `FORCE ROW LEVEL SECURITY`.
- T2 automatic execution is bounded to low/medium risk agent tool bindings with the latest non-expired passed gate for the same tenant/tier/scope; high-risk and approval-gated previews deny before live invoke.
- Gate recording uses service-owned minimum thresholds, rejects unknown self-attested thresholds, validates finite 0..1 scores, requires `ai.autonomy.eval_gate.record` action permission, and installs DB tenant policy context.
- T3 remains disabled in Phase 6; denials are audited with matching gate evidence when present and `t3_enabled=false`.
- Offline agent eval now reports 14 real-path cases including P6.6 no-gate denial, bounded T2 auto-apply, and T3 disabled audit evidence.
- Independent review findings closed: stale passed gate override, self-attested thresholds, overbroad auditor write permission, string-parsed approval gates, and incomplete gate RLS context.

## Phase 6 DoD Review

- Phase 6 DoD status: closed for backend scaffold/integration-test level. Multi-tenant isolation, package installs, branch evolution, advanced ER, scale-gated graph traversal, resilience/compliance evidence, and T2/T3 autonomy gates are all Alembic-managed and covered by `make check`.
- Final objective verification: `make check` is green with 213 tests, and PostgreSQL Alembic dry-run renders successfully.
- Residual production work remains environment-level: live PostgreSQL/RLS integration execution, real deployment roles/secret manager wiring, and production eval evidence signing/attestation outside the scaffold.
- Next step: wait for confirmation before defining the post-Phase-6 hardening/production rollout backlog.

## Current Milestone: Post-Phase-6 Production Hardening

| Story | Status | Acceptance Criteria | Next Step |
|---|---|---|---|
| H1 Secret resolver production boundary | done | Production code cannot resolve source-system credentials from inline env JSON; JDBC pulls use an explicit secret resolver boundary and fail closed without a configured provider | Done: local/test env fixture resolver preserved; production fails closed without a provider |
| H2 Live PostgreSQL/RLS verification harness | done | A documented optional command verifies Alembic upgrade, seed, tenant context, and RLS behavior against a real PostgreSQL 16 service without replacing `make check` | Done: opt-in harness and docs are present; actual live execution requires `POSTGRES_CHECK_DATABASE_URL` |
| H3 Eval evidence attestation | done | Autonomy gates bind to durable offline eval report evidence instead of free-form evidence blobs; stale or mismatched reports fail closed | Done: gate recording requires persisted eval report id/hash, fresh TTL, tenant match, and matching metrics |
| H4 Production actor/auth boundary | done | `APP_ENV=production` cannot rely on the in-memory demo actor directory as an authority; unauthenticated or unmapped actors fail closed | Done: production actor dependency fails closed until a real resolver is configured |
| H5 Deployment readiness docs and CI matrix | done | README/CI document SQLite fast path, PostgreSQL validation path, required env vars, and migration dry-run/up/down expectations | Done: CI readiness matrix and README deployment matrix are documented |

### Post-Phase-6 Increment Notes

- Backlog created from Phase 6 residual production risks: real secret manager boundary, live PostgreSQL/RLS verification, eval evidence attestation, production auth boundary, and deployment readiness documentation.
- H1 RED test planned: `APP_ENV=production` must reject env JSON JDBC secrets before opening a JDBC connection, while preserving the local/test env fixture path.
- H1 secret resolver boundary implemented: JDBC uses an explicit local/test `EnvJsonSecretResolver`, while `APP_ENV=production` fails closed before opening a JDBC connection if no production provider is configured.
- H1 completion: `make check` passed with 214 tests after the production JDBC secret boundary change.
- H2 RED tests planned: expose `postgres-check` as an opt-in Make target and require a non-SQLite `POSTGRES_CHECK_DATABASE_URL` before the harness can run.
- H2 opt-in harness added: `make postgres-check` runs `scripts/postgres_check.py`, requires `POSTGRES_CHECK_DATABASE_URL`, upgrades Alembic, seeds data, installs PG policy context, and checks alice/bob secret-asset RLS visibility.
- H2 RED docs test added: README must document `make postgres-check`, `POSTGRES_CHECK_DATABASE_URL`, and that the command is not part of `make check`.
- H2 docs added: README documents the opt-in PostgreSQL/RLS check, its required URL, and the owner-bypass failure mode.
- H2 completion: `make postgres-check` is available as an opt-in live PostgreSQL command; it is intentionally outside `make check` and was not executed here because no PostgreSQL URL was provided.
- H3.1 RED planned: offline agent eval reports must be persisted as append-only, tenant-scoped records with a stable report hash, evidence hash, and audit pointer.
- H3.1 completion: `agent_eval_report` model/migration and `record_offline_eval_report` are present; the equivalent Makefile check sequence passed with 219 tests, but this PowerShell PATH does not provide a `make` executable.
- H3.2 RED tests added: gate recording must reject missing persisted reports, mismatched report hashes, and stale report evidence.
- H3.2 completion: autonomy eval gates now validate tenant-scoped report id/hash, report freshness, report status for passing gates, and submitted metrics against persisted report metrics; equivalent Makefile check sequence passed with 222 tests.
- H4 RED planned: `APP_ENV=production` must reject demo `X-Actor-Id` authentication before resolving in-memory users or tenant memberships.
- H4 completion: `current_actor` now rejects production requests with `production actor resolver is not configured`; local demo headers remain available, and the JDBC production secret test now exercises the connector directly after local source setup.
- H5 RED tests added: CI must expose sqlite fast path, PostgreSQL migration dry-run, and SQLite migration up/down matrix targets; README must document deployment readiness commands and env vars.
- H5 completion: GitHub Actions now runs a readiness matrix for `make check`, `make alembic-dry-run`, and Alembic SQLite upgrade/downgrade; README documents `APP_ENV=production`, PostgreSQL `DATABASE_URL`, `POSTGRES_CHECK_DATABASE_URL`, and validation expectations.
- Live PostgreSQL/RLS follow-up: using the PostgreSQL URL from `F:\Soft\Palantir\ontology-platform\.env` exposed real PostgreSQL issues and fixes: direct script import path, percent-encoded Alembic URLs, Alembic revision ids longer than PostgreSQL's default version table width, and parameterized GUC setup. An isolated-schema migration now reaches head, but the final RLS proof cannot pass with that URL because its role has `rolbypassrls=true`; a non-BYPASSRLS runtime URL is required for the final RLS assertion.

### Post-Phase-6 Hardening Review

- H1-H5 status: complete at scaffold/integration-test level.
- Objective verification: equivalent Makefile check sequence is green with 226 tests. The local PowerShell PATH still lacks a `make` executable, so verification used `ruff check . && ruff format --check . && mypy app && pytest -q` through `.venv-check`.
- Residual external validation: live PostgreSQL/RLS check still requires a caller-provided `POSTGRES_CHECK_DATABASE_URL`; production actor resolver and production secret manager remain explicit deployment integrations rather than demo fallbacks.

## Working Rules

- One green increment equals one commit.
- Do not weaken, delete, or skip tests to make the build green.
- Stop and ask when specs are ambiguous, tradeoffs affect security/scope/performance, a heavy dependency is needed, or the inner loop is still red after three self-retries.
