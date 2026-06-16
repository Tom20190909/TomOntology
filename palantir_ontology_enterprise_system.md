# 基于 Palantir Ontology 思想的企业级系统架构方案 V2

> 目标不是复制 Palantir 的专有实现，而是复刻其核心架构思想：以本体作为企业运行语义层，把数据、权限、推理、工作流、行动和审计统一到同一个可执行模型中。

## 0. 架构师审阅结论

原方案抓住了几个正确方向：本体、关系图谱、多源融合、实体解析、细粒度权限、推理和回写闭环都被纳入了范围；这说明方案没有停留在普通 BI 或知识图谱层面，而是在尝试做一个企业级语义操作系统。

但它目前最大的问题是：把系统理解成“图库 + 规则引擎 + 数据融合 + 回写”的技术组合，仍然偏数据平台视角。真正的 Palantir Ontology 更接近一个“可执行的业务对象层”：对象类型、关系、属性、动作、权限、函数、应用界面和审计都围绕同一个语义模型组织。用户不只是查询图，而是在本体对象上执行受控行动。

因此，本次修订把架构重点从“存储和图查询”调整为“本体运行时 + 行动闭环 + 治理横切能力”。

## 1. 原方案优点

1. **方向正确**
   - 以本体层作为系统基座，而不是把本体当成知识库附属物。
   - 明确提出多源融合、实体解析、溯源和版本，这是企业级系统的基本盘。
   - 意识到回写是独立复杂问题，而不是读取能力的附属功能。

2. **闭环意识强**
   - 覆盖了从数据接入、建模、查询、推理、权限到回写的完整链路。
   - 把审计、幂等、失败重试、死信队列、Saga 等企业工程问题纳入视野。

3. **工程组件相对完整**
   - 图存储、全文检索、流处理、规则引擎、前端图可视化、Kubernetes、可观测性均有考虑。
   - 能作为宏观技术蓝图的初稿。

4. **能识别关键难点**
   - 实体解析、权限过滤、推理性能、数据质量、回写污染源系统等风险都被列出。

## 2. 原方案主要问题

1. **把本体过度等同于图模型**
   - 本体不是“所有属性都是边”。企业对象既有 primitive property，也有 link property，还应有 derived property、action、interface、policy。
   - 图是重要存储与查询视角，但不是唯一运行模型。否则会退化成知识图谱平台。

2. **缺少 Action Model**
   - Palantir Ontology 的强点不只是“看见关系”，而是让用户在对象上采取行动。
   - 回写不应只是数据层写入适配器，而应通过 Action Type 进行：校验、仿真、审批、执行、审计、补偿。

3. **安全与权限阶段过晚**
   - 原路线把安全放到 Phase 5，这会导致前四阶段的数据模型、API、缓存、推理、回写都可能没有权限语义。
   - 企业级本体系统必须从第一天就内建 ABAC/ReBAC、数据分级、审计和 purpose-based access。

4. **技术选型过早重型化**
   - JanusGraph + Cassandra + Elasticsearch + Kafka + Flink + Drools + Kubernetes 适合大规模平台，但不适合 MVP 起步。
   - 过早引入分布式图库会把团队拖入运维复杂度，而不是验证本体语义。

5. **缺少本体生命周期治理**
   - 没有明确 schema version、migration、compatibility、发布流程、回滚策略、租户隔离、领域包等机制。
   - 本体一旦被应用和回写依赖，类型变更就是生产变更。

6. **缺少应用生成和体验模型**
   - 原方案只有“调查工作台 / 图谱浏览器 / 控制台”，容易做成通用图浏览器。
   - 真正有价值的是围绕 Object Type 自动形成对象页、工作流页、列表、告警、协作和行动面板。

7. **推理定义过宽**
   - 前向链、后向链、Prolog/Drools 容易造成复杂性膨胀。
   - 第一阶段更应该实现 derived property、materialized view、规则函数和解释链，再逐步扩展复杂推理。

## 3. 修订后的核心判断

本系统应被定义为：

> 一个以 Ontology Runtime 为核心的企业操作语义平台。它把多源数据映射为业务对象，把业务对象暴露为可权限控制、可查询、可行动、可审计、可演化的运行时模型，并以该模型驱动应用、AI、工作流和源系统回写。

