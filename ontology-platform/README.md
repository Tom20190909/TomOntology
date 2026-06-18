# Ontology Platform — Reference Scaffold

一个**可运行**的本体运行时参考实现，落地了 V3 架构方案的核心抽象：
**Ontology 元模型 · ObjectSet · Edit · Action→Function→Edits · Policy（双层权限+高水位）· 不可篡改 Audit**。

> 配套设计文档：`../工程实施规格_V3.md`（DDL / API 契约 / DSL / CQRS / 路线图）与 `../palantir_ontology_enterprise_system_V3.md`（架构方案）。
> 本脚手架对应 V3 的 **Phase 0–3 内核闭环**；搜索/图/向量投影、AI 平面、应用工作台在规格文档中给出设计与后续 Sprint。

## 30 秒快速启动（零外部依赖，SQLite）

```bash
cd ontology-platform
pip install -r requirements.txt
uvicorn app.main:app --reload          # 启动时自动建表 + 注入 access-risk 样例本体
# 打开 http://127.0.0.1:8000/docs 交互式 API
```

跑测试（端到端验证全部核心能力）：

```bash
pip install -r requirements.txt
pytest -q                              # 7 passed
```

## 完整本地栈（PostgreSQL + OpenSearch + Redis）

```bash
cp .env.example .env                   # 把 DATABASE_URL 改成 postgresql+psycopg://...
docker compose up -d                   # postgres / opensearch / redis / api
```

## Optional PostgreSQL/RLS Check

`make check` remains the daily green/red signal and does not require Docker or an external PostgreSQL service.
When you need to verify real PostgreSQL migration, seed data, tenant context, and RLS behavior, provide an explicit PostgreSQL 16 runtime URL:

```bash
POSTGRES_CHECK_DATABASE_URL=postgresql+psycopg://app_user:app_password@localhost:5432/ontology_test make postgres-check
```

If migrations require an owner role, keep the RLS proof on the runtime role and pass the migrator separately:

```bash
POSTGRES_MIGRATION_DATABASE_URL=postgresql+psycopg://owner:owner_password@localhost:5432/ontology_test \
POSTGRES_CHECK_DATABASE_URL=postgresql+psycopg://app_user:app_password@localhost:5432/ontology_test \
make postgres-check
```

This command is not part of `make check`. It runs Alembic upgrade through `POSTGRES_MIGRATION_DATABASE_URL` when provided, then seeds the access-risk ontology and checks RLS through `POSTGRES_CHECK_DATABASE_URL`.
The runtime URL must use a role without `BYPASSRLS`; if PostgreSQL owner bypass makes RLS ineffective, the command fails.

## Deployment Readiness Matrix

`make check` is the required local and PR fast path. It uses SQLite and must stay green before every commit:

```bash
make check
```

CI also runs the PostgreSQL migration dry-run and a SQLite migration up/down check:

| Path | Command | Purpose |
|---|---|---|
| SQLite fast path | `make check` | Lint, format check, mypy, and the full test suite without external services |
| PostgreSQL migration dry-run | `make alembic-dry-run` | Render production PostgreSQL DDL, including RLS and append-only audit/evidence controls |
| SQLite migration up/down | `alembic upgrade head` then `alembic downgrade base` | Prove migrations can apply and roll back on the unit-test fast path |
| Optional live PostgreSQL/RLS | `POSTGRES_CHECK_DATABASE_URL=postgresql+psycopg://... make postgres-check` | Verify migrations, seed data, tenant context, and RLS against a real PostgreSQL 16 database; use `POSTGRES_MIGRATION_DATABASE_URL` for a separate owner migrator |

Required production environment variables:

```bash
APP_ENV=production
DATABASE_URL=postgresql+psycopg://app_user:app_password@postgres:5432/ontology
```

`APP_ENV=production` rejects SQLite, demo actor headers, and local JSON JDBC secrets. A deployment must provide a PostgreSQL `DATABASE_URL`, a real actor/auth resolver, and a production secret manager binding before serving traffic. `POSTGRES_CHECK_DATABASE_URL` is only for the opt-in validation command and is intentionally separate from `DATABASE_URL`.

## API 速览

样例内置两个用户（通过请求头 `X-Actor-Id` 切换，演示权限）：

| 用户 | 角色 | 密级 | compartments |
|---|---|---|---|
| `alice` | security-analyst | internal | — |
| `bob` | security-admin, admin | secret | project-x |

