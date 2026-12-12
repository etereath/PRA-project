# AGENTS.md — PRA 项目统一工作指令

PRA 是约 10 人规模家庭农场（实际管理者不超过 3 人）内部使用的鲜切花多平台经营观察、人工决策、原生 Windows UIA 确定性执行与异常恢复系统。主路线图（P0→P4，含 P1 出口迁移至 `base-dev-01` 零影刀运行及 P3 接入 `farm-assistant-foundation-poc`）唯一维护于 [产品定位与主路线图](docs/project_overview.md)。

---

## 1. 会话入口与按需阅读
跨项目边界、契约和统一工程规范见 [farm-hub](D:/Farm_Assistant/farm-hub/README.md)，开发与清理前核对 [06_ENGINEERING_RULES.md](D:/Farm_Assistant/farm-hub/06_ENGINEERING_RULES.md)。

1. 新会话先读取本文件、[Owner Product Boundary](docs/owner_product_boundary.md)、[当前状态](docs/project_current_status.md) 以及用户指定的目标文件或任务，确认本轮交付目标与验证边界。
2. 核验当前 branch / worktree 与已有改动，保留有效工作；同一会话内未发生变化的规则与源码不重复读取，也不把长文档全文回显到终端输出。
3. 在用户授权的工作区代码与定向验证范围内端到端自主闭环完成任务，不因常规实现细节频繁停顿追问，也不擅自扩大为全仓审计或跨阶段施工。

按实际涉及主题查阅唯一权威文档（默认**不读取** `docs/archive/` 与本地 `.archive/`，仅在用户明确点名或排查特定历史根因时查阅）：

| 涉及主题 | 唯一权威入口 |
|---|---|
| 产品规模、单账号减法、D1–D6 裁决与架构边界 | [Owner Product Boundary](docs/owner_product_boundary.md) |
| 阶段路线图（P0→P4）与 `base-dev-01` 迁移里程碑 | [产品定位与主路线图](docs/project_overview.md) |
| 业务语义、跨日日结、数据权威与 blocker 白名单 | [当前业务合同](docs/business_contract.md) |
| 三层解耦、纯 UIA 读写契约、锁层级、多 Agent 并行与子项目接口 | [多 Agent 开发规格说明](docs/agent_development_spec.md) |
| P1 去影刀迁 UIA、多平台读写并行与 `base-dev-01` 洁净迁移 | [P1 实施主计划](docs/plans/p1_uia_migration_and_multiplatform_plan.md) |
| 组件宿主、IG 门槛与权威切换规则 | [目标职责与架构矩阵](docs/rebaseline/task13_6_target_responsibility_and_gap_matrix.md) |
| WHY / WHEN：复杂度预算、门禁时机与文档防膨胀规则 | [开发范围与效率治理](docs/pra_development_scope_and_efficiency_governance.md) |
| HOW：跨平台检查、定向测试、实机窗口 SOP 与脱敏规则 | [开发执行参考](docs/development_workflow.md) |
| 其他工程与平台探索资料 | [文档索引](docs/index.md) |

---

## 2. 产品边界与架构硬约束（强制）

- **家庭农场规模减法（1～3 人轻量前提）**：每个销售平台在一个 PRA 实例中只使用一个受控经营账号。历史表中的 `account_id` 仅作内部兼容字段，严禁扩散为公共经营 scope、qualification 条件、blocker 维度或外部 API 参数；不建设 `active session/account binding`、页面身份证明、多租户、企业 IAM、Review 认领/转交或值班升级。
- **三层职责解耦**：业务校验、鉴权主体、`idempotency_key`、状态转换与结果投影必须沉在 `app/services/*` 结构化 DTO 层；`app/operations_web/*` 只做薄 HTML 渲染与 Cookie/CSRF 转换，`app/adapters/*` 只负责平台 UIA 语义定位与原子读写交互。
- **纯 Windows UIA 执行栈与桌面互斥**：禁止新增影刀（ShadowBot / `xbot` / `selectorsV2.xml`）业务耦合。写执行由**单一 UIA 写 Worker 经既有持久文件队列协议（含可选向后兼容 `executor_kind` 字段）消费**，内部按 `(platform_name, action_type)` 分派；本机影刀仅作冷备至 P2 冻结（严禁自动回退），**目标部署机 `base-dev-01` 零影刀部署**。所有触碰桌面的读写进程统一遵循 `业务写锁（DB）→ UI 租约（DB）→ 本地内核互斥锁（Local\PRA.Desktop.UIA.v1）` 锁层级与 kill-on-close 有界子进程。多 Agent 可并行开发各平台解析器与离线脱敏单测，**真机微信桌面窗口与正式 SQLite 库严禁并发操作**。
- **克制抽象**：新增表、持久字段、常驻进程、Queue、状态机或扩大全局 blocker 前，必须指明“不加它在当前 1～3 人农场会发生什么具体事故”及“既有 `Task / Coordinator / Importer / write lock / Review` 为何不能承担”；无法证明则不施工。遇边界冲突显式提出 `BOUNDARY CONFLICT`。
- **四类事实分离**：当前决定、执行责任、当前平台事实、历史证据分开建模；允许历史副作用保持 `UNKNOWN`，在确认旧执行已停止、旧请求已围栏隔离且取得停止后合格当前事实的前提下结束旧决定当前责任并继续新经营，严禁伪造历史成败。