关键区别：

| 维度 | 普通知识图谱 | 数据中台 | 修订后的 Ontology Platform |
|---|---|---|---|
| 核心对象 | 节点和边 | 表、指标、数据集 | 业务对象、关系、动作、函数、策略 |
| 主要用户 | 分析师 | 数据工程师 | 业务用户、运营、分析师、系统 |
| 核心能力 | 关系发现 | 数据集成与治理 | 语义对象上的查询、决策和行动 |
| 权限模型 | 节点/边权限 | 表/行/列权限 | 对象、属性、关系、动作、目的的组合权限 |
| 写入路径 | 通常没有 | 数据管道 | Action Type + 工作流 + 回写适配器 |
| 应用形态 | 图浏览器 | 报表/接口 | 对象驱动应用和 operational workflow |

## 4. 目标架构

```text
┌─────────────────────────────────────────────────────────────────────┐
│                         应用与工作流层                              │
│  Object Pages  Workspaces  Graph Investigation  Alerts  Reports     │
│  Collaboration  Admin Console  AI Copilot  Action Console           │
└───────────────────────────────▲─────────────────────────────────────┘
                                │
┌───────────────────────────────┴─────────────────────────────────────┐
│                         Ontology Runtime                            │
│  Object API  Search API  Graph API  Action API  Function API         │
│  Policy Enforcement  Explanation  Audit  Subscription/Event API      │
└───────────────▲──────────────────────▲──────────────────────▲────────┘
                │                      │                      │
┌───────────────┴────────────┐ ┌───────┴───────────┐ ┌────────┴───────┐
│        Ontology Model       │ │    Action Plane    │ │ Governance     │
│  ObjectType / LinkType      │ │ ActionType         │ │ Policy as Code │
│  Property / DerivedProperty │ │ Validation         │ │ Classification │
│  Function / Interface       │ │ Simulation         │ │ Lineage        │
│  Schema Version / Package   │ │ Approval / Saga    │ │ Audit          │
└───────────────▲────────────┘ └───────▲───────────┘ └────────▲───────┘
                │                      │                      │
┌───────────────┴──────────────────────┴──────────────────────┴────────┐
│                         数据与映射平面                                │
│  Source Registry  Connectors  Mapping DSL  Entity Resolution          │
│  Data Quality  Provenance  Bitemporal Change Log  Materialization     │
└───────────────▲──────────────────────▲──────────────────────▲────────┘
                │                      │                      │
┌───────────────┴────────────┐ ┌───────┴───────────┐ ┌────────┴───────┐
│       Operational Store     │ │ Search / Graph     │ │ Object Storage │
│ PostgreSQL / Event Store    │ │ OpenSearch / Graph │ │ Files / Raw    │
│ Redis Cache                 │ │ Projection         │ │ Artifacts      │
└─────────────────────────────┘ └───────────────────┘ └────────────────┘
```

### 4.1 架构原则

1. **本体是运行时，不只是元数据**
   - 本体模型必须直接驱动 API、权限、UI、动作、审计和回写。

2. **对象优先，图为能力之一**
   - 系统对外暴露 Object API；Graph API 是关系分析能力，不应成为唯一编程模型。

3. **安全横切，从第一天内建**
   - 所有对象、属性、关系、动作、函数和查询结果都必须经过策略裁决。

4. **行动必须走 Action Type**
   - 任何会改变事实、触发工作流或写回源系统的操作，都应建模为 Action Type。

5. **所有事实都必须可解释**
   - 用户看到的对象属性和推理结论必须能追溯到来源、规则、时间和权限过滤。

6. **先做单域闭环，再做通用平台**
   - 不要先搭十亿级图库。先选择一个领域，把接入、建模、权限、行动、审计、回写跑通。

## 5. 本体模型 V2

### 5.1 核心元模型

