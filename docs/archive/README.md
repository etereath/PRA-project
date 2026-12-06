# 文档归档索引（Archive）

本目录保存已被现役实现或最新产品边界替代、但仍保留决策溯源与阶段验收价值的历史文档。

**强制读取边界**：
1. 归档文档**不得**作为当前业务合同、架构职责、运行步骤或待办状态的依据；开发与审核 Agent 在常规会话中**默认不读取**本目录，仅在追溯特定历史决策或故障根因时按需查阅。
2. 现役主文档统一见 [文档索引](../index.md)，实时进度见 [当前状态](../project_current_status.md)，跨 Agent 开发契约见 [多 Agent 开发规格说明](../agent_development_spec.md)。
3. `docs/evidence/task12/**`、`docs/evidence/task13/**` 与 `docs/reports/artifacts/task11/**` 属于 Core CI 哈希锁定的脱敏验收证据，保留在原路径且严禁修改原字节。

---

## 1. 根级 `AGENTS.md` 历史版本

- [AGENTS_task13_5_pre_rebaseline_20260905.md](AGENTS_task13_5_pre_rebaseline_20260905.md)：Task 13.5 结束前原版。
- [AGENTS_task13_6_temporary.md](AGENTS_task13_6_temporary.md)：Task 13.6-3 原样归档版本（Git blob `3042a7555ee0ece0e65d09ef5290de44e870b632`）。
- [AGENTS_pre_p0_20261206.md](AGENTS_pre_p0_20261206.md)：2026-12-06 P0 文档治理与路线纠偏前的根级 `AGENTS.md` 原样快照（Git blob `6ffe9a315e0f318bafdf0b5a4566a69d068ad96b`）。

现役工作指令统一以根级 [AGENTS.md](../../AGENTS.md) 与 `.codex/config.toml` 为准。

---

## 2. P0 归档目录说明（2026-12-06 整理）

| 归档子目录 | 包含内容 | 归档与退役原因 |
|---|---|---|
| `shadowbot_pre_task12/` | Task 12 之前的单商品垂直切片探索、规范与文件队列初版验收流程（4 份） | 已被多商品批次合同、v4/v5 账本及后续 UIA 路线替代 |
| `legacy_root/` | 原仓库根目录散落的 `任务13_单平台商品上下架*.md`（3 份）与 `项目注意事项.md` | 早期阶段交接草稿，有效规则已并入业务合同与开发治理 |
| `legacy_doc_dir/` | 原 `doc/` 目录下的早期总览、Excel 字段说明、排错手册、验收清单及 `影刀PRA文档/*` | 旧双目录历史遗留；项目已在 P1 明确全面去影刀迁 Windows UIA |
| `superseded_specs/` | 原 `docs/` 顶层的 `business_decision_spec.md`、`ai_agent_integration_spec.md`、`clean_runtime_v17_rebuild.md`、`runtime_schema_v14_migration.md`、`sqlite_runtime_persistence_plan.md`、`review_token_implementation_plan.md`、`web_frontend_refresh_plan.md`、`mock_platform_sync_lab.md`、`task10_release_backup_rollback.md`、`运行与排错手册.md`、`阶段验收清单.md` | 早期迁移方案或已被重写覆盖的旧规范（如 20:00 双日界、旧 Agent 排除条款、v14/v17 过渡方案） |
| `task13_5_stopped/` | Task 13.5 全部阶段计划（`task13_5_*.md` 共 14 份）及 `prototypes/` 前端静态原型（7 份） | Task 13.5 已正式 `STOPPED / SUPERSEDED`，不再继续 7G |
| `task13_6_rebaseline/` | Task 13.6 重定基线过程计划（4 份）及草案、Open Decision Register、来源清单、平行吸收补充（5 份） | Task 13.6 已 `PASS` 收口，最终结论已沉淀至现役 `business_contract.md` 与架构职责文档 |
| `task13_7_slices/` | Task 13.7 已完成子切片计划（首纵切、`2A`～`3A`）、`F1/F2/F3` 膨胀过程记录、`MP-RO1` / 初版多平台 UIA 草案，以及 P0 重写前的状态页快照 `project_current_status_pre_p0_20261206.md` | 有效业务/架构规则已提炼入现役主合同与 P1 主计划；剥离过程调试流水账以消除上下文污染 |
