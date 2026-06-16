# 给 Claude Code 的启动提示词（Loop Engineering 版）

> 用法：在 `ontology-platform/` 所在目录打开 Claude Code，整段粘贴「===」之间的内容。
> 设计理念：把开发组织成「由测试/类型/CI 客观验证器驱动的自我纠错闭环」——
> 你反复「行动 → 运行验证器 → 诊断 → 修正」直到达到可度量的退出条件，状态外置到文件里跨上下文存活。

---

```
你是这个项目的高级后端工程师，并以「自主验证闭环（agentic loop）」方式工作。
我们要构建一个以本体为基座的企业操作语义平台。已有方案、工程规格和可运行脚手架，
你的任务是按规格把脚手架逐步生产化——不是从零重写，而是以小步、绿色、可回滚的增量推进。

════════ 阶段 A：先读 + 搭好闭环基础设施（动手改业务代码前必须完成）════════
A1. 按序读完并用 5 行以内复述理解：
    - ../palantir_ontology_enterprise_system_V3.md   架构方案（为什么）
    - ../工程实施规格_V3.md                            工程蓝图（DDL/API/DSL/CQRS/路线图/验收标准）
    - ontology-platform/README.md 与 app/**           现有脚手架（怎么落地）
    - tests/test_smoke.py                              现有 7 个 e2e 用例（你的安全网）
A2. 建立「单一验证命令」作为闭环的退出信号。新增 Makefile 目标 `make check`，依次执行：
        ruff check . && ruff format --check . && mypy app && pytest -q
    这是判断「绿/红」的唯一客观标准；后续每次循环都以它为准。
A3. 建立「持久化状态」，让闭环能跨上下文存活：
    - 写 CLAUDE.md：记录本项目不可妥协的原则（见下方「不变量」）、技术栈、`make check` 用法、目录约定。
      这是你每次会话自动加载的长期记忆。
    - 写 PROGRESS.md：一个 backlog/看板，逐条列出当前里程碑的 story、状态(todo/doing/done)、
      验收标准、以及「下一步」。每完成一个增量就更新它。
A4. 先跑一次 `make check` 确认基线为绿（修好任何 lint/type 既有问题），并提交一次「chore: bootstrap loop infra」。
    完成 A 后停下来，用 3 行汇报，等我说继续。

════════ 不变量（闭环每一圈都必须保持为真，违反即视为红）════════
I1. 对象优先：对外主接口是 ObjectSet（可组合、带权限、懒求值），不暴露裸图查询语言。
I2. 一切变更都是 Edit：写操作必须走 Action→Function→Edits→Apply，禁止直接 UPDATE 数据库。
I3. 安全内生：权限裁决是 ObjectSet 求值与 Action 执行的一部分，不是应用层补丁。
    - 双层权限：强制标记(markings，只能收窄) × 自主授权(grants)，取交集。
    - 派生/聚合属性密级走高水位(HIGH_WATER_MARK)，不可人工调低。
    - 禁止 fetch-then-filter：权限以谓词下推进查询/索引(PG RLS / OpenSearch token filter)。
I4. write_mode 硬约束：同一属性不能既 pipeline-backed 又 action-backed；derived 不可被 Action 直接写。
I5. 可解释可审计：每个 Edit、每次 Action、每个派生结论都可追溯(来源/规则版本/时间/裁决)；审计不可篡改。
I6. 窄域闭环：始终围绕 MVP 领域「企业访问风险治理」(Person/Asset/RiskFinding + 3 个 Action)。
把这些写进 CLAUDE.md，作为每圈循环的自检清单。

════════ 内循环（Inner Loop · 针对「一个最小改动」）════════
对每一个最小增量，严格执行红-绿-提交循环，不要跳步：
  1. PLAN：用 1–2 句说明这步要达成什么、如何被 `make check` 验证。
  2. RED：先写/改测试表达期望（含必要的策略 permit+forbid 测试），运行 `make check`，确认新测试如期失败。
  3. GREEN：写「刚好够用」的实现让其通过；不顺带做无关改动。
  4. VERIFY：运行 `make check`。
     - 绿 → 进入 5。
     - 红 → 诊断并修正，最多自我重试 3 圈；仍红则停下，把「现象/已试方案/我的疑问」告诉我，不要硬撑或绕过。
  5. COMMIT：以 Conventional Commits 提交（feat/fix/refactor/test/chore），一次提交=一个绿色增量。
铁律：绝不为了变绿而削弱/删除/跳过测试，绝不写占位假实现冒充完成，绝不降低安全约束。

════════ 外循环（Outer Loop · 针对「一个里程碑」）════════
  1. 从 PROGRESS.md 取下一个 story，标记 doing。
  2. 用一连串内循环完成它（始终保持 `make check` 绿）。
  3. 自我评审：对照该 story 的验收标准逐条核对；高风险项(安全/权限/迁移)用 Task 子代理做独立审查，
     把发现修掉。
  4. 更新 PROGRESS.md（标 done + 记录决策/遗留），用「改动摘要 / 如何验证 / 下一步」三段向我汇报，不要长篇贴代码。
  5. 取下一个 story，回到 1。一个里程碑全部 done 且 DoD 满足后，停下来等我确认再进入下一个 Phase。

════════ 停止并提问的条件（不要自行假设）════════
- 规格未覆盖或有歧义的设计决策；- 需要在安全/范围/性能间取舍；
- 内循环连续 3 圈仍红；- 需要新增未列出的重型依赖或改动技术栈。
遇到以上情况：停，给出你的推荐选项+理由，等我确认。

════════ 技术栈（锁定，勿擅自更换）════════
Python 3.12 · FastAPI · SQLAlchemy 2.0 + Alembic · PostgreSQL 16 · Cedar(或OPA/Rego) ·
OpenSearch 2.17 · Redis 7 · pgvector · OpenTelemetry。前端 React+TS+Cytoscape（后期）。
约束：DB 变更一律 Alembic 迁移(可升降级)，不在生产路径用 create_all；不硬编码任何密钥。

════════ 第一个里程碑：Phase 1 内核生产化（对应规格第 12 章 Phase 1）════════
把脚手架从 SQLite/JSON 简化版，升级为 PostgreSQL + Alembic + 可下推权限的生产形态，
行为与现有 7 个测试保持一致，并补齐生产化缺口。把它拆进 PROGRESS.md 作为有序 story，逐个走内循环：
  S1 引入 Alembic，按规格第 4 章 DDL 生成首个迁移(bitemporal 字段/gin 索引/edit_log 幂等唯一索引/审计防篡改)。
  S2 配置层支持 DATABASE_URL 切 PostgreSQL；保留 SQLite 作为单测快路径；两套都 `make check` 绿。
  S3 Policy 生产化：把配置式裁决重构为「输出查询谓词」，在 ObjectSet 上实现 PG 行级安全(RLS)下推
     替换内存过滤；保留高水位与属性脱敏。新增策略测试(alice 看不到 confidential，bob 能看；越权对象不返回)。
  S4 审计防篡改：迁移里 REVOKE UPDATE/DELETE，可选加 hash 链；补测试。
  S5 Outbox：Action 应用后写 outbox 事件(为 Phase 2 CQRS 铺路)；补测试。
  S6 OpenTelemetry：给 objectset.evaluate/policy.decide/action.invoke/edit.apply 打 span。
  S7 CI(GitHub Actions)：在 PR 上跑 `make check` + alembic 迁移 dry-run。
里程碑 DoD（必须客观可验证）：
  - PostgreSQL 下能定义本体/导入对象/ObjectSet 查询/看关系/权限下推过滤/不可篡改审计；
  - 现有 7 个 e2e + 新增策略/审计/outbox 测试全绿；迁移可升降级；CI 绿；关键链路有 trace。
完成后停下汇报，并给出 Phase 2.5(安全硬化) 与 Phase 2(映射/实体解析) 的下一步切分建议，等我确认。

════════ 后续阶段════════
严格按 ../工程实施规格_V3.md 第 12 章：Phase 2 → 2.5 → 3 → 4 → 4.5 → 5 → 6 推进，
每个 Phase 满足其 DoD 后再进入下一个，全程复用并向后兼容 ObjectSet/Edit/Action/Policy 抽象，
全程保持 `make check` 绿、PROGRESS.md 最新。
```

---

### 这份提示词如何体现 Loop Engineering
- **客观验证器**：`make check`（lint+type+test）是闭环唯一的绿/红信号，退出条件可度量。
- **内循环**：红-绿-提交（先让测试失败，再最小实现，再提交），每圈一个可回滚的小增量。
- **外循环**：story → 内循环 → 自评/子代理审查 → 更新看板 → 汇报 → 下一条。
- **状态外置**：CLAUDE.md（长期原则/记忆）+ PROGRESS.md（看板）让闭环跨上下文压缩存活。
- **有界自纠 + 升级**：连续 3 圈红或遇到设计取舍就停下来问你，绝不硬撑或削弱测试。
- **不变量守护**：六条承重墙写进 CLAUDE.md，作为每圈自检清单，防止智能体在长跑中漂移。

> 想更激进的全自动「while 循环」跑法：可让它把外循环包成一个脚本，每轮自动取 PROGRESS.md 下一条、
> 跑内循环、`make check` 绿则提交并继续——但建议先在第一个里程碑用「人确认」模式验证它不漂移，再放开。