| 元模型 | 含义 | 关键字段 |
|---|---|---|
| `OntologyPackage` | 一个领域本体包 | name、version、owner、status |
| `ObjectType` | 业务对象类型 | key、displayName、properties、links、actions、interfaces |
| `PropertyType` | 原子属性 | dataType、cardinality、classification、sourceMapping |
| `LinkType` | 对象间关系 | fromType、toType、cardinality、direction、temporal |
| `DerivedProperty` | 派生属性 | expression、dependencies、materializationPolicy |
| `FunctionType` | 可调用业务函数 | input、output、policy、executionMode |
| `ActionType` | 可执行业务动作 | inputSchema、validation、approval、executor、compensation |
| `PolicyBinding` | 权限绑定 | subject、resource、action、condition、purpose |
| `InterfaceSpec` | 对象界面定义 | layout、views、defaultActions |
| `ProvenanceSpec` | 溯源规则 | source、confidence、asOf、observedAt |

### 5.2 对象实例模型

对象实例不是简单节点，而是一个带身份、状态、版本、来源和权限标签的运行时实体：

```json
{
  "rid": "ri.ontology.person.01JZ8P",
  "type": "Person",
  "primaryKey": {
    "employee_id": "E10086"
  },
  "properties": {
    "name": "Zhang Wei",
    "email": "zhang.wei@example.com",
    "riskScore": {
      "value": 0.82,
      "derived": true,
      "explanation": "rule.high_risk_access_pattern.v3"
    }
  },
  "links": {
    "worksFor": ["ri.ontology.org.sales"],
    "accessedAsset": ["ri.ontology.asset.crm-prod"]
  },
  "provenance": {
    "sources": ["hr_db.employee", "iam.audit_log"],
    "confidence": 0.97,
    "validTime": "2026-06-16T00:00:00+08:00",
    "systemTime": "2026-06-16T14:20:00+08:00"
  },
  "security": {
    "classification": "internal",
    "policyTags": ["employee", "iam"]
  }
}
```

### 5.3 对原模型的修正

原方案中“属性不是值，而是关系定义”需要修正为：

> 属性分为原子属性、关系属性和派生属性。原子属性承载对象状态，关系属性承载对象网络，派生属性承载规则或函数计算结果。三者共同构成可执行业务对象。

否则 Person.name、Asset.status、Order.amount 这类业务状态会被不必要地转成边，导致查询、权限、缓存和 UI 复杂化。

## 6. 核心子系统设计

### 6.1 Ontology Registry

负责本体定义的生命周期：

- 本体包管理：领域包、版本、依赖、owner。
- Schema 发布：draft、review、published、deprecated。
- 兼容性检查：属性删除、类型变更、关系基数变更必须走 migration。
- 影响分析：展示哪些数据源、函数、动作、应用会受变更影响。
- Migration 引擎：对象实例和物化视图随 schema 演进。

### 6.2 Mapping 与数据接入

数据接入链路：

```text
Source Registry
  -> Raw Landing
  -> Schema Profiling
  -> Mapping DSL
  -> Data Quality Rules
  -> Entity Resolution
  -> Object Materialization
  -> Ontology Event Log
```

关键要求：

- Mapping DSL 必须显式描述 source field 到 ObjectType/PropertyType/LinkType 的映射。
- 每条事实都保留 source、confidence、valid_time、system_time。
- 实体解析结果必须可人工确认、回滚和解释。
- 低置信度 merge 不应自动污染主对象，应进入候选链接或审核队列。

### 6.3 Entity Resolution

实体解析分三层：

1. **确定性匹配**
   - 员工号、统一社会信用代码、设备序列号、订单号等强标识。

2. **概率匹配**
   - 姓名、地址、邮箱、手机号、组织别名、模糊文本。

3. **图上下文匹配**
   - 共同关系、行为模式、地理邻近、组织归属、访问轨迹。

输出不应只是“合并/不合并”，而应是：

- `same_as`：确认同一实体。
- `possibly_same_as`：候选同一实体。
- `conflicts_with`：冲突事实。
- `supersedes`：版本替代。

### 6.4 Query 与 Function Runtime

查询能力分层：

| 能力 | 用途 |
|---|---|
| Object Query | 面向对象列表、筛选、排序、属性读取 |
| Graph Traversal | 路径探索、邻域展开、关系模式匹配 |
| Search | 全文检索、模糊搜索、对象召回 |
| Function Query | 调用派生函数、评分、解释链 |
| Subscription | 对对象变更、规则命中、行动状态订阅 |

API 不建议直接暴露底层 Gremlin 作为主接口。更合理的是：

- 对应用暴露稳定 Object API / Graph API。
- 对高级用户提供受控 DSL。
- 对内部引擎使用底层图查询语言。

