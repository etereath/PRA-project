# PRA Owner Product Boundary（产品与架构硬边界）

角色：Canonical / Owner Product Boundary & Accepted Override。更新于 2026-12-06（P0 终版，吸收审查裁决 D1–D6 与 `base-dev-01` 迁移规划）。

本文记录负责人对 PRA 真实使用场景、系统定位、技术栈迁移方向与复杂度预算的最高优先级裁决。若其他文档、历史计划或早期评审意见与本文冲突，一律以本文为准；已发生的历史实现与验收证据保留其当时版本身份，不追溯改写。

---

## 1. 真实使用场景与系统定位

PRA 是面向约 **10 人规模家庭农场**（实际使用系统的管理者 **1～3 人**）的轻量鲜切花多平台经营观察、人工决策、确定性执行与恢复系统，**不是**面向外部企业市场的多租户 SaaS 或通用 ERP。

### 1.1 外部入口与生态定位

1. **当前阶段唯一人机入口：`Operations Web`（网页端）**
   - 在多平台纯 UIA 闭环稳定运行前，人类管理者仅通过服务端渲染的 `Operations Web` 查看经营事实、录入供给与结余、下达并授权改价/上下架/可售量指令、处理异常与复核。
   - **微信小程序属于远期方向（P4），绝非当前阶段的交付缺口或阻塞项**。当前只需保持“业务逻辑、鉴权、幂等与状态流转全部下沉在 `app/services/*` 结构化 DTO 层，`operations_web` 只做薄视图转发”的解耦边界，待系统长期稳定运行后再评估小程序接入。
