# 基于 Palantir Ontology 思想的企业级系统架构方案 V3

> 目标不是复制 Palantir 的专有实现，而是复刻其核心架构思想：以本体作为企业运行的语义层，把数据、权限、推理、工作流、行动、AI 与审计统一到同一个**可执行**模型中。
>
> 本 V3 在 V2 的基础上做元层面再修订。V2 已经把架构重心从"图库/数据平台"正确地拨向了"本体运行时 + 行动闭环 + 治理横切"。V3 不推翻这个方向，而是补齐 V2 仍然缺失的四块关键骨架：**统一的查询/变更编程模型（ObjectSet / Edit）**、**AI Agent 作为一等公民的语义与工具层**、**安全模型的深层机制（强制标记 × 自主授权、安全高水位传播、谓词下推）**、以及**数据底座的双轨回填与分支化版本治理**。

---

## 0. V3 审阅结论：对 V2 的元层面评价

### 0.1 V2 做对了什么（应予保留）

V2 是一份高质量的架构修订，它的几个判断是正确且关键的，V3 全部继承：

1. **本体是运行时，不是元数据。** 本体必须直接驱动 API、权限、UI、动作、审计与回写，而不是停在"建模文档"层面。这是把系统和普通知识图谱/数据中台区分开的根本判断。
2. **对象优先，图只是能力之一。** 对外暴露 Object API，Graph 是关系分析视角而非唯一编程模型。这避免了系统退化成"通用图浏览器"。
3. **Action Type 是闭环核心。** 把回写从"低层写适配器"提升为"受控业务动作的执行结果"，是从"看见"到"行动"的桥。
4. **安全横切、从第一天内建。** 把权限从 Phase 5 提到 Phase 0，是企业级本体系统的生命线。
5. **先窄域闭环，再通用平台；技术延后重型化。** MVP 用 PostgreSQL + Search + Outbox 验证语义，图库作为投影能力按需引入。这套节奏判断是成熟的。
6. **双时间线（valid_time / system_time）与解释链。** 所有派生事实必须可追溯到来源、规则、时间和权限过滤。

这些判断本身已经达到了"懂 Palantir"的水准，V3 不做改动。

### 0.2 V2 仍然缺失的四块骨架（V3 的主要增量）

但站在更贴近 Foundry/Gotham 真实工程的视角，V2 仍有四处结构性空缺。它们不是细节，而是会决定系统"像不像 Palantir、能不能长大"的承重墙：

| 缺口 | V2 现状 | 为什么是承重墙 | V3 的补法 |
|---|---|---|---|
| **统一编程模型缺位** | 把 Object Query / Graph Traversal / Search / Function 并列成四种独立能力 | Palantir 真正优雅之处是用一个 **ObjectSet** 抽象统一了筛选、遍历、搜索、聚合、并喂给函数和动作；缺它会导致 API 碎片化、权限要在每条路径上重复实现 | 第 3 章引入 ObjectSet 为一等编程原语；变更侧引入 **Edit** 为原子单位，确立 Action → Function → Edits → Apply 链 |
| **AI/Agent 仅是装饰** | 应用层只列了一句 "AI Copilot" | 2026 年本体最大的差异化价值就是做 **LLM Agent 的类型化、权限化、可审计的工具与上下文底座**（AIP 式）。本体让 Agent 的每一次取数和每一个动作都受策略裁决并留痕 | 第 6 章把 AI 提升为独立平面：Objects=可检索上下文、Functions/Actions=工具、ObjectSet=Agent 的工作内存、全程权限+审计 |
| **安全只到概念层** | 提了 ABAC/ReBAC、OPA/Cedar、classification | 真正难的是 **强制标记（markings，只能收窄）与自主授权（grants）的交集**、**派生属性的"安全高水位"传播**、**把权限谓词下推进搜索/图索引**。缺这些，派生事实和联结查询会成为最大泄密面 | 第 5 章给出 markings × discretionary 双层模型、高水位传播规则、查询期谓词下推与物化 ACL |
| **数据底座单薄且不可分支** | 把 mapping 画成一条线性管道 | 缺少 **管线回填属性 vs 动作回填属性的双轨与冲突优先级**、**CQRS 单写多投影**、以及 **本体+管线一起分支开发/灰度合并** 的能力 | 第 4 章给出属性来源三态与精度规则、CQRS 投影模型、分支化（dev/staging/prod branch）开发与影响分析 |

### 0.3 V2 还有三处分寸需要微调（非结构性）

1. **元模型里缺 `EditType` / `ObjectSet` / `AgentTool` 三个一等概念。** V2 的元模型表（5.1）很好，但停在 ObjectType/ActionType 层，没有把"变更"和"集合"显式建模。
2. **"Function 与 Action 的关系"没有讲清。** V2 把 FunctionType 和 ActionType 并列，但没说清两者的依赖：**Action 的业务逻辑应由 Function 计算产出一组 Edits，平台负责事务化地应用它们**。这是 Palantir 把"校验/仿真/补偿"做干净的关键。
3. **Provenance 与 Security 的耦合没点破。** 当一个派生属性由多个不同密级的源计算而来时，它的密级不是"自己定"，而是继承来源的**最严交集（高水位）**。这件事必须在元模型里强制，否则推理就是合规黑洞。

下面是 V3 的完整修订。结构沿用 V2，便于对照；带 🆕 的小节为 V3 新增，带 ✏️ 的为 V3 重写。

---

## 1. 核心判断（沿用 V2 并强化）

本系统应被定义为：

> 一个以 **Ontology Runtime** 为核心的企业操作语义平台。它把多源数据映射为业务对象，把业务对象暴露为可权限控制、可查询、可组合、可行动、可审计、可演化的运行时模型，并以该模型同时驱动**人用的应用**、**AI Agent**、**工作流**和**源系统回写**。