### 6.5 Policy Engine

权限模型从第一阶段内建：

```text
decision = f(subject, object, property, link, action, purpose, context, time)
```

必须覆盖：

- Object-level：能否看到某类对象或某个对象。
- Property-level：能否看到敏感字段。
- Link-level：能否看到对象之间的关系。
- Action-level：能否执行某个动作。
- Function-level：能否调用某个派生函数或模型。
- Purpose-based：同一用户因不同任务目的可见范围不同。
- Explainability：权限过滤导致的信息缺失应能被审计解释，但不能泄露被隐藏事实。

建议采用 OPA/Rego 或 Cedar 风格的 policy-as-code，并把策略裁决嵌入 Ontology Runtime，而不是由应用自行实现。

### 6.6 Action Plane

Action Type 是系统闭环的核心。

示例：

```yaml
key: asset.revoke_access
displayName: Revoke Asset Access
targetType: Asset
input:
  person: Person
  reason: string
validation:
  - person has link accessedAsset target
  - actor has permission asset.access.revoke
approval:
  requiredWhen:
    - target.classification in ["confidential", "secret"]
executor:
  type: workflow
  steps:
    - simulate_iam_change
    - create_approval_task
    - call_iam_api
    - verify_access_removed
compensation:
  - restore_previous_policy
audit:
  immutable: true
```

Action Plane 负责：

- 输入校验。
- 权限裁决。
- 影响预演。
- 人工审批。
- 幂等执行。
- 失败补偿。
- 状态追踪。
- 审计落账。
- 必要时回写源系统。

这样回写就不再是低层“写适配器”问题，而是业务动作的执行结果。

### 6.7 Inference 与 Derived Facts

推理能力应渐进建设：

1. **Derived Property**
   - 例如 `canAccess`、`riskScore`、`isDormantAccount`。

2. **Materialized Rule**
   - 数据变更后异步生成新事实或告警。

3. **Explanation Chain**
   - 每个推理结论能显示依赖事实、规则版本和时间。

4. **Advanced Reasoning**
   - 后续再引入复杂规则引擎、图算法、路径证明和 AI 辅助推理。

不建议第一阶段就引入完整 Drools/Prolog。优先做小而可解释的规则函数。

### 6.8 Audit、Lineage 与 Bitemporal

企业级本体系统必须同时保留两条时间线：

- `valid_time`：事实在业务世界中何时有效。
- `system_time`：系统何时知道或记录该事实。

所有对象变更、映射变更、权限决策、动作执行、推理结果都必须进入不可篡改审计日志。

## 7. 数据回写的修订

原方案把回写单独列出是正确的，但位置和抽象层级需要调整。

修订后：

- 回写不是 Data Layer 的普通组件。
- 回写是 Action Plane 的一种执行结果。
- 只有被建模为 Action Type、通过 Policy Engine、通过审批/仿真/幂等校验的变更，才允许写入源系统。

回写模式保留四种：

| 模式 | 使用场景 | 约束 |
|---|---|---|
| Direct Write | 内部低风险系统 | 必须有幂等键和乐观锁 |
| Approval-Gated | 敏感字段、监管系统 | 必须有审批链和影响预演 |
| Event-Driven | 松耦合下游系统 | 下游自行消费，平台只保证事件语义 |
| Batch Export | 老旧系统或批量同步 | 必须有对账和回滚策略 |

回写前必须完成：

1. 目标对象和源记录解析。
2. 权限裁决。
3. 字段映射。
4. 当前源状态读取。
5. 冲突检测。
6. 影响预演。
7. 幂等键生成。
8. 审计记录预写。

## 8. 技术选型 V2

### 8.1 MVP 技术栈

