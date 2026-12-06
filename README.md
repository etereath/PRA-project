# PRA：家庭农场鲜切花多平台经营观察与纯 UIA 确定性执行系统

PRA 服务于约 10 人规模的家庭农场（实际管理者不超过 3 人），为鲜切花预测性销售提供**多平台持续观察、共享供给与结余核算、人工经营决策、纯 Windows UIA 确定性写执行与异常恢复闭环**。

- **当前交互入口**：仅通过服务端渲染的 **`Operations Web`（网页端）** 接入人工管理（核心入口：`/today`、`/management`、`/management/supply`、`/management/closing`、`/database/quality`、`/system`）；微信小程序为系统长期稳定运行后的远期方向。
- **目标生态定位**：在 Web 端稳定运行后，作为 [`etereath/farm-assistant-foundation-poc`](https://github.com/etereath/farm-assistant-foundation-poc) 的领域子项目运行，向上提供高可信度多平台经营数据，向下承接主项目派发的改价、上下架与可售量指令。
- **技术演进位置**：蚂蚁花团只读采集、供给与 19:00 历史日结扣库存已在 Schema v20 下完成原生 Windows UIA 切换；当前正推进 **P1：将全部平台写操作由影刀彻底迁移至原生 Windows UIA，并并行接入蚂蚁花团、锦成、寻梦的多平台读写与上下架能力**。实时进度见 [当前状态](docs/project_current_status.md)。

---

## 核心阅读入口

### 面向开发者与协作 Agent（必读入口）
1. [AGENTS.md](AGENTS.md) —— 根级硬边界、验证预算与权限纪律（Codex 配套项目配置见 [`.codex/config.toml`](.codex/config.toml)）
2. [Owner Product Boundary](docs/owner_product_boundary.md) —— 产品规模、单账号减法、去影刀迁 UIA 与主项目子系统边界
3. [当前阶段与验证状态](docs/project_current_status.md) —— 分平台能力矩阵与 P0→P4 实时位置
4. [多 Agent 开发规格说明](docs/agent_development_spec.md) —— 服务层解耦、UIA 读写安全契约与多 Agent 并行/桌面串行规范
5. [P1 实施主计划](docs/plans/p1_uia_migration_and_multiplatform_plan.md) —— 影刀退役、UIA 写执行迁移与多平台读写并行方案

### 业务与工程参考
- [产品定位与主路线图](docs/project_overview.md) | [当前业务合同](docs/business_contract.md)
- [目标职责与架构矩阵](docs/rebaseline/task13_6_target_responsibility_and_gap_matrix.md) | [开发范围与效率治理](docs/pra_development_scope_and_efficiency_governance.md) | [开发执行参考](docs/development_workflow.md)
- [完整文档索引](docs/index.md) | [Core CI 说明](docs/core_ci.md) | [历史归档说明](docs/archive/README.md)

---

## 本地开发与安全准则

- **环境与定向测试**：使用仓库虚拟环境 `.venv\Scripts\python.exe` 运行直接受影响的测试文件与 `ruff check`；超过 4 个测试文件、2 分钟或全量门禁须先取得授权。
- **桌面与生产保护**：真实 Windows 微信/UIA 桌面操作、正式库 `data/runtime/pra_runtime.sqlite3` 读写及部署启停均受严格授权门禁约束，多进程桌面操作必须遵守跨进程互斥协议。
- **凭据零泄漏**：平台登录凭据仅保存在部署机 Windows Credential Manager 或未跟踪的受控本地配置中；任何真实账号、密码、完整 Review Token URL、Webhook 或真实经营快照严禁进入 Git 或公开日志。