V3 在 V2 的对照表基础上增加两列维度（AI 接口、编程原语），以凸显增量：

| 维度 | 普通知识图谱 | 数据中台 | V3 Ontology Platform |
|---|---|---|---|
| 核心对象 | 节点和边 | 表、指标、数据集 | 业务对象、关系、动作、函数、策略、**变更(Edit)** |
| 主要用户 | 分析师 | 数据工程师 | 业务用户、运营、分析师、**系统与 AI Agent** |
| 核心能力 | 关系发现 | 数据集成与治理 | 语义对象上的查询、决策、行动与**自动化** |
| **编程原语** 🆕 | 三元组/Gremlin | SQL/DataFrame | **ObjectSet（可组合、带权限的对象集合）** |
| 权限模型 | 节点/边权限 | 表/行/列权限 | 对象/属性/关系/动作/目的 + **强制标记×自主授权交集** |
| 写入路径 | 通常没有 | 数据管道 | **Action → Function → Edits**（受审批/仿真/幂等） |
| **AI 接口** 🆕 | 无 | 文本到 SQL | **类型化工具 + 权限化上下文 + 全程审计的 Agent 底座** |
| 应用形态 | 图浏览器 | 报表/接口 | 对象驱动应用、operational workflow、**Agent 自动化** |

---

## 2. 目标架构（V3 重画）✏️

V3 在 V2 四层架构（应用 / Runtime / 模型·动作·治理 / 数据映射 / 存储）之上，**新增一个横贯的 AI/Automation 平面**，并把 ObjectSet/Edit 标到 Runtime 的核心位置。

```text
┌──────────────────────────────────────────────────────────────────────────┐
│                          应用与工作流层                                   │
│  Object Pages  Workspaces  Graph Investigation  Alerts  Reports           │
│  Collaboration  Admin Console  Action Console                             │
└───────────────────────────────▲────────────────────────────┬──────────────┘
                                │                            │
┌───────────────────────────────┴──────────┐   ┌─────────────┴──────────────┐
│              Ontology Runtime              │   │   AI / Automation Plane 🆕 │
│  ObjectSet API ── 统一查询/遍历/搜索/聚合  │◀─▶│  Tool Registry (Actions/   │
│  Object API  Action API  Function API      │   │    Functions as tools)     │
│  Edit Engine  Policy Enforcement           │   │  Retrieval over ObjectSet  │
│  Explanation  Audit  Subscription/Event    │   │  Agent Orchestration       │
│                                            │   │  Eval / Guardrail / Trace  │
└──────▲──────────────────▲──────────────▲───┘   └────────────────────────────┘
       │                  │              │
┌──────┴───────┐ ┌────────┴──────┐ ┌─────┴────────┐
│ Ontology     │ │ Action Plane  │ │ Governance   │
│ Model        │ │ ActionType    │ │ Policy-as-   │
│ ObjectType   │ │ EditType 🆕   │ │   Code       │
│ LinkType     │ │ Validation    │ │ Markings ×   │
│ Property /   │ │ Simulation    │ │   Grants 🆕  │
│ Derived      │ │ Approval/Saga │ │ Classifi-    │
│ Function     │ │ Compensation  │ │   cation     │
│ Interface    │ │ → Edits       │ │ Lineage      │
│ SchemaVer/Pkg│ │               │ │ Audit        │
└──────▲───────┘ └───────▲───────┘ └──────▲───────┘
       │                 │                │
┌──────┴─────────────────┴────────────────┴────────────────────────────────┐
│                          数据与映射平面                                   │
│  Source Registry  Connectors  Mapping DSL  Entity Resolution              │
│  Data Quality  Provenance  Bitemporal Change Log  Materialization         │
│  ── 双轨：Pipeline-backed ┆ Action-backed ── 分支：dev│staging│prod 🆕    │
└──────▲──────────────────────▲──────────────────────▲──────────────────────┘
       │                      │                      │
┌──────┴───────────┐ ┌────────┴──────────┐ ┌─────────┴────────┐
│ Operational Store │ │ Read Projections  │ │ Object Storage   │
│ (System of Record)│ │ (CQRS) 🆕         │ │ Files / Raw      │
│ PostgreSQL        │ │ Search: OpenSearch│ │ Artifacts        │
│ Event Store       │ │ Graph: AGE/Neo4j  │ │ MinIO / S3       │
│ Redis Cache       │ │ Vector: pgvector  │ │                  │
└───────────────────┘ └───────────────────┘ └──────────────────┘
```

### 2.1 架构原则（V2 六条 + V3 三条）

V2 原六条全部保留：本体是运行时；对象优先图为其一；安全横切第一天内建；行动必走 Action Type；所有事实可解释；先单域闭环再通用平台。

V3 新增三条：

7. **集合优先于单体（ObjectSet first）。** 🆕 对外编程模型的中心是"可组合、带权限、可懒求值的对象集合"，而不是一次查一个对象或一条边。筛选、搜索、邻域展开、聚合、喂给函数/动作，都是对 ObjectSet 的操作。
8. **一切变更都是 Edit。** 🆕 任何对本体事实的改变（无论是用户编辑、动作执行还是回写）最终都表达为一组**类型化、可校验、可审计、可补偿**的 Edit，由 Edit Engine 事务化应用。Action 是 Edit 的受控生产者。
9. **本体是 AI 的合约面。** 🆕 AI Agent 不直接碰数据库或源系统，只通过本体的 ObjectSet（读）与 Action（写）交互。这样 Agent 的能力边界 = 本体的权限边界，Agent 的每一步都自动落入同一套审计。

---

## 3. ObjectSet 与 Edit：被 V2 遗漏的统一编程模型 🆕