| 层级 | 建议选型 | 原因 |
|---|---|---|
| 后端 API | FastAPI / Python 或 NestJS / TypeScript | 快速迭代，类型约束较好 |
| 主存储 | PostgreSQL | 先承载元模型、对象快照、事件、权限、任务 |
| 图能力 | PostgreSQL recursive query + pgvector/AGE 可选，或 Neo4j Community | MVP 先验证语义，不急于分布式图库 |
| 搜索 | OpenSearch / Elasticsearch | 对象搜索、全文检索 |
| 消息 | Kafka 或 Redpanda；MVP 可用 PostgreSQL outbox | 避免过早重型化 |
| 缓存 | Redis | 会话、热点对象、权限决策缓存 |
| 对象存储 | MinIO/S3 | 原始文件、附件、导入快照 |
| 权限 | OPA/Rego 或 Cedar 风格自研裁决层 | 策略代码化，便于审计 |
| 前端 | React + TypeScript + Cytoscape.js | 对象页、工作流页、图探索 |
| 可观测 | OpenTelemetry + Prometheus + Grafana | 从第一天追踪关键链路 |

### 8.2 扩展到大规模后的选型

当满足以下条件时，再引入 JanusGraph/TigerGraph/Neptune 等分布式图库：

- 单机或主从图库无法满足关系遍历延迟。
- 对象/关系规模达到十亿级且图查询是核心负载。
- 已有明确分区键、冷热数据策略和查询模式。
- 团队具备图库运维能力。

否则过早使用 JanusGraph + Cassandra 会把复杂度前置。

### 8.3 不建议项

- 不建议把 Gremlin/Cypher 作为主要外部 API。
- 不建议第一阶段引入完整 Drools/Prolog。
- 不建议在没有权限模型前做数据回写。
- 不建议先做通用图浏览器，再寻找业务场景。
- 不建议把所有属性都建成边。

## 9. 分阶段路线 V2

### Phase 0：选择首个领域闭环（2-3 周）

目标：选择一个足够真实、足够窄的业务领域，例如企业安全访问治理、供应链风险、客户主数据或合同履约。

交付：

- 3-5 个核心 ObjectType。
- 2-3 个真实数据源。
- 1 个关键 Action Type。
- 1 个必须受权限保护的敏感字段。
- 1 个可验证业务结果。

成功标准：

- 能证明本体不是抽象建模练习，而能驱动业务行动。

### Phase 1：Ontology Runtime 内核（6-8 周）

目标：实现本体定义、对象实例、基础 API、权限裁决和审计。

交付：

- Ontology Registry。
- ObjectType / PropertyType / LinkType / ActionType 元模型。
- Object API、Search API、基础 Graph API。
- Policy Engine 最小版。
- Audit Log 和 Outbox。
- 简单对象页。

成功标准：

- 能定义本体、导入对象、查询对象、看见关系、执行权限过滤、记录审计。

### Phase 2：数据映射与实体解析（8-10 周）

目标：从真实数据源生成可信对象。

交付：

- Source Registry。
- JDBC/CSV/REST 三类连接器。
- Mapping DSL。
- 数据质量规则。
- 确定性实体解析。
- 候选合并审核界面。
- Provenance 展示。

成功标准：

- 3 个真实数据源能稳定映射为统一对象，且每个属性能解释来源。

### Phase 3：Action Plane 与受控回写（8-10 周）

目标：让用户能在本体对象上执行受控动作。

交付：

- Action Type 定义。
- Action API。
- 输入校验、权限校验、审批路由。
- 幂等执行记录。
- 一个源系统回写适配器。
- 影响预演和执行状态页。

成功标准：

- 至少 1 个真实业务动作可从对象页触发，经审批后写回源系统，并完整审计。

### Phase 4：派生属性、规则与告警（6-8 周）

目标：让系统从对象网络中生成可解释洞察。

交付：

- Derived Property。
- Rule Function。
- 物化策略。
- 解释链。
- 规则命中告警。

成功标准：

- 用户能看到一个风险/资格/状态类结论，并追溯其来源事实和规则版本。

### Phase 5：应用工作台（8-12 周）

目标：形成面向业务用户的 operational workspace。

交付：

- 对象列表、对象详情、关系视图。
- 调查工作台。
- 告警队列。
- 协作注释。
- 报告导出。
- Action Console。

成功标准：

- 非技术用户不写 SQL/Gremlin，也能完成调查、判断和行动。

### Phase 6：平台化与规模化（持续）

目标：从单领域走向多领域平台。

交付：

- 多租户。
- 本体包市场。
- Schema migration。
- 高级实体解析。
- 大规模图库或图投影。
- 联邦部署。
- 灾备。
- 合规认证。

## 10. 推荐首个 MVP 场景：企业访问风险治理

