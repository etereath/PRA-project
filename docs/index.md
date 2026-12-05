# PRA 文档索引与角色路由

本页仅维护现役文档路径、主题与权威角色，**不复制项目进度、验收结论或待办清单**。实时阶段与分平台能力状态统一见 [当前状态](project_current_status.md)。

---

## 1. 核心权威文档（Canonical）

| 主题 | 文档路径 | 权威角色 |
|---|---|---|
| Agent 根级入口与硬红线 | [AGENTS.md](../AGENTS.md) / [`.codex/config.toml`](../.codex/config.toml) | 权限门禁、验证预算与最小启动入口 |
| 产品规模、单账号与路线硬边界 | [Owner Product Boundary](owner_product_boundary.md) | 最高优先级产品裁决（覆盖历史冲突条款） |
| 实时阶段与分平台能力看板 | [当前状态](project_current_status.md) | 唯一进度与状态维护页 |
| 产品总览与 P0→P4 主路线图 | [产品定位与主路线图](project_overview.md) | 阶段演进与外部生态定位 |
| 业务语义与数据权威 | [当前业务合同](business_contract.md) | 供给、销量承诺、Exposure、跨日日结与恢复语义 |
| 跨 Agent 架构与 UIA 开发规范 | [多 Agent 开发规格说明](agent_development_spec.md) | 三层解耦、纯 UIA 读写契约、多 Agent 并行与子项目接口准则 |
| 模块职责与架构交接矩阵 | [目标职责与架构矩阵](rebaseline/task13_6_target_responsibility_and_gap_matrix.md) | 组件宿主、IG 门槛与权威切换原则 |
| 开发范围与文档防膨胀治理 | [开发范围与效率治理](pra_development_scope_and_efficiency_governance.md) | WHY / WHEN（复杂度预算、门禁时机、文档 SSOT 规则） |
| 日常开发、验证与提交流程 | [开发执行参考](development_workflow.md) | HOW（接口适配、跨平台检查、定向测试、编码校验） |

---

## 2. 现役实施计划与平台探索依据

- [P1 实施主计划：全面去影刀迁 UIA 与多平台读写并行开发](plans/p1_uia_migration_and_multiplatform_plan.md) —— 当前唯一现役施工主计划
- [锦成供应商平台 UIA 探索报告](reports/jincheng_platform_discovery_20261005.md) —— 锦成 E01～E22 页面结构、扫描耗时与多价格口径依据
- [寻梦供应商平台 UIA 探索报告](reports/xunmeng_platform_discovery_20261005.md) —— 寻梦 X01～X24 页面结构、场次订单与库存/代卖面板依据
- [UIA 与影刀选型对比报告](reports/uia_vs_shadowbot_comparison_20261005.md) —— 全面迁移至原生 Windows UIA 的工程决策依据
- [独立跨平台 UIA 销售采样说明](uia_sales_recorder.md) —— `pra-sales-recorder` 命令行、桌面互斥与本地快照格式说明

---

## 3. 工程、安全与运维参考

- **CI 与测试门禁**：[Core CI 说明](core_ci.md) | [系统冒烟测试](system_smoke_test.md) | [指定 SHA 历史实现映射](rebaseline/task13_6_current_implementation_map.md)
- **运行时与存储**：[运行环境变量](runtime_environment_variables.md) | [SQLite 并发与事务](sqlite_concurrency.md) | [Web 安全边界矩阵](web_security_boundary_matrix.md) | [Web 中文化与展示规范](web_localization_display_spec.md)
- **通知与移动复核**：[通知 Outbox](notification_outbox.md) | [Mobile Review Token 规范](mobile_review_token_spec.md) | [移动复核原子事务](mobile_review_atomic_transaction.md)
- **规则与主数据输入**：[库存输入与权威说明](product_inventory_input_spec.md) | [价格规则输入](price_rule_input_spec.md) | [上下架规则输入](listing_rule_input_spec.md) | [业务规则评估框架](business_rule_evaluation_framework.md) | [规则脚本开发指南](business_rule_script_development_guide.md) | [产能计划输入](capacity_plan_input_spec.md) | [冷库输入](cold_storage_input_spec.md)
- **UI 列表与可复用经验**：[任务 12/13 列表加载与安全经验](shadowbot_task12_task13_reusable_lessons.md) | [任务 12 可复用资产](task12_reusable_assets.md)
- **P1 过渡期保留（UIA 写切流后退役）**：[核心 wheel 与部署边界](core_wheel_shadowbot_deployment.md) | [文件队列运行手册](shadowbot_file_queue_operations.md) | [价格快照与改价对接](shadowbot_listing_status_integration.md) | [人工可读报告模块](shadowbot_markdown_report.md)

---

## 4. 历史报告、锁定证据与归档目录

| 目录 / 范围 | 角色与读取规则 |
|---|---|
| `docs/evidence/task12/**`、`docs/evidence/task13/**`、`docs/reports/artifacts/task11/**` | Core CI 哈希锁定的脱敏实机验收证据，**严禁移动路径或修改任何字节** |
| `docs/reports/task12_*`、`task13_*`、`task13_6_*`、`task13_7_1_*` | 各历史阶段绑定固定 SHA 的验收与修复报告，按历史事实保留，不代表当前待办 |
| [历史归档目录（`docs/archive/`）](archive/README.md) | 已退役方案、旧根目录/`doc/` 遗留文件、Task 13.5 停止计划及 13.6/13.7 过程文档；常规开发默认不读取 |