V2 把查询能力拆成了五种并列能力（Object Query / Graph Traversal / Search / Function Query / Subscription）。这在工程上会带来三个隐患：每种路径要各自实现一遍权限裁决；它们之间无法组合（搜出来的对象不能直接喂给图遍历再喂给聚合）；动作和函数的"输入"没有统一类型。Palantir 的解法是一个抽象——**ObjectSet**——把读侧统一；以及一个抽象——**Edit**——把写侧统一。

### 3.1 ObjectSet：读侧的中心原语

**定义：** ObjectSet 是一个**懒求值、可组合、自带权限裁剪**的对象集合。它不是查询结果，而是一个"对象集合的描述"，可以反复变换、最后才物化。

ObjectSet 上的基本算子：

| 算子 | 语义 | 例子 |
|---|---|---|
| `baseObjectSet(type)` | 某类型的全集（已按权限收窄） | 所有 `Person` |
| `filter(predicate)` | 按属性/派生属性谓词过滤 | `Person.status == "active"` |
| `search(query)` | 全文/向量召回并入集 | 搜 "高风险 离职" |
| `searchAround(linkType)` | 沿关系展开到邻域（图遍历） | 从 `Person` →`accessedAsset`→ `Asset` |
| `union / intersect / subtract` | 集合代数组合 | 高风险人 ∩ 能访问机密资产的人 |
| `pivotTo(type)` | 跨关系跳到另一类型集合 | 从一组 `Asset` 跳到其 `owner` 的 `Person` 集 |
| `aggregate(metric, groupBy)` | 在集合上做聚合 | 按部门统计 `riskScore` 均值 |
| `withProperties(...)` | 选择/计算要物化的属性 | 只取 name、riskScore |

关键性质：

1. **组合性。** 搜索的输出是 ObjectSet，遍历的输出也是 ObjectSet，因此 `search(...).searchAround(...).filter(...).aggregate(...)` 可以一气呵成。V2 那五种能力在这里成为同一个管道上的算子，而不是五个 API。
2. **权限内生。** 权限裁剪是 ObjectSet 求值的一部分，不是应用层补丁。无论从哪个算子进入，结果都只含调用者有权看到的对象和属性（见第 5 章谓词下推）。
3. **它是函数与动作的统一输入类型。** Function 和 Action 的输入签名就是 `ObjectSet<T>` 或单对象，于是"先调查、圈出一批对象、对这批对象批量执行动作"成为自然操作——这正是 operational workflow 的核心手势。
4. **可命名、可订阅。** 一个 ObjectSet 定义可以被保存（"我的高风险人群"）、被权限共享、被订阅（集合成员变化时告警）。V2 的 Subscription 能力在这里统一成"对某个 ObjectSet 的 Live 订阅"。

> **架构建议：** 对外把 ObjectSet API 作为主接口；Object/Graph/Search/Function 退化为 ObjectSet 上的算子或便捷封装。底层引擎仍可按算子下推到 PostgreSQL 递归查询、AGE/Neo4j、OpenSearch、pgvector，但这是**实现细节**，不暴露给应用。这与 V2 "不要把 Gremlin/Cypher 当主 API" 的判断一致，且更进一步给出了正面替代品。

### 3.2 Edit：写侧的原子单位

V2 的 Action Plane 很好，但它直接从 Action 跳到了"回写源系统"，中间缺了一个被 Palantir 反复使用的抽象：**Edit（本体编辑）**。

**定义：** Edit 是对本体事实的一次**类型化的最小变更声明**，例如：

- `CreateObject(type, properties)`
- `ModifyProperty(rid, property, oldValue, newValue)`
- `CreateLink(fromRid, linkType, toRid)` / `DeleteLink(...)`
- `DeleteObject(rid)`

为什么必须把 Edit 显式建模为一等概念：

1. **Action 的逻辑 = 一个纯函数产出一组 Edits。** Action 不直接 UPDATE 数据库，而是：执行其绑定的 Function，函数读 ObjectSet、做业务计算、**返回一组 Edits**；平台再统一对这组 Edits 做校验、权限裁决、仿真、审批、事务化应用、审计。这把"业务逻辑"和"持久化/合规机制"彻底解耦。
2. **仿真（dry-run）几乎免费。** 因为 Edits 是声明式的，"影响预演"就是"计算 Edits 但不应用"，再把这组 Edits 投影到当前对象图上展示差异。V2 把 simulation 列为 Action 的一个步骤，但只有在有了 Edit 抽象后，仿真才能做到通用且无副作用。
3. **补偿（compensation）是 Edits 的逆。** Saga 回滚不需要写一堆手工逆操作，而是对已应用 Edits 生成逆 Edits。
4. **审计是 Edits 的日志。** 不可篡改审计日志的最小记录单位就是 Edit + 谁 + 何时 + 经哪个 Action + 经哪条策略裁决。这天然支持对象级"时间旅行"（重放 Edits 到任意 system_time）。
5. **回写是 Edits 的下游投影。** 见第 6.3。源系统回写不是另写一套，而是把已确认的 Edits 通过 writeback 适配器投影出去。

### 3.3 Action → Function → Edits → Apply 的标准链路 ✏️

V3 把 V2 的 Action Plane 重写为一条清晰的责任链：

```text
ActionType.invoke(actor, input: ObjectSet/params, purpose)
  │
  1. 输入绑定与 Schema 校验
  2. Policy 裁决（actor 能否对这批对象执行此动作 + 目的）
  3. 执行 Action Logic = Function(input) → 返回 List<Edit>
  4. 对 Edits 做业务校验（validation 规则，可再读 ObjectSet）
  5. Simulation：把 Edits 投影到当前图，产出影响预览（不落库）
  6. Approval：若命中审批条件（如目标 classification ∈ {confidential,secret}），进审批队列
  7. Apply：Edit Engine 事务化应用 Edits 到 System of Record（带幂等键、乐观锁）
  8. Audit：Edits + 裁决 + 审批 + 仿真结果预写并封存（immutable）
  9. Project：异步把变更投影到 读模型（搜索/图/向量）与（如需）writeback 适配器
  10. Notify：触发订阅 / 告警 / Agent 回调
```