```bash
# 1) 列出本体对象类型
curl localhost:8000/ontology/object-types

# 2) ObjectSet：活跃人员 -> 他们访问过的资产（过滤 + 关系遍历，一条管道）
curl -X POST localhost:8000/objectsets/query -H "X-Actor-Id: bob" -H "content-type: application/json" -d '{
  "base_type":"Person",
  "pipeline":[
    {"op":"filter","args":{"property":"status","operator":"eq","value":"active"}},
    {"op":"searchAround","args":{"linkType":"accessedAsset"}}
  ]}'

# 3) 高水位属性脱敏：alice 看不到派生的 riskScore（confidential），bob 能看到
curl localhost:8000/objects/ri.person.zhangwei -H "X-Actor-Id: alice"   # 无 riskScore / salaryBand
curl localhost:8000/objects/ri.person.zhangwei -H "X-Actor-Id: bob"     # 有 riskScore

# 4) Action 审批门：撤销对 confidential 资产的访问 -> 需审批 -> 批准后执行
curl -X POST localhost:8000/actions/asset.revoke_access/invoke -H "X-Actor-Id: bob" -H "content-type: application/json" -d '{
  "input":{"person_rid":"ri.person.zhangwei","asset_rid":"ri.asset.crm","reason":"offboarding"}}'
  # -> {"status":"pending_approval", ...}
curl -X POST localhost:8000/actions/asset.revoke_access/invoke -H "X-Actor-Id: bob" -H "content-type: application/json" -d '{
  "input":{"person_rid":"ri.person.zhangwei","asset_rid":"ri.asset.crm","reason":"offboarding"},"approve":true}'
  # -> {"status":"applied","edits":[{"op":"unlink",...}]}

# 5) 审计与 Edit 日志（每次动作、每个变更都留痕）
curl localhost:8000/audit -H "X-Actor-Id: bob"
curl localhost:8000/edits -H "X-Actor-Id: bob"

# 6) 权限拒绝：alice 无权执行 revoke
curl -X POST localhost:8000/actions/asset.revoke_access/invoke -H "X-Actor-Id: alice" -H "content-type: application/json" -d '{
  "input":{"person_rid":"ri.person.zhangwei","asset_rid":"ri.asset.wiki","reason":"x"}}'
  # -> {"status":"denied", ...}
```

## 项目结构

```
ontology-platform/
├─ app/
│  ├─ main.py                 # FastAPI 入口；lifespan 建表 + seed
│  ├─ config.py / db.py       # 配置与 SQLAlchemy engine（SQLite 默认 / Postgres 生产）
│  ├─ models.py               # 元模型 + 对象实例 + Edit 日志 + Audit（System of Record）
│  ├─ schemas.py              # API 契约（Pydantic）：Actor / ObjectSet / Action
│  ├─ core/
│  │  ├─ edits.py             # Edit：变更的原子单位 + 构造器
│  │  ├─ edit_engine.py       # simulate / apply（幂等、事务化）
│  │  ├─ objectset.py         # ObjectSet 求值：filter/search/searchAround/pivotTo + 权限内生
│  │  ├─ policy.py            # 双层权限（markings×grants）+ 高水位 + 属性脱敏
│  │  ├─ action_runtime.py    # Action→Function→Edits→校验→仿真→审批→应用→审计
│  │  └─ audit.py             # 不可篡改审计写入
│  ├─ ontology/functions.py   # 派生属性 + Action 业务函数（返回 Edits，不直接写库）
│  ├─ api/                    # 路由 + Actor 解析
│  └─ seed/access_risk.py     # MVP 领域种子：Person/Asset/RiskFinding + 3 个 Action
└─ tests/test_smoke.py        # 7 个端到端用例
```

## 哪些是“真的”、哪些是“占位”

**已真实实现：** 元模型注册、对象实例、ObjectSet 组合算子与遍历、Edit 事件溯源、Action 标准链路（权限→函数→Edits→仿真→审批→幂等应用→审计）、双层权限与派生属性高水位脱敏、审计/Edit 查询。

**当前为占位/单机简化（规格文档给出生产设计）：** 搜索走内存回退（生产→OpenSearch 投影）、图遍历走 `obj_link` 表（生产→AGE/Neo4j 投影或 PG 递归 CTE）、属性以 JSON 存储（生产→CQRS 多投影）、Actor 来自内存目录（生产→OIDC/Token）、Policy 为配置式（生产→Cedar/Rego + 谓词下推/RLS）。

每个占位点在 `工程实施规格_V3.md` 里都有对应的生产化方案与 Sprint。
