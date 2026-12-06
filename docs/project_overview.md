# PRA 产品定位与主路线图

角色：Canonical / Project Charter and Master Roadmap（项目阶段表的唯一维护处）。具体实时状态见 [当前状态](project_current_status.md)，产品硬边界与 D1–D6 裁决以 [Owner Product Boundary](owner_product_boundary.md) 为准。

---

## 1. 产品目标与角色定位

PRA 为约 10 人规模家庭农场（管理者 1～3 人）的鲜切花预测性销售提供**轻量多平台持续观察、人工经营决策、纯 Windows UIA 确定性执行与异常恢复闭环**：

1. **当前唯一人机入口（`Operations Web`）**：人类管理者通过服务端渲染的网页端看数、录供给与结余、决策并授权改价/上下架/可售量、处理异常与复核；后端保持 `app/services/*` 结构化 DTO 与 HTML 视图严格解耦。
2. **最终运行主机（`base-dev-01`）**：开发在本机完成，彻底脱离影刀后直接洁净迁移至 24×7 常驻的 Windows 主机 `base-dev-01`（Tailscale 内网直连），**零影刀、不迁历史脏数据**，通过 `tailscale serve` 提供安全 HTTPS 网页访问。
3. **目标生态定位（`farm-assistant-foundation-poc` 子项目）**：在 `base-dev-01` 上稳定运行后，作为主项目 [`etereath/farm-assistant-foundation-poc`](https://github.com/etereath/farm-assistant-foundation-poc)（同网 `fa-core-01`）的领域子系统，向上提供多平台经营数据，向下承接改价、上下架与可售量指令。
4. **远期方向（微信小程序）**：仅待多平台经营与主项目联动长期稳定运行后再按需建设。

---

## 2. 阶段演进与主路线图（P0 → P4）

### 已完成基线（Task 12 ～ Task 13.7-F3）
- **安全内核与控制面（已合入 `origin/main`）**：单品人工决策、持久交接（`TaskExecutionCoordinator`）、文件队列阶段落盘与写锁、写前比对/写后回读、唯一 `RECONCILE`、`S1` UNKNOWN 零写收口、`S2` 授权身份解耦、`2D` 队列连续性、Runtime 主数据/映射权威与 `3A` Exposure 解耦。
- **蚂蚁花团 UIA 只读切换与多平台基础（已合流至 P0）**：完成蚂蚁 18:00–00:00 明日备货、00:00–18:00 今日供应、Light/Full 列表扫描、19:00 历史日结扣库存与旧 20:00 结算链退役（Schema v20）；完成锦成 Full 商品卡原型实读、历史日结组汇总对账（注：锦成正式 Light 验收尚未通过）及三平台独立采样原型。

### 现役推进主序（唯一权威路线表）

| 阶段 | 阶段名称 | 核心交付范围与出口标准 |
|---|---|---|
| **P0** | **基线合流与文档治理重构** | 合流 `F3` 与 `锦成/MP-RO1`；归档退役文档与过程长日志；固化 D1–D6 裁决、多 Agent 规格、`.codex/config.toml`、`base-dev-01` 迁移方案及 `PRA_ENV` fail-closed 修复 |
| **P1** | **去影刀迁 UIA + 多平台读写并行 + `base-dev-01` 洁净迁移** | `P1-0` 统一 `Local\` 桌面互斥锁与文件队列 UIA 写 Worker 框架；`P1-1` 蚂蚁 5 类写/对账动作纯 UIA 化并停用影刀分派 + **`base-dev-01` 单平台环境预检**；并行推进 `P1-2`（锦成）与 `P1-3`（寻梦）读写与供货价/上下架/可售量纯 UIA 实现；`P1-4` 多平台组合查询；`P1-5` 在 **`base-dev-01` 执行无历史数据的洁净建机与冷启动**（详见 [P1 主计划](plans/p1_uia_migration_and_multiplatform_plan.md)） |
| **P2** | **`base-dev-01` 上 Web 端多平台稳定运行与版本冻结** | 直接在 `base-dev-01` 纯 UIA 运行态上通过 `Operations Web`（经 Tailscale HTTPS）投入日常多平台经营；验证连续多日跨日采集、自然日结扣账、多平台改价/上下架/可售量回读、验证码人工接管与异常恢复；签字明确多平台库存扣减边界并完成版本冻结及 P2 出口影刀代码物理清理 |
| **P3** | **`farm-assistant-foundation-poc` 子项目双向接入** | 基于无状态服务端 JSON API（服务端鉴权 + 幂等键）封装 Read Facade（供数）与 Command Intake Facade（承接改价/上下架/可售量指令），明确上游主体授权边界并与 `fa-core-01` 完成联调 |
| **P4** | **微信小程序客户端（远期）** | 待多平台经营与主项目联动长期稳定后，复用 P3 同一套后端 API 与安全边界按需落地 |

---

## 3. 核心能力交付核对表

| 能力域 | 目标形态 | 关键验收准则 |
|---|---|---|
| **多平台持续观察** | 纯 Windows UIA 定时/按需采集（蚂蚁、锦成、寻梦），共用 `Local\PRA.Desktop.UIA.v1` 桌面互斥 | 明确日期/场次、覆盖范围、尾标或对账证明与观察时间；缺失保留未知，绝不静默补零或跨口径相加 |
| **共享供给与分平台组合** | 农场 Supply（预测→采收→包装）与 Carryover 全局共享只算一次；Exposure 按平台独立 | 多平台可售量由人工独立设定，不受实物库存上限硬封顶，也不改写实物库存账本 |
| **确定性 UIA 写执行** | 单一 UIA 写 Worker 复用既有文件队列协议与阶段落盘，彻底无影刀运行依赖 | 强制验证窗口/商品身份、比对 `expected_old`、只改供货价、不拨动同面板开关、提交前零写失败与提交后 `UNKNOWN→RECONCILE` |
| **历史日结与唯一记账** | `DailyClosingService` 为唯一销售扣减入口（蚂蚁 19:00，他平台按能力配置） | **P1 期间锦成/寻梦日结只导入不扣账**，Web 余额标注不含非蚂蚁销量；P2 冻结前签字决定是否启用多平台扣减或维持仅扣蚂蚁 + 手工盘点 |
| **主项目协同接口** | 面向 `farm-assistant-foundation-poc` 提供 Read / Command 双向标准契约 | 外部指令与网页端共用同一套业务校验、写锁、队列回执与恢复基础设施 |