对照 V2 的 `asset.revoke_access` YAML，V3 只需把 `executor.steps` 的语义明确为"Function 产出 Edits + 外部副作用步骤"，其余审批/补偿/审计机制全部由 Edit Engine 通用提供，ActionType 定义因此更薄、更声明式。

### 3.4 对元模型表（V2 5.1）的补充 ✏️

在 V2 元模型基础上新增/修订三项：

| 元模型 | 含义 | 关键字段 |
|---|---|---|
| `EditType` 🆕 | 变更的类型化声明单位 | op(create/modify/link/delete)、target、payload、idempotencyKey |
| `ObjectSetDef` 🆕 | 可命名/共享/订阅的对象集合定义 | baseType、pipeline(算子链)、owner、policyScope |
| `FunctionType` ✏️ | 可调用业务函数；**Action 逻辑亦由此承载** | input(ObjectSet/params)、output(value 或 **List\<Edit\>**)、executionMode、policy |
| `AgentToolBinding` 🆕 | 把 Function/Action 暴露为 AI 工具 | boundTo、descriptionForLLM、inputSchema、riskTier、autonomyPolicy |

---

## 4. 数据底座：双轨回填、CQRS 与分支化版本治理 ✏️🆕

V2 把数据接入画成一条线性管道（Source → Landing → Mapping → DQ → ER → Materialization → Event Log），这条链路本身没错，但它隐含了一个会在生产中爆炸的简化：**它假设对象属性只有一个来源——数据管线。** 真实的本体系统里，同一个对象的属性可能有三种来源，而且它们会冲突。

### 4.1 属性来源三态与优先级规则 🆕

每个 PropertyType 必须声明其 **writeMode**，这是 V2 元模型缺的关键字段：

| writeMode | 含义 | 系统记录方(System of Record) | 典型例子 |
|---|---|---|---|
| `pipeline-backed` | 由数据管线从源系统映射而来，只读 | **源系统** | `Person.name`（来自 HR） |
| `action-backed` | 由本体内 Action 产生的 Edit 写入，本体自持 | **本体** | `RiskFinding.status`（分析师在平台里改） |
| `derived` | 由 DerivedProperty 表达式/函数实时或物化计算 | 无（函数即真相） | `Person.riskScore` |

**冲突与优先级（必须在引擎层强制，不能靠约定）：**

- 同一属性**不允许**既是 `pipeline-backed` 又是 `action-backed`——否则下一次管线刷新会静默覆盖用户的编辑。建模时这是硬约束。
- 如果业务确实需要"源系统提供初值、平台可覆盖"，必须显式建成**两个属性 + 一个 derived 的 coalesce**：`name_source`(pipeline) 与 `name_override`(action)，对外 `name = coalesce(override, source)`，并在 UI 标注"已被人工覆盖"。这把覆盖关系变得可见、可审计、可回滚。
- `derived` 属性永远不可被 Action 直接写——要改只能改它依赖的事实或规则版本。

> 这一条看似细节，却是 V2 → V3 最重要的工程修正之一：**没有 writeMode 与优先级规则，"管线刷新覆盖人工编辑"会成为最高频的生产事故和信任崩塌点。**

### 4.2 CQRS：单写多投影 🆕

V2 提到了 "Projection" 但没点破其架构含义。V3 明确采用 **CQRS（命令查询职责分离）**：

- **写模型 = System of Record。** PostgreSQL 里的对象快照 + Edit 事件日志（event-sourced）。所有 Edit 在这里事务化落地，这是唯一真相源。
- **读模型 = 多个为查询优化的投影。** 由 Edit 事件异步驱动，重建出：
  - 搜索投影（OpenSearch）：全文/过滤/排序；
  - 图投影（PostgreSQL AGE 或 Neo4j）：邻域遍历、路径；
  - 向量投影（pgvector）：语义检索，供 AI 召回；
  - 物化派生（materialized view）：高频 derived property 的预计算。
- **一致性策略：** 读模型最终一致。ObjectSet 求值默认走读投影；但 Action 的 validation/simulation 这种强一致场景，直接读 System of Record。引擎要对应用标注"此结果可能有 X 秒投影延迟"。

这套结构让 V2 "图库作为投影逐步引入"的判断落到了实处：**图不是主存储，是一个可重建、可丢弃、可替换的读投影。** 当规模逼近十亿级、单机图投影扛不住时，把图投影换成 JanusGraph/Neptune 即可，写模型与业务逻辑零改动。

### 4.3 回写 = 已确认 Edits 的下游投影 ✏️

把 V2 第 7 章的回写重新定位：回写不是独立写适配器，也不只是 "Action Plane 的执行结果"，而是 **CQRS 投影的一个特殊目标——只不过目标是外部源系统而非内部读模型。**

```text
Action → Edits → Apply 到 System of Record（本体先成为事实）
                      │
                      └─(异步, 幂等, 带对账)→ Writeback 投影器 → 源系统
```

V2 的四种回写模式（Direct / Approval-Gated / Event-Driven / Batch Export）与八步前置检查全部保留且正确。V3 只把它们安放进 CQRS 投影框架，从而自动获得：幂等键来自 Edit、对账基于 Edit 日志重放、失败补偿是逆 Edit。

### 4.4 分支化开发与影响分析 🆕