2. **目标生态角色：`farm-assistant-foundation-poc` 的领域子项目（P3）**
   - PRA 稳定运行后作为主项目 [`etereath/farm-assistant-foundation-poc`](https://github.com/etereath/farm-assistant-foundation-poc)（核心节点位于同一 Tailscale 网 `fa-core-01`）的鲜切花平台经营子系统，承担两项职责：
     - **向上供数（Data Provider）**：输出带观察时间、新鲜度、覆盖范围、可信度/健康等级（S0–S4）与来源引用的多平台结构化经营数据；
     - **向下承接指令（Command Executor）**：接收主项目派发的跨平台改价（`UPDATE_PRICE`）、上架（`SET_ONLINE`）、下架（`SET_OFFLINE`）及可售量（`UPDATE_EXPOSURE`）指令，经 PRA 同一套确定性安全链执行并返回终态回执（上游主体权限范围及风险增加类指令是否强制人工二次确认，在 P3 联调前由负责人显式裁决）。

### 1.2 自动化执行栈与目标部署机边界

- **全面迁移至公开原生 Windows UIA**：由于影刀主界面、元素库（`selectorsV2.xml`）与设计器缓存无法由 AI 自治维护，**P1 将所有平台操作（只读采集、改价、上下架、可售量修改与对账）迁移至原生 Windows UIA**；开发机既有影刀仅停止分派并**冷备至 P2 冻结**（物理代码清理在 P2 出口执行），**目标部署机 `base-dev-01` 零影刀部署**。
- **最终运行主机与洁净迁移**：本机仅为开发机；最终运行主机为 Windows 主机 **`base-dev-01`**（Tailscale/SSH 别名 `basedev-win`）。迁移安排在 **P1 → P2 交界处（P1-1 后先做单平台环境预检，P1-5 完成洁净建机切流并直接在 `base-dev-01` 跑 P2 稳定运行）**，**不需要保留本机历史业务数据**，运行目录物理隔离于代码仓之外（`D:\PRA_Runtime\`）。

---

## 2. 复杂度预算与单账号减法（强制）

新增任何数据库表、持久字段、Service、常驻进程、Queue、状态机、blocker 作用域或认证层前，必须先回答：

> **如果今天不加它，在当前 1～3 名管理者使用的家庭农场真实经营中会发生什么具体事故？现有 Task / operation / attempt / write lock / Importer / Coordinator / Review 为什么不能承担？**

无法给出真实具体事故证明的“防御性过度设计”或“企业级规范”，一律禁止施工：

- **单平台单受控账号**：一个 PRA 实例中每个销售平台只使用一个受控经营账号。历史表中的 `account_id` 仅作内部兼容字段保留，严禁扩散到业务合同、UI、qualification、blocker 或外部 API。
- **不建页面/会话身份证明层**：不建设 `active session/account binding`、`page identity proof`、`platform session attestation` 或同平台多账号隔离。真实写安全由 **目标平台窗口定位 + 商品身份匹配 + 写前实读与 `expected_old` 比较 + 单次动作提交 + 独立写后回读** 保证。
- **不建重型企业治理体系**：不建设多租户、企业 IAM/SSO、组织目录、mTLS、Review 认领（claim）/转交或值班升级；不额外建设跨进程“人工接管调度暂停状态机”或按无害微信小版本号字符串熔断写入的机制。

---

## 3. 四类经营事实严格分离

系统设计与评审不得要求以下四类对象处处同时完美才允许日常经营继续：

1. **Human / Upstream Decision（当前经营决定）**
2. **Execution Responsibility（执行责任）**
3. **Current Platform Fact（当前平台事实）**
4. **Historical Evidence（历史证据）**

允许合法存在：`历史 side effect = UNKNOWN`、`旧 one-shot 执行责任 = CLOSED`、`当前平台事实 = QUALIFIED`、`新经营决定 = 正常创建与授权执行`，严禁伪造历史成败。

---

## 4. 不可削弱的安全内核

- 最终确认后的 **durable handoff**、长期后台协调者（`TaskExecutionCoordinator`）及既有文件队列阶段文件（`SUBMIT_INTENT_RECORDED`）与副作用账本；
- 真实平台写铁律：**写前读取 → 比较 `expected_old` → 单次动作提交 → 独立写后回读**；锦成与寻梦 `UPDATE_PRICE` 固定只改**供货价**；寻梦“补货自动上架”开关须保持关闭且 PRA 绝不拨动，未关则提交前零写拒绝；
- `UNKNOWN` 不猜测、不二次盲写，最多一次自动 `RECONCILE`，不足时走有停止证明的管理员零写兜底，严禁仅凭超时释放写锁；
- 当前合格事实已满足目标且无活动写责任时，本地原子收口为 `ALREADY_APPLIED`；
- 服务端认证、CSRF（Web）、幂等键校验、凭据零泄漏与 UIA fixture 脱敏入库；
- `platform_name + platform_product_identity → internal_sku` 显式映射，以及 Product Master、Platform Exposure 与 DB Physical Inventory 三者严格分离；
- **`DailyClosingService` 为按日结详细订单扣减实物库存的唯一销售入口**（蚂蚁 19:00 执行，其他平台按各自能力配置时点；P1 期间锦成/寻梦日结只导入观察不扣账）。F3 已退役的旧 20:00 Settlement/Summary 记账链与旧自动 `task_generation` 作业永久停用。

---

## 5. 阶段演进总览

完整阶段划分（**P0 → P1 → P2 → P3 → P4**）与各阶段出口标准统一维护于 [产品定位与主路线图](project_overview.md#2-阶段演进与主路线图p0--p4)，本文不重复展开。

---

## 6. 2026-12-06 Owner 裁决记录（D1–D6）

| 编号 | 议题 | 正式裁决 |
|---|---|---|
| **D1** | UIA 写执行分派方式 | **方案 A**：新建单一纯 UIA 写 Worker 直接替换影刀 Worker，沿用现有文件队列协议（`inbox → working/phase → results → Importer/Watchdog/围栏`），`(platform_name, action_type)` 分派表置于 Worker 内部；`TaskExecutionCoordinator` 仅透传 `executor_kind` 并统一跟踪 v4/v5 持久交接（Schema v21），不承载具体平台执行分派。请求新增**可选向后兼容** `executor_kind` 字段（缺省等价 `"SHADOWBOT"` 且不改旧哈希，UIA 写请求显式为 `"WINDOWS_UIA"`） |
| **D2** | 锦成 / 寻梦改价字段 | 固定只改**供货价**（由平台能力配置锁定，不新增可选价格维度） |
| **D3** | 寻梦“补货自动上架”处理 | 平台开关保持关闭，PRA 从不拨动；若检测到开启则零写拒绝并通知人工关闭。补货回读成功且仍为下架后，走**Web 端人工发起普通 `SET_ONLINE` 任务并二次确认**（不复活已退役的自动 `task_generation` 作业，不新增依赖表） |
| **D4** | 锦成 / 寻梦历史日结 | P1 期间**只导入观察、不扣实物库存**，Web 库存余额显式标注不含非蚂蚁销量；P2 冻结前由负责人签字决定接入多平台扣减合同或书面接受仅扣蚂蚁 + 手工盘点校准 |
| **D5** | 影刀退场与冷备边界 | P1 停用新分派，**仅本机（开发机）保留影刀冷备至 P2 冻结**（不自动回退，仅负责人手动切换且须重验），物理代码删除在 P2 出口执行；**最终部署机 `base-dev-01` 零影刀部署** |
| **D6** | `base-dev-01` 迁移节点 | **无需保留历史数据**。`P1-1` 完成蚂蚁纯 UIA 后在 `base-dev-01` 做单平台环境预检；`P1-5` 在 `base-dev-01` 完成洁净初始化与冷启动，直接在 `base-dev-01` 执行 P2 稳定运行与版本冻结 |