该场景适合验证 Palantir 式本体系统，因为它天然包含人、组织、资产、权限、事件、风险、行动和审计。

### 10.1 初始对象类型

| ObjectType | 核心属性 | 核心关系 |
|---|---|---|
| Person | name、email、status、department | worksFor、hasRole、accessedAsset |
| Organization | name、type、owner | ownsAsset、containsPerson |
| Asset | name、system、classification、owner | ownedBy、requiresRole |
| AccessGrant | grantType、status、createdAt、expiresAt | grantedTo、grantsAccessTo |
| AccessEvent | timestamp、action、result、ip | actor、targetAsset |
| RiskFinding | severity、status、reason | aboutPerson、aboutAsset |

### 10.2 初始 Action Type

- `revoke_access`：撤销某人对某资产的访问。
- `request_access_review`：发起访问复核。
- `mark_false_positive`：标记风险误报。
- `merge_person_identity`：合并同一人的多源身份。

### 10.3 初始派生属性

- `Person.riskScore`
- `Asset.excessiveAccessCount`
- `AccessGrant.isStale`
- `Person.canAccess(asset)`

### 10.4 验证闭环

```text
IAM / HR / Asset Inventory / Audit Logs
  -> Mapping
  -> Entity Resolution
  -> Ontology Objects
  -> Derived Risk
  -> User Investigation
  -> revoke_access Action
  -> Approval
  -> IAM Write-back
  -> Audit + Verification
```

这条链路能验证本体系统最重要的能力：统一语义、关系调查、权限控制、派生洞察、受控行动和源系统闭环。

## 11. 关键设计决策

### 11.1 为什么不从 RDF/OWL 开始？

RDF/OWL 适合表达开放世界知识和形式语义，但企业操作系统需要稳定对象 API、权限裁决、行动模型、界面生成和低延迟查询。建议吸收 RDF/OWL 的类型、关系和约束思想，但采用自定义工业元模型。

### 11.2 为什么不一开始使用分布式图库？

分布式图库解决的是规模问题，不解决本体是否正确、对象是否可信、权限是否完备、行动是否闭环的问题。MVP 阶段优先验证语义和业务闭环，后续根据查询模式引入图库投影或分布式图库。

### 11.3 为什么 Action Type 是核心？

没有 Action Type，系统只是帮助人看数据；有了 Action Type，系统才能成为业务操作层。Action Type 把权限、校验、审批、执行、补偿和审计组织起来，是从“洞察”到“行动”的桥。

### 11.4 为什么安全必须前置？

本体系统会把多源数据联结起来，天然提高数据敏感度。如果权限后补，查询、缓存、推理、搜索索引、回写和 UI 都可能泄露信息。安全模型必须和本体模型一起设计。

## 12. 风险与缓解

| 风险 | 缓解 |
|---|---|
| 本体建模无限膨胀 | 以首个领域闭环限制范围，每个 ObjectType 必须服务一个业务动作或查询 |
| 平台过早重型化 | MVP 使用 PostgreSQL + Search + Outbox，图库作为投影能力逐步引入 |
| 权限复杂导致性能下降 | 策略预编译、权限决策缓存、查询计划注入、属性级裁剪 |
| 实体解析误合并 | 引入置信度、候选关系、人工审核、可回滚 merge |
| 推理结论不可信 | 所有派生事实必须有解释链、规则版本和来源事实 |
| 回写污染源系统 | 所有写入通过 Action Type、审批、仿真、幂等和对账 |
| 本体版本破坏应用 | Schema compatibility check、migration、灰度发布、影响分析 |
| 用户只看到复杂图谱 | 以对象页和工作流为主，图探索作为高级视图 |

## 13. 最终架构立场

原方案可以作为“宏观组件清单”，但不能直接作为实施蓝图。修订后的方向是：

1. 以 Ontology Runtime 为核心，而不是以图库为核心。
2. 以业务对象和动作组织系统，而不是以节点和边组织系统。
3. 从第一天内建权限、审计、溯源和版本治理。
4. 用一个窄领域先跑通读、看、判、做、写的闭环。
5. 规模化技术在业务闭环被验证后再引入。

一句话总结：

**先建立可执行的业务语义层，再让数据、AI、应用和行动都围绕它运转。**