V2 的 Ontology Registry 有版本/兼容性检查/migration，但缺了 Palantir 工程化的灵魂——**本体与其依赖的管线、函数、动作、应用，必须能在一个隔离分支上一起改、一起预览、一起灰度合并到生产。**

V3 引入分支模型：

- **Branch 维度：** `dev` / `staging` / `prod`（可多 feature branch）。本体定义、Mapping DSL、Function、ActionType 都是带分支的版本化制品。
- **隔离预览：** 在 dev 分支改 ObjectType（如新增属性、改基数），用样本数据物化出预览对象集，验证应用页面、动作、派生属性是否仍正确，**完全不触碰生产对象**。
- **影响分析（V2 已提，V3 强制前置）：** 合并前自动计算变更波及面——哪些 Mapping、DerivedProperty、ActionType、ObjectSetDef、应用页面、AI 工具会受影响，列出破坏性变更（删属性、改类型、收紧基数）。
- **灰度合并：** 破坏性 schema 变更走 expand-migrate-contract：先扩展（新旧并存）→ 迁移对象实例与物化视图 → 收缩（下线旧字段）。回滚 = 切回旧分支指针。

> 没有分支化，"本体一旦被应用和回写依赖，类型变更就是生产变更"（V2 自己的话）就只能靠停机和祈祷。分支化是让本体可以**持续演化而不停机**的前提。

---

## 5. 安全模型：从"概念正确"到"机制可落地" ✏️🆕

V2 把安全前置（极正确），给出了 `decision = f(subject, object, property, link, action, purpose, context, time)` 的全维裁决式，并建议用 OPA/Rego 或 Cedar。这套**接口**是对的，但它停在了"概念正确"。一个本体系统真正会出事的地方，是下面三个 V2 没展开的深层机制。

### 5.1 双层权限：强制标记（Mandatory）× 自主授权（Discretionary）🆕

把权限混成一个 ABAC 大锅会导致"看似有权限，其实泄密"。必须分成两层，**最终可见性 = 两层取交集（AND），任一层拒绝即拒绝：**

| 层 | 机制 | 谁能改 | 关键性质 |
|---|---|---|---|
| **强制标记 Markings** | 给每个对象/属性/事实打上密级与隔离标记（如 `classification:secret`、`compartment:project-x`、`region:eu`） | 只有数据所有者/安全管理员 | **只能收窄，永不放宽**；标记是事实的固有属性，跟着数据走（包括跟进派生与导出） |
| **自主授权 Grants** | 基于角色/关系/属性的授权（ReBAC/ABAC，Cedar/Rego 表达） | 资源 owner、管理员 | 决定"在标记允许的范围内，谁因什么角色/关系/目的可访问" |

> 直觉：Markings 是"这份数据本身有多敏感"（不可谈判）；Grants 是"在合规前提下，我授权谁来用"（可配置）。一个用户即便被 Grant 了某对象，只要他不持有该对象 Marking 要求的全部凭据（如未获 `project-x` compartment、不在 `eu` 区域），依然看不到。这正是防止"越权聚合"的根。

### 5.2 安全高水位：派生与联结的密级传播 🆕（V2 最大的合规盲点）

这是 V2 完全没提、但本体系统**最危险**的地方：当一个事实由多个来源计算/联结而来，它的密级是什么？

**规则：派生事实继承其所有输入的 Markings 的并集（最严交集 / high-water mark）。**

- `Person.riskScore` 若由 `iam.audit_log`(internal) 和 `hr.salary`(confidential) 共同算出，则 `riskScore` 自动是 `confidential`，**即使建模者没显式标它**。引擎必须在 DerivedProperty 求值时自动计算并附加来源 Markings 的高水位，写进结果的 security 标签。
- 同理，ObjectSet 的 `aggregate`、`pivotTo`、`searchAround` 跨越不同密级对象时，结果集的可见性按高水位裁剪——**否则用户能用聚合反推出他无权看到的明细。**
- Explanation Chain（V2 已有，很好）必须与此联动：当某结论因高水位被隐藏，向用户解释"存在一个你无权查看的依据"，但**绝不泄露被隐藏事实本身**（V2 已正确指出这一点，V3 把它落到高水位机制上）。

> 把这条写进元模型的硬约束：`DerivedProperty.classification = HIGH_WATER_MARK(dependencies)`，不允许人工调低。这是把"推理"从合规黑洞变成可治理能力的唯一办法。

### 5.3 谓词下推：让权限在查询期就生效，而非查完再过滤 🆕

V2 提到"策略预编译、权限决策缓存、属性级裁剪"，方向对，但缺了最关键的一招：**把权限谓词编译进底层查询/索引，而不是先查全量再在应用层过滤。**

后者（fetch-then-filter）有两个致命问题：分页/计数会错（你不知道被过滤掉多少）；以及性能随数据量线性恶化。正确做法：

- **搜索投影：** 给每个对象的索引文档预存一个 `visibleToTokens` 字段（其 Markings + 可访问该对象的角色/关系令牌集合）。查询时把当前用户的令牌集合作为强制 filter 注入 OpenSearch query。命中数、分页、聚合天然正确。
- **关系/SQL 投影：** 把 Policy Engine 的裁决结果编译成行级安全谓词（PostgreSQL RLS 或查询重写），下推到 WHERE。
- **物化 ACL：** 对 ReBAC 这种"沿关系推导可见性"的昂贵判断，异步预计算"主体→可见对象集"的物化关系，查询期只做一次 join。
- **决策缓存：** 对 `(subject, resourceClass, purpose)` 维度缓存裁决，TTL + 标记变更主动失效。

这套"权限即查询谓词"的设计，正是 ObjectSet（3.1）能保证"权限内生"的实现支撑——两章在此闭合。

### 5.4 目的绑定与审计（沿用 V2 并收口）

