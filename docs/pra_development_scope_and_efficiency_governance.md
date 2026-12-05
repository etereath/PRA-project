# PRA 开发范围、复杂度与文档治理规范

角色：Developer Governance / WHY & WHEN。本文规定阅读与修改范围、复杂度预算、扩大范围的触发条件、测试门禁时机以及**文档防膨胀治理规则**。具体操作步骤见 [开发执行参考](development_workflow.md)，跨 Agent 架构与并行规范见 [多 Agent 开发规格说明](agent_development_spec.md)，产品硬边界以 [Owner Product Boundary](owner_product_boundary.md) 与根级 [AGENTS.md](../AGENTS.md) 为准。

---

## 1. 产品复杂度预算（家庭农场减法）

PRA 服务约 10 人的家庭农场，实际管理者不超过 3 人，每个平台仅使用一个受控经营账号。当前阶段仅通过 `Operations Web` 接入人工操作，P1 将平台读写操作全面由影刀迁移至原生 Windows UIA 并并行接入多平台，P2 在网页端跑稳，P3 作为 [`farm-assistant-foundation-poc`](https://github.com/etereath/farm-assistant-foundation-poc) 的领域子系统供数与承接指令，P4 远期再考虑微信小程序。

因此：
- 理论上的企业多租户、同平台多账号、组织审批流、Review 认领（claim）/转交/升级、页面会话身份证明（`page/session identity proof`）不构成施工理由；
- 现有数据库中的 `account_id` 仅作内部兼容字段，严禁扩散为经营 scope、qualification 条件、blocker 维度或外部 API 参数；
- 新增任何数据库表、持久字段、常驻进程、Queue、状态机或认证层前，必须写明：① 今天不加它在真实农场经营中会发生什么具体事故；② 既有 `Task / operation / attempt / write lock / Coordinator / Importer / Review` 为何无法承担；③ 它是长期核心能力还是有明确退役点的过渡结构。无法回答则不施工。

---

## 2. 阅读范围与上下文预算

阅读投入以“足以支撑当前任务正确决策”为限：
1. 新会话按根级 `AGENTS.md` → `owner_product_boundary.md` → `project_current_status.md` → 用户指定目标文件/模块启动；涉及多平台 UIA、服务解耦或并行开发时读取 `agent_development_spec.md` 与 `plans/p1_uia_migration_and_multiplatform_plan.md`。
2. 同一会话内规则与源码未变时不重复读取，也不把大型文档全文回显到终端输出。
3. **`docs/archive/` 与本地 `.archive/` 默认不检索、不读取**；仅在用户明确点名或排查特定历史根因时查阅。
4. 开发任务不自动扩大为全仓代码审计；发现当前范围外的隐患时简短记录并报告，不擅自延长施工链。

---

## 3. 何时扩大修改或排查范围

仅在以下直接依赖成立时扩大范围：

| 触发条件 | 必须覆盖的直接范围 |
|---|---|
| 平台写操作（UIA / 过渡期）或授权逻辑改变 | 主体与范围、桌面互斥、写前读取与 `expected_old` 比较、平台联动副作用防御、写后独立回读、幂等与 `UNKNOWN` 处理 |
| Schema、持久状态、写锁或业务权威改变 | 当前 owner、原子事务、重启恢复与单一权威（禁止新旧双链同时扣减或产计划） |
| 公共服务 DTO、enum 或持久字段改变 | 直接生产 caller（Web / Automation / Importer）与对应测试 fixture 同步适配 |
| 新增 Windows UIA 或平台专属依赖 | `scripts/run_linux_core_tests.py` 跨平台导入隔离与 `MANIFEST.in` / `verify_packaging.py` 发行物白名单合规 |
| CI 失败 | 仅当由本轮修改引入、直接阻碍当前合并或用户明确要求排查时纳入处理 |

### Blocker 作用域门禁
默认 blocker 必须限制在能阻止具体事故的最小粒度（`Task → SKU+Action → SKU All Writes → 单平台写队列`）。单 SKU `UNKNOWN`、单条 Review、旧过期任务或单次 `READ_ONLY` 超时不得自动升级为全平台或跨平台停摆；若确需阻断整个平台写队列或跨平台操作，必须先停工按 [开发执行参考 §6](development_workflow.md#6-新增或扩大-blocker先提交-proposal) 提交短 Proposal 获批。

---

## 4. UNKNOWN 恢复与授权验证边界

1. **`UNKNOWN` 零猜测与最小人工兜底**：`UNKNOWN / NEEDS_RECONCILIATION` 严禁猜测成功/失败或二次盲写，优先走唯一自动 `RECONCILE`。自动恢复仍无法证明时，只要证明**旧执行已停止 + 旧请求已被围栏隔离不可再消费 + 停止边界后取得合格当前平台观察**，任一有 `HANDLE_REVIEW` 权限的管理员即可零平台写终止旧决定当前责任（历史副作用保留 `UNKNOWN`），严禁仅凭超时释放写锁。
2. **授权身份与执行时实时核验分离**：用户或上游主项目授权绑定商品身份、动作、`expected_old`、`target` 与有效期；扫描时间戳、无关 SKU 变动或队列路径不改变决定身份。若当前合格事实已满足目标且无活动写责任，本地原子收口为 `ALREADY_APPLIED`；否则执行端在点击提交前仍必须实时读取页面并核对 `expected_old`。

---

## 5. 测试与完整 Gate 预算

- **日常开发默认定向验证**：只运行当前改动的直接测试文件与一级依赖；预计超过 **4 个测试文件、总测试量 20% 或耗时超过 2 分钟** 时，视为扩大验证范围，必须先向用户说明理由并取得授权。
- **高风险改动不降级证明**：涉及 Schema、权威切换、真实写安全、事务并发或 `UNKNOWN` 恢复的改动必须包含真实临时 SQLite Runtime 集成用例；未获全量授权前如实标注“定向验证通过，完整 Gate 待授权/待 CI”，不得将局部单测等同于完整门禁。
- **禁止碰绿**：单个失败用例修复前或修复后默认最多复跑一次，严禁用大量重复运行掩盖时序或并发缺陷。

---

## 6. 文档治理策略（强制防膨胀与防漂移）

为根治“规则互相打架、计划变调试日记、新旧文件混放”问题，所有人类与 Agent 必须遵守以下五条文档治理铁律：

1. **单一事实源（SSOT）**：
   - 产品边界与主序：`owner_product_boundary.md` + `project_overview.md`
   - 业务定义与权威：`business_contract.md`
   - 架构分层与多 Agent / UIA 规范：`agent_development_spec.md` + `rebaseline/task13_6_target_responsibility_and_gap_matrix.md`
   - 治理与操作步骤：本文（WHY/WHEN）+ `development_workflow.md`（HOW）
   - 唯一实时状态：`project_current_status.md`；`index.md` 仅做路径与角色路由，严禁复制进度或待办。
2. **状态页“实质变化才更新”与篇幅上限**：
   - `project_current_status.md` **仅在阶段切换、平台能力矩阵状态改变、新增/解除实质 blocker、生产切换或验收结论改变时更新**；普通代码小修、纯文档整理或 PR 文案刷新**不得**机械修改状态页，更不为记录文档自身 commit SHA 追加提交。
   - 状态页保持 **100 行以内的结构化看板形态**；当新结论覆盖旧状态时，**直接就地更新对应表格行或状态节**，严禁在页首按日期无限堆叠过程段落。
3. **严禁将 `docs/plans/` 写成实验流水账**：
   - 实施计划文档只允许包含：**目标与边界、接口/模块设计、风险与副作用约束、验收标准（AC）及收口时的简明完成矩阵**。
   - 排错过程中的多轮临时日志、单次截图耗时、中间失败尝试放入本地未跟踪目录（`.tmp/` 或会话 scratch）或 PR 评论，**严禁往计划文档追加 `第 20 节～第 30 节` 式的日记体长文**。
4. **阶段收口即归档**：
   - 当某个阶段或专项计划合并收口、其长期规则已沉淀入主合同后，原计划文件通过 `git mv` 移入 `docs/archive/` 对应子目录，并在 `docs/archive/README.md` 补一行索引，保持 `docs/` 顶层与 `docs/plans/` 永远只有现役文件。
5. **哈希锁定证据零触碰**：
   - `docs/evidence/task12/**`、`docs/evidence/task13/**` 与 `docs/reports/artifacts/task11/**` 受 Core CI 哈希校验保护，任何时候不得移动路径、改写换行符或做格式美化。

---

## 7. 停止条件

当用户指定的本轮目标完成、直接关联的定向验证与编码/引用检查通过后立即收尾汇报（结论先行，列出改动文件、验证命令与结果、已知未验边界），不自行开启下一阶段施工或无关重构。
