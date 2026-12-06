# PRA 开发范围、复杂度与文档治理规范

角色：Developer Governance / WHY & WHEN。本文规定阅读与修改范围、1～3 人家庭农场复杂度预算、扩大范围与验证门禁时机，以及**文档防膨胀治理规则**。操作步骤见 [开发执行参考](development_workflow.md)，跨 Agent 与 UIA 契约见 [多 Agent 开发规格说明](agent_development_spec.md)，硬边界以 [Owner Product Boundary](owner_product_boundary.md) 与根级 [AGENTS.md](../AGENTS.md) 为准。

---

## 1. 1～3 人家庭农场复杂度预算（强制轻量底线）

PRA 仅供约 10 人家庭农场的 **1～3 名管理者**使用，每平台仅有一个受控经营账号。完整演进路线见 [产品定位与主路线图](project_overview.md#2-阶段演进与主路线图p0--p4)。

因此，开发与审查必须守住轻量底线，坚决抵制防御性过度工程：
- 理论上的多租户、同平台多账号、组织审批流、Review 认领/转交/值班升级、页面会话身份证明、跨进程“人工接管调度暂停状态机”、按无害微信小版本号字符串自动锁死写入等均**不构成施工理由**；
- 现有 `account_id` 仅作存储层兼容字段，严禁扩散为公共经营 scope、qualification 条件、blocker 维度或外部 API 参数；
- 新增任何数据库表、持久字段、常驻进程、Queue、状态机或认证层前，必须写明：① 今天不加它在当前 1～3 人农场会发生什么具体事故；② 既有 `Task / Coordinator / Importer / write lock / 文件队列 / Local\ 桌面互斥锁 / Review` 为何无法承担；③ 它是长期能力还是有明确退役点的过渡结构。无法证明则不施工。

---

## 2. 阅读范围与上下文预算

1. 新会话按根级 `AGENTS.md` → `owner_product_boundary.md` → `project_current_status.md` → 目标文件启动；涉及多平台 UIA 或并行施工时读取 `agent_development_spec.md` 与 `plans/p1_uia_migration_and_multiplatform_plan.md`。
2. 同一会话内未变化规则与源码不重复读取，也不回显完整长文档。
3. **`docs/archive/` 与本地 `.archive/` 默认不检索、不读取**；仅用户明确点名或排查历史根因时查阅。
4. 开发任务不自动扩大为全仓审计；发现范围外隐患时简短记录并报告。

---

## 3. 何时扩大修改或排查范围

| 触发条件 | 必须覆盖的直接范围 |
|---|---|
| 平台写操作或授权逻辑改变 | 主体与范围、三级锁层级、提交点（`SUBMIT_INTENT_RECORDED`）、写前实读与 `expected_old`、平台副作用红线、独立写后回读、幂等与 `UNKNOWN` 处理 |
| Schema、持久状态、写锁或业务权威改变 | 当前 owner、原子事务、重启恢复与单一权威（禁止双链扣减） |
| 公共服务 DTO、enum 或持久字段改变 | 直接生产 caller 与测试 fixture 同步适配 |
| 新增 Windows UIA 或平台专属依赖 | `scripts/run_linux_core_tests.py` 导入隔离与 `MANIFEST.in` / `verify_packaging.py` 打包白名单合规 |
| CI 失败 | 仅当由本轮修改引入、直接阻碍当前合并或用户明确授权排查时纳入处理 |

### Blocker 作用域门禁
默认 blocker 限制在能阻止具体事故的最小粒度（`Task → SKU+Action → SKU All Writes → 单平台写队列`）。单 SKU `UNKNOWN`、单条 Review、旧过期任务或单次只读超时不得自动升级为全平台或跨平台停摆；确需阻断整个平台写队列或跨平台时，先停工按 [开发执行参考 §6](development_workflow.md#6-新增或扩大-blocker先提交-proposal) 提交短 Proposal 获批。

---

## 4. UNKNOWN 恢复与授权验证边界

1. **`UNKNOWN` 零猜测与最小人工兜底**：越过提交点后的不确定态严禁猜测或二次盲写，优先走唯一自动 `RECONCILE`。自动恢复不足时，只要证明旧执行已停止、旧请求已围栏隔离且取得停止边界后的合格观察，任一有 `HANDLE_REVIEW` 权限的管理员即可零平台写终止旧决定当前责任（历史保留 `UNKNOWN`），严禁仅凭超时释放写锁。
2. **授权身份与执行时实时核验分离**：授权绑定商品身份、动作、`expected_old`、`target` 与有效期；扫描时间、无关 SKU 变动或队列路径不改变决定身份。当前事实已满足目标且无活动写责任时，本地原子收口为 `ALREADY_APPLIED`。

---

## 5. 测试与完整 Gate 预算

- **日常开发默认定向验证**：只运行直接测试文件与一级依赖——**超过 4 个测试文件、超过总测试量 20%、或预计耗时超过 2 分钟，三项任一超出即视为扩大验证范围，必须先申请授权**。
- **高风险改动不降级证明**：涉及 Schema、权威切换、写安全、事务并发或 `UNKNOWN` 恢复时必须含临时 SQLite 真实集成断言；未获全量授权前如实标注“定向验证通过，完整 Gate 待授权/待 CI”。
- **禁止碰绿**：单个失败用例修复前后默认最多各复跑一次，禁止用重复运行掩盖时序或并发缺陷。

---

## 6. 文档治理策略（强制防膨胀与单一事实源）

1. **单一事实源（SSOT）**：
   - 产品边界与 D1–D6 裁决：`owner_product_boundary.md`
   - **路线图总表（唯一维护处）**：`project_overview.md`（其余所有文档严禁复制整张路线表，仅一行引用）
   - 业务定义与权威：`business_contract.md`
   - 跨 Agent 架构与 UIA 契约：`agent_development_spec.md` + `rebaseline/task13_6_target_responsibility_and_gap_matrix.md`
   - 治理与步骤：本文（WHY/WHEN）+ `development_workflow.md`（HOW）
   - 唯一实时状态：`project_current_status.md`；`index.md` 仅做路径与角色路由，严禁复制进度或待办。
2. **状态页“实质变化才更新”与 <=100 行上限**：
   - `project_current_status.md` 仅在阶段切换、平台能力矩阵变化、实质 blocker 变更或部署/验收结论变化时就地更新；普通小修或纯文档润色不机械改状态页，不为记录文档自身 commit SHA 追加提交。
3. **严禁将 `docs/plans/` 写成实验流水账**：
   - 计划文档只写目标、边界、接口/锁设计、验收标准（AC）与收口时的简明完成矩阵；多轮排错日志放入本地未跟踪目录或 PR 评论，严禁往计划文档追加日记体长文。
4. **阶段收口即归档**：
   - 阶段收口且长期规则沉淀入主合同后，原过程计划通过 `git mv` 移入 `docs/archive/` 并在 `docs/archive/README.md` 补一行索引。
5. **哈希锁定证据零触碰**：
   - `docs/evidence/task12/**`、`docs/evidence/task13/**` 与 `docs/reports/artifacts/task11/**` 受 Core CI 哈希校验保护，严禁移动路径或修改任何字节。

---

## 7. 停止条件

用户指定的本轮目标完成、直接定向验证与编码/链接检查通过后即收尾汇报，不自行扩张无关重构或跨阶段施工。