V2 的 purpose-based access 与不可篡改审计保留。V3 补一句机制：**purpose 不是日志字段，而是裁决输入**——同一用户以"安全调查"目的可见的范围，与以"绩效分析"目的不同；切换目的需重新裁决并在审计中标注。所有 Edit、Mapping 变更、权限决策、动作执行、推理结果、**以及每一次 AI Agent 的取数与动作**（见第 6 章）统一进同一条不可篡改审计流。

---

## 6. AI / Automation 平面：本体作为 Agent 的语义底座 🆕（V3 的核心差异化）

V2 只在应用层列了一句 "AI Copilot"。在 2026 年，这是最严重的低估。本体真正不可替代的现代价值，是它恰好提供了 LLM Agent 最缺的四样东西：**类型化的世界模型、受权限约束的工具、可审计的行动、以及天然的事实接地（grounding）。** 一个没有本体的 Agent 直接连数据库和 API，等于把一个不可预测的执行者放进没有护栏的生产系统；本体把 Agent 的能力边界收敛到"本体允许的读与写"。

### 6.1 核心命题：Agent 的能力边界 = 本体的权限边界

把第 2.1 的原则 9 展开成可落地的设计：Agent **不**直接访问 SQL、源系统或外部 API；它只有两类动作——

- **读：** 构造/求值 ObjectSet（第 3.1）。Agent 看到的世界 = 调用它的那个用户（或服务身份）有权看到的对象与属性，谓词下推与高水位（第 5 章）自动生效。Agent 无法"越权检索"，因为它和人走同一条受裁决的读路径。
- **写：** 调用 Action（第 3.3）。Agent 产生的任何改变都经过同样的校验、仿真、审批、幂等、补偿、审计。一个 `revoke_access` 由 AI 发起还是由人发起，在 Action Plane 看来无差别。

> 这一条把"AI 安全"从一个独立难题，降维成"本体权限与动作治理"这个我们本来就要解决的问题。**本体是 AI 的安全内核，而不是 AI 的一个外挂功能。**

### 6.2 四种能力，全部建在已有抽象之上

| AI 能力 | 复用的本体抽象 | 说明 |
|---|---|---|
| **检索接地（RAG over Ontology）** | ObjectSet + 向量投影(4.2) | 不是对文档块做 RAG，而是对**类型化对象**做语义+结构混合检索：先向量召回，再用 `filter/searchAround` 做结构精化，喂给 LLM 的是带 schema、带来源、带密级的对象，而非裸文本。幻觉率显著低于纯文档 RAG。 |
| **工具调用（Tools）** | `AgentToolBinding`(3.4) 暴露 Function/Action | 每个 Function/Action 自动成为一个**类型化工具**：inputSchema 即工具参数 schema，权限即调用前置，审批即高风险工具的人类确认点。LLM 拿到的是一份受治理的工具清单。 |
| **工作内存 / 调查** | 具名 ObjectSet(3.1) | Agent 在多步推理中把中间结果存为 ObjectSet（"嫌疑人群"、"异常资产"），可被人接管、审阅、共享——人机在同一对象集合上协作。 |
| **自动化工作流** | Action + Subscription + 调度 | "当某 ObjectSet 出现新成员（如新 RiskFinding），触发 Agent 评估并（在自治策略允许时）执行 Action"——把 Copilot 升级为有边界的自动化。 |

### 6.3 自治分级与护栏（Autonomy Tiers）🆕

不是所有动作都该让 Agent 自动执行。在 `AgentToolBinding.autonomyPolicy` 上定义分级：

| Tier | 含义 | 适用 |
|---|---|---|
| **T0 只读** | Agent 只能读 ObjectSet、给建议，不产生任何 Edit | 调查辅助、问答、报告草拟 |
| **T1 拟稿** | Agent 生成 Edits/Action 调用，但**必须**进人工审批队列才执行 | 中风险动作（如发起访问复核） |
| **T2 限域自动** | 在显式白名单 ObjectSet + 低风险动作上自动执行，留全审计 | 高频低风险（如标记误报、补标签） |
| **T3 全自动** | 仅限明确、可逆、低危且经长期 T2 验证的闭环 | 谨慎授予，默认不开 |

护栏机制（全部复用已有能力，不另起炉灶）：

- **每一步可追溯。** Agent 的每次 ObjectSet 求值与 Action 调用进同一条不可篡改审计流（5.4），可回放"它看了什么、为什么这么决定、做了什么"。
- **仿真先行。** T1/T2 动作执行前先跑 Edit 仿真（3.2），把影响预览给人或写入审计。
- **高水位约束 AI 输出。** Agent 综合多源得出的结论，其密级按高水位（5.2）传播；AI 不能成为绕过分级的"洗密"通道。
- **离线评测（Eval）与回归。** 工具调用准确率、动作误触率、越权尝试（应被策略拦截）纳入持续评测，作为提升 Agent 自治等级的门槛。

### 6.4 与 Palantir AIP 的对应（便于对标，不照搬）

本平面对应 Palantir AIP 的设计直觉：把 LLM 放进本体里，让对象做上下文、函数与动作做工具、权限做护栏、审计做问责。V3 不复制其实现，但坚持同一条原则——**AI 在本体之内行动，而非在本体之旁行动。**

---

## 7. 其余子系统：沿用 V2 的部分（仅标注 V3 的微调）

V2 第 6 章的子系统设计大部分正确，V3 直接继承，只做点状收口：