---

## 3. 安全内核红线（不可削弱）

- **真实平台写铁律**：所有人工或 P3 主项目派发的写指令必须绑定主体、精确商品身份、有效期与幂等键，经持久交接与队列阶段落盘（提交点对应 `SUBMIT_INTENT_RECORDED`）严格执行 **“写前实读 → 比较 `expected_old` → 单次动作提交 → 独立写后回读”**。定位歧义、焦点丢失、未建模弹窗或旧值不符必须在提交点前 `zero-write` 失败；必须显式防御平台特有联动副作用（蚂蚁员工模式校验；锦成/寻梦固定只改**供货价**且不拨动同面板开关；寻梦“补货自动上架”须保持关闭，未关则零写拒绝）。
- **`UNKNOWN` 零猜测**：越过提交点后的任何异常或回读不符一律归为 `UNKNOWN / NEEDS_RECONCILIATION`，严禁二次盲写或仅凭超时释放写锁；优先走唯一自动 `RECONCILE`，不足时按停止证明走管理员零写兜底。
- **单一记账与权威**：Product Master、Platform Exposure（不受实物库存上限硬封顶）与 DB Physical Inventory 实物库存账本严格分离；**`DailyClosingService` 为按日结详细订单扣减实物库存的唯一销售入口**（蚂蚁在 19:00 执行，其他平台按各自能力配置时点；**P1 期间锦成/寻梦日结只导入观察、不扣实物库存**，Web 库存余额须标明不含非蚂蚁销量）。禁止恢复旧 20:00 Settlement/Summary 记账链或旧 `task_generation` 自动生成作业；Observation S4 不继承 Emergency S4 自动下架权限。
- **跨平台 CI、正式库保护与脱敏红线**：
  - 新增代码须保证 `Linux Core` 导入安全并通过 `MANIFEST.in` 与 `scripts/verify_packaging.py` 白名单审计；
  - **本机高危提醒**：开发机历史正式库位于工作区内 `D:\PRA project\data\runtime\pra_runtime.sqlite3`，在 `workspace-write` 沙盒中**物理可写**；未获明确授权严禁任何 Agent 读写该库（目标机 `base-dev-01` 将把正式库隔离在代码仓外的 `D:\PRA_Runtime\data\`）；
  - 凭据、完整 Review Token URL、本地生产配置、真实 Runtime 数据严禁进入 Git 或公开日志；**所有 UIA 控件树 fixture 必须脱敏（清除买家昵称、手机号、地址等敏感信息）后才可入库**。

---

## 4. 验证预算、文档治理与交付纪律（强制）

- **全量回归门禁**：**运行任何全量回归前，必须先向用户说明理由、预计耗时并取得本轮明确授权；未获授权严禁运行。** 全量回归包括未限定范围的完整 `pytest`、全仓 `ruff`/静态检查、系统冒烟、真机跨平台端到端矩阵及主动重跑远端 CI（用户请求中已明确要求完整验证时直接复用该授权）。
- **日常定向验证**：默认只运行直接受影响的测试文件与一级依赖——**测试文件超过 4 个、覆盖量超过总测试量 20%、或预计耗时超过 2 分钟，三项任一超出即视为扩大验证，须先申请授权**。涉及授权、事务、锁、日结或恢复时必须包含临时 SQLite 真实集成断言。单个失败用例修复前后默认最多各复跑一次，禁止重复运行碰绿。纯文档改动只做 UTF-8 编码回读、相对链接、`git diff --check` 与语义校验。
- **文档防膨胀纪律**：
  - `docs/project_current_status.md` 保持 <=100 行结构化看板，**仅在阶段、平台能力矩阵、blocker 或部署验收结论发生实质变化时就地更新**；
  - 路线图总表仅维护在 `docs/project_overview.md`，其他文档一行引用，不重复复制；
  - **严禁**在 `docs/plans/` 或状态页追加日记式多轮排错流水账；阶段收口后原过程计划移入 `docs/archive/`；
  - **严禁**移动或修改 `docs/evidence/task12/**`、`docs/evidence/task13/**`、`docs/reports/artifacts/task11/**` 哈希锁定证据的原字节；
  - 普通文本/Markdown/TOML 显式使用 UTF-8（无 BOM），CSV/TSV 使用 UTF-8-SIG，`.bat` 使用 ASCII + CRLF；含中文文件每批写后必须回读校验。
- **权限与汇报**：本地修改与验证不等于 `git push`、PR 合并、正式库迁移、`base-dev-01` 远端写操作或真机平台操作授权。汇报时结论先行、表达自然自包含（不夹杂未解释的内部推理缩写），如实区分单测、CI、隔离回放与实机运行证据，完成后即停止。
