# AGENTS.md — PRA 项目统一工作指令

PRA 是约 10 人规模家庭农场（实际管理者不超过 3 人）内部使用的鲜切花多平台经营观察、人工决策、原生 Windows UIA 确定性执行与异常恢复系统。
**演进主线**：**P1** 平台读写与上下架操作由影刀彻底迁移至原生 Windows UIA，并并行推进多平台（蚂蚁花团、锦成、寻梦）接入 → **P2** 当前唯一人机入口 `Operations Web`（网页端）多平台上线稳定运行 → **P3** 作为 [`farm-assistant-foundation-poc`](https://github.com/etereath/farm-assistant-foundation-poc) 的领域子项目，向上提供可信经营数据、向下承接改价/上下架/可售量指令 → **P4** 长期稳定运行后再考虑微信小程序。

---

## 1. 会话入口与按需阅读

1. 新会话先读取本文件、[Owner Product Boundary](docs/owner_product_boundary.md)、[当前状态](docs/project_current_status.md) 以及用户指定的目标文件或任务，确认本轮交付目标与验证边界。
2. 核验当前 branch / worktree 与已有改动，保留有效工作；同一会话内未发生变化的规则与源码不重复读取，也不把长文档全文回显到终端输出。
3. 以用户指定范围为准：在授权的工作区代码与定向验证范围内端到端自主闭环完成任务，不因常规实现细节频繁停顿追问，也不擅自扩大为全仓审计或跨阶段施工。

按实际涉及主题查阅唯一权威文档（默认**不读取** `docs/archive/` 与本地 `.archive/`，仅在用户明确点名或排查特定历史根因时查阅）：

| 涉及主题 | 唯一权威入口 |
|---|---|
| 产品规模、单账号简化、去影刀迁 UIA、主项目子系统定位 | [Owner Product Boundary](docs/owner_product_boundary.md) |
| 阶段路线图（P0→P4）与交付出口 | [产品定位与主路线图](docs/project_overview.md) |
| 业务语义、18:00/19:00 跨日日结、数据权威 | [当前业务合同](docs/business_contract.md) |
| 三层解耦、纯 UIA 读写契约、多 Agent 并行与子项目接口 | [多 Agent 开发规格说明](docs/agent_development_spec.md) |
| P1 去影刀与多平台读写并行施工批次 | [P1 实施主计划](docs/plans/p1_uia_migration_and_multiplatform_plan.md) |
| 组件宿主、IG 门槛与权威切换规则 | [目标职责与架构矩阵](docs/rebaseline/task13_6_target_responsibility_and_gap_matrix.md) |
| WHY / WHEN：范围判断、门禁时机与文档防膨胀规则 | [开发范围与效率治理](docs/pra_development_scope_and_efficiency_governance.md) |
| HOW：接口适配、Linux/打包检查、定向测试与提交流程 | [开发执行参考](docs/development_workflow.md) |
| 其他工程与平台探索资料 | [文档索引](docs/index.md) |

---

## 2. 产品边界与架构硬约束（强制）

- **家庭农场规模减法**：每个销售平台在一个 PRA 实例中只使用一个受控经营账号。历史表中的 `account_id` 仅作内部兼容字段，严禁扩散为公共经营 scope、qualification 条件、blocker 维度或外部 API 参数；不建设 `active session/account binding`、页面身份证明、多租户、企业 IAM、Review 认领/转交或值班升级。
- **三层职责解耦（兼容 P3 主项目与远期小程序）**：业务校验、鉴权主体、`idempotency_key`、状态转换与结果投影必须沉在 `app/services/*` 结构化 DTO 层；`app/operations_web/*` 只做薄 HTML 渲染与 Cookie/CSRF 转换，`app/adapters/*` 只负责平台 UIA 语义定位与原子读写交互。
- **全面原生 Windows UIA 与桌面互斥**：禁止新增影刀（ShadowBot / `xbot` / `selectorsV2.xml`）业务耦合。所有只读扫描与写执行（`UPDATE_PRICE`、`SET_ONLINE`、`SET_OFFLINE`、`UPDATE_EXPOSURE`、`RECONCILE`）统一走原生 Windows UIA 并共用跨进程桌面互斥锁与 kill-on-close 有界子进程；多 Agent / Subagent 可并行开发不同平台解析器与离线脱敏树单测，但**真机微信桌面窗口与正式 SQLite 库严禁并发操作**。
- **克制抽象**：新增表、持久字段、常驻进程、Queue、状态机或扩大全局 blocker 前，必须指明“不加它在当前农场会发生什么具体事故”及“既有 `Task / Coordinator / Importer / write lock / Review` 为何不能承担”；无法证明则不施工。遇边界冲突显式提出 `BOUNDARY CONFLICT`。
- **四类事实分离**：当前决定、执行责任、当前平台事实、历史证据分开建模；允许历史副作用保持 `UNKNOWN`，在确认旧执行已停止、旧请求已围栏隔离且取得停止后合格当前事实的前提下结束旧决定当前责任并继续新经营，严禁伪造历史成败。

---

## 3. 安全内核红线（不可削弱）

- **真实平台写铁律**：所有人工或 P3 主项目派发的写指令必须绑定主体、精确商品身份、有效期与幂等键，经持久交接（durable handoff）后严格执行 **“写前实读 → 比较 `expected_old` → 单次动作提交 → 独立写后回读”**。定位歧义、焦点丢失或旧值不符必须在提交前 `zero-write` 失败；必须显式防御平台特有联动副作用（如蚂蚁员工模式校验、锦成供货价与平台售价分离、寻梦补货自动上架与同页代卖开关）。
- **`UNKNOWN` 零猜测**：提交后回读异常一律归为 `UNKNOWN / NEEDS_RECONCILIATION`，严禁二次盲写或仅凭超时释放写锁；优先走唯一自动 `RECONCILE`，不足时按停止证明走管理员零写兜底。
- **单一记账与权威**：Product Master、Platform Exposure（销售暴露，不受实物库存上限硬封顶）与 DB Physical Inventory 实物库存账本严格分离；19:00 `DailyClosingService._lock` 为按日结详细订单扣减实物库存的唯一销售入口，禁止恢复旧 20:00 Settlement/Summary 记账链；Observation S4 不继承 Emergency S4 自动下架权限。
- **跨平台 CI 与零凭据泄漏**：新增代码须保证 `Linux Core` 导入安全（Windows 专属 API 延迟/受控导入）并通过 `MANIFEST.in` 与 `scripts/verify_packaging.py` 白名单审计；凭据、完整 Review Token URL、本地生产配置与真实 Runtime 数据严禁进入 Git 或公开日志。

---

## 4. 验证预算、文档治理与交付纪律（强制）

- **全量回归门禁**：**运行任何全量回归前，必须先向用户说明理由、预计耗时并取得本轮明确授权；未获授权严禁运行。** 全量回归包括未限定范围的完整 `pytest`、全仓 `ruff`/静态检查、系统冒烟、真机跨平台端到端矩阵及主动重跑远端 CI（用户请求中已明确要求完整验证时直接复用该授权）。
- **日常定向验证**：默认只运行直接受影响的测试文件与一级依赖（不超过 **4 个测试文件、总测试量 20% 或 2 分钟**）及目标文件 `ruff check`；涉及授权、事务、锁、日结或恢复时必须包含临时 SQLite 真实集成断言。单个失败用例修复前后默认最多各复跑一次，禁止重复运行碰绿。纯文档改动只做 UTF-8 编码回读、相对链接、`git diff --check` 与语义校验。
- **文档防膨胀纪律**：
  - `docs/project_current_status.md` 保持 <=100 行结构化看板，**仅在阶段、平台能力矩阵、blocker 或部署验收结论发生实质变化时就地更新**，不再为微小提交或纯文档整理机械改状态页；
  - **严禁**在 `docs/plans/` 或状态页追加日记式多轮排错流水账；阶段收口后原过程计划移入 `docs/archive/`；
  - **严禁**移动或修改 `docs/evidence/task12/**`、`docs/evidence/task13/**`、`docs/reports/artifacts/task11/**` 哈希锁定证据的原字节；
  - 普通文本/Markdown/TOML 显式使用 UTF-8（无 BOM），CSV/TSV 使用 UTF-8-SIG，`.bat` 使用 ASCII + CRLF；含中文文件每批写后必须回读校验。
- **权限与汇报**：本地修改与验证不等于 `git push`、PR 合并、正式库迁移或真机平台操作授权。汇报时结论先行、表达自然自包含（不夹杂未解释的内部推理缩写），如实区分代码单测、CI、隔离回放与实机运行证据，完成后即停止，不自行扩张无关任务。