- **6.1 Ontology Registry** — 继承。V3 在其上叠加第 6.4 的分支化与影响分析；Registry 管理的制品扩展到含 `EditType`、`ObjectSetDef`、`AgentToolBinding`。
- **6.2 Mapping 与数据接入** — 继承。补第 6.1 的 `writeMode` 字段与"管线不得覆盖 action-backed 属性"硬约束。
- **6.3 Entity Resolution** — 继承（三层匹配 + `same_as/possibly_same_as/conflicts_with/supersedes` 四态输出，设计很好）。V3 补一句：合并本身应表达为 `merge_identity` **Action**（产出 Edits、可仿真、可回滚、留审计），而不是管线里的隐式副作用——这样误合并的纠正就是一次逆 Edit。
- **6.4 Query Runtime** — **由第 3 章 ObjectSet 模型取代**。V2 的五种能力成为 ObjectSet 算子。
- **6.5 Policy Engine** — **由第 5 章深化**（双层权限 + 高水位 + 谓词下推）。
- **6.6 Action Plane** — **由第 3.2/3.3 深化**（Edit 抽象 + 标准链路）。
- **6.7 Inference / Derived Facts** — 继承其"渐进建设、先做小而可解释规则函数、不在一期上 Drools/Prolog"的判断。V3 补强制约束：派生属性密级走高水位（5.2）。
- **6.8 Audit / Lineage / Bitemporal** — 继承。V3 把审计的最小记录单位明确为 Edit（3.2），并纳入 AI Agent 的每一步（6.3）。

---

## 8. 技术选型 V3（在 V2 基础上的增量）✏️

V2 的 MVP 技术栈（FastAPI/NestJS + PostgreSQL + OpenSearch + Kafka/Outbox + Redis + MinIO + OPA/Cedar + React/Cytoscape + OTel）**整体保留且正确**。V3 只增补四项与新章节对应的选型：

| 层级 | V3 增补/调整 | 原因 |
|---|---|---|
| 读模型-向量 | **pgvector**（MVP）→ 专用向量库（规模化） | 支撑第 8.2 的本体级 RAG；MVP 阶段与 PG 同栈，零运维增量 |
| 图投影 | **PostgreSQL AGE** 或 Neo4j Community（MVP）→ 分布式图库（按 V2 8.2 条件触发） | 明确图是**可替换的读投影**（4.2），写模型不依赖它 |
| 权限执行 | OPA/Cedar **裁决** + **PostgreSQL RLS / 查询重写做谓词下推** | 裁决归裁决，执行靠下推（5.3），二者分工 |
| AI 编排 | 轻量 Agent 编排层（工具=AgentToolBinding）+ 离线 Eval 套件 | 第 6 章；MVP 可用单一编排框架，不引入重型 Agent 平台 |

**V3 的"不建议项"**（在 V2 五条基础上新增三条）：

- （V2）不把 Gremlin/Cypher 当主 API；不一期上 Drools/Prolog；无权限前不回写；不先做通用图浏览器；不把所有属性建成边。**全部保留。**
- 🆕 不要让 Action 直接 UPDATE 数据库——必须经 Edit Engine（否则仿真/补偿/审计无从通用化）。
- 🆕 不要做 fetch-then-filter 式权限——必须谓词下推（否则分页/计数错、性能崩）。
- 🆕 不要让 AI Agent 绕过本体直连源系统或数据库——必须经 ObjectSet/Action（否则审计与权限失效）。

---

## 9. 分阶段路线图 V3 ✏️

V2 的 Phase 0–6 节奏正确，V3 做两处关键插入，并把 AI 从"最后才考虑"提前为"贯穿始终的薄能力"：

| 阶段 | V2 | V3 调整 |
|---|---|---|
| **Phase 0** 选首个领域闭环（2–3 周） | 保留 | 不变。仍选企业访问风险治理为样板（第 10 章） |
| **Phase 1** Ontology Runtime 内核（6–8 周） | ObjectType/Property/Link/Action 元模型 + Object/Search/基础 Graph API + 最小 Policy + Audit/Outbox | ➕ **以 ObjectSet API 为主接口**；➕ **Edit Engine 最小版**（Action 经 Edit 落库）；Policy 最小版即落 **markings×grants 双层骨架** |
| **Phase 2** 数据映射与实体解析（8–10 周） | Source Registry + 三类连接器 + Mapping DSL + DQ + 确定性 ER + 候选审核 + Provenance | ➕ **属性 writeMode 与覆盖三态**（4.1）；➕ **CQRS 读投影**（搜索/图）从此建立 |
| **Phase 2.5** 🆕 安全机制硬化（与 P2 并行/紧随，2–3 周） | — | **高水位传播 + 谓词下推**落地。理由：派生与联结一旦上线，安全必须同时成熟，不能等 |
| **Phase 3** Action Plane 与受控回写（8–10 周） | Action 定义/API/校验/审批/幂等 + 1 个回写适配器 + 影响预演 | ➕ 以 **Action→Function→Edits** 标准链实现；回写作为 **Edits 下游投影**（4.3） |
| **Phase 4** 派生属性、规则与告警（6–8 周） | Derived Property/Rule Function/物化/解释链/告警 | ➕ 派生密级强制高水位；告警建为 **具名 ObjectSet 订阅** |
| **Phase 4.5** 🆕 AI 平面 MVP（4–6 周） | — | 把已有 Function/Action 暴露为 **AgentToolBinding**；本体级 RAG（向量投影召回）；**T0 只读 Copilot + T1 拟稿**。复用全部已建权限/审计，增量小、差异化大 |
| **Phase 5** 应用工作台（8–12 周） | 对象页/调查台/告警队列/协作/报告/Action Console | 保留。AI Copilot 作为工作台内嵌能力，而非独立产品 |
| **Phase 6** 平台化与规模化（持续） | 多租户/本体包市场/migration/高级 ER/大规模图库/联邦/灾备/合规 | ➕ **分支化开发与影响分析产品化**（4.4）；➕ AI 自治升至 T2/T3 的评测门槛 |

> 核心节奏判断不变：**先窄域闭环，先验证语义与信任，再规模化。** V3 只是确保"安全机制"和"AI 薄能力"不被推到最后才补——这两者补得越晚，返工面越大。

---

## 10. 推荐首个 MVP 场景：企业访问风险治理（沿用 V2，补 AI 闭环）✏️

V2 选的场景（人、组织、资产、权限、事件、风险、行动、审计天然齐备）非常合适，对象类型/动作/派生属性表全部保留。V3 仅把验证闭环升级为**人机协同闭环**，以同时检验第 6 章：

```text
IAM / HR / Asset Inventory / Audit Logs
  → Mapping (writeMode 标注)
  → Entity Resolution (merge_identity 作为 Action)
  → Ontology Objects (CQRS 投影：搜索/图/向量)
  → Derived Risk (密级走高水位)
  → ┌─ 人：在对象页/调查台用 ObjectSet 圈定高风险人群
     └─ AI：T0 Copilot 解读风险 + T1 拟出 revoke_access（谓词下推保证只看有权对象）
  → revoke_access Action → Function 产出 Edits → 仿真 → Approval
  → Apply 到本体(SoR) → Writeback 投影到 IAM
  → Audit + Verification（人与 AI 的每一步同流留痕）
```

这条链路一次性验证了本体系统全部承重能力：**统一语义（对象）、可组合调查（ObjectSet）、双层权限+高水位+谓词下推（安全）、可解释派生（推理）、受控行动（Action→Edits）、源系统闭环（回写投影）、以及 AI 在本体之内的受治理自动化。**

---

## 11. 关键设计决策（V2 四条 + V3 四条）

V2 的四个决策（不从 RDF/OWL 起步；不一开始用分布式图库；Action Type 为核心；安全必须前置）**全部正确，予以保留**。V3 补四条：

### 11.1 为什么需要 ObjectSet 作为中心抽象？
因为它一次性解决了三个问题：API 碎片化（五种查询统一为一条算子管道）、权限重复实现（裁剪内生于求值）、以及"调查→批量行动"的核心手势（集合是动作的天然输入）。没有它，系统会长成一堆互不组合的端点。

### 11.2 为什么一切变更都要经 Edit？
因为只有把变更声明式化，仿真（dry-run）、补偿（逆 Edit）、审计（Edit 日志）、时间旅行（重放）、回写（下游投影）才能**通用实现**，而不是为每个 Action 手写一遍。Edit 是让 Action Plane 从"能用"到"工业级"的关键抽象。

### 11.3 为什么 AI 必须建在本体之内？
因为本体恰好提供了 Agent 最缺的护栏：类型化世界模型（少幻觉）、权限化工具与上下文（Agent 能力边界=权限边界）、可审计行动（问责）。把 AI 建在本体之外，等于放弃这套现成的安全内核，再重新发明一套更差的。这是 2026 年本体平台**最大的差异化**，不能留到最后。

### 11.4 为什么安全要细化到高水位与谓词下推？
因为本体的价值来自"联结多源"，而联结恰恰是泄密风险的放大器。派生与聚合若不按高水位传播密级，就成了反推明细的后门；权限若不下推进查询，分页/计数会错且性能必崩。安全的**接口**（ABAC/目的/审计）V2 已对，但**机制**（双层、高水位、下推）不补，前置安全就只是口号。

---

## 12. 风险与缓解（V2 表 + V3 增补）

V2 风险表（建模膨胀 / 过早重型化 / 权限性能 / 误合并 / 推理不可信 / 回写污染 / 版本破坏 / 只见复杂图谱）全部保留有效。V3 增补四行：

| 风险 | 缓解 |
|---|---|
| 🆕 管线刷新覆盖人工编辑 | 属性 `writeMode` 硬约束 + coalesce 覆盖三态 + UI 标注（4.1） |
| 🆕 派生/聚合反推泄密 | 密级高水位强制传播 + ObjectSet 求值按高水位裁剪（5.2） |
| 🆕 权限拖垮大查询 | 谓词下推 + visibleToTokens 索引 + 物化 ACL + 决策缓存（5.3） |
| 🆕 AI Agent 越权或误动作 | 能力边界=本体权限边界 + 自治分级 T0–T3 + 仿真先行 + 全程审计 + 离线 Eval（第 6 章） |

---

## 13. 最终架构立场

V2 已经把方向校正到位，V3 在其上把四块承重墙补齐：

1. 以 **Ontology Runtime** 为核心（继承 V2），并以 **ObjectSet（读）/ Edit（写）** 作为统一编程原语。
2. 以**业务对象与动作**组织系统（继承 V2），动作经 **Action→Function→Edits** 落地。
3. 第一天内建权限、审计、溯源、版本（继承 V2），并把安全**机制**做实到**双层权限、安全高水位、谓词下推**。
4. 用一个窄领域跑通**读、看、判、做、写**闭环（继承 V2），并让 **AI 在本体之内**贯穿这条闭环。
5. 规模化技术在业务闭环验证后再引入（继承 V2），数据底座以 **CQRS 单写多投影 + 分支化开发**支撑持续演化。

一句话总结：

**先建立可执行的业务语义层，再让数据、AI、应用与行动都在它之内、而非它之旁运转。**

---

> 附：V3 相对 V2 的增量速查 —— 🆕 第 3 章（ObjectSet/Edit）、第 4 章（writeMode/CQRS/分支化）、第 5 章（双层权限/高水位/谓词下推）、第 6 章（AI 一等公民平面）、以及元模型新增 `EditType`/`ObjectSetDef`/`AgentToolBinding`、路线图新增 Phase 2.5 与 4.5。V2 的方向判断、子系统设计、回写四模式、MVP 场景、技术栈基线均予继承。




