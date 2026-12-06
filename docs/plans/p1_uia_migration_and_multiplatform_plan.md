# P1 实施主计划：去影刀迁 UIA、多平台读写并行与 `base-dev-01` 洁净迁移

角色：Active Execution Plan（P1 唯一现役施工主计划）。更新于 2026-12-06（吸收审查意见 B1–B5、Owner 裁决 D1–D6、本机/影刀盘点及 `base-dev-01` 实测环境）。
遵循规范：[Owner Product Boundary](../owner_product_boundary.md) | [多 Agent 开发规格说明](../agent_development_spec.md) | [业务合同](../business_contract.md) | [开发执行参考](../development_workflow.md)。

---

## 1. P1 核心目标与 Owner 裁决摘要（D1–D6）

P1 的总目标是在 **1～3 人家庭农场轻量前提** 下，彻底解除平台操作对影刀（ShadowBot）的运行时依赖，并行打通 **蚂蚁花团、锦成、寻梦** 三平台纯 Windows UIA 读写与上下架能力，并在 **P1 出口无历史数据洁净迁移至最终部署机 `base-dev-01`**，为 **P2 直接在 `base-dev-01` 上通过 Web 稳定运行** 铺平道路。

**已冻结的 6 项核心裁决（完整条款见 [Owner Boundary §6](../owner_product_boundary.md#6-2026-12-06-owner-裁决记录d1d6)）**：
- **D1**：采用**方案 A**——新建单一纯 UIA 写 Worker 直接替换影刀 Worker，沿用既有文件队列协议与 `SUBMIT_INTENT_RECORDED` 阶段边界；`(platform_name, action_type)` 分派表置于 Worker 内部，`TaskExecutionCoordinator` 不改；请求增加**可选向后兼容** `executor_kind` 字段（缺省等价 `"SHADOWBOT"` 且不改旧哈希，UIA 写请求为 `"WINDOWS_UIA"`）。
- **D2**：锦成与寻梦 `UPDATE_PRICE` 固定只改**供货价**（回读允许平台售价派生重算白名单），不新增可选价格字段。
- **D3**：寻梦“补货自动上架”开关保持关闭且 PRA 绝不拨动，开启则零写拒绝；补货回读通过且仍下架后，采用**方案 (a)**——经 Web 快捷入口由管理员人工发起普通 `SET_ONLINE` 任务二次确认（不复活旧自动 `task_generation` 作业，不新增依赖表）。
- **D4**：P1 期间锦成与寻梦历史日结**只导入观察、不扣实物库存**，Web 实物库存余额显式标注“不含锦成/寻梦销量”。
- **D5**：本机影刀停用新分派并**冷备至 P2 冻结**（不自动回退，仅负责人手动切换且须重验），代码层物理清理放 P2 出口；**`base-dev-01` 零影刀部署**。
- **D6**：**无需保留本机历史数据**。`P1-1` 完成后在 `base-dev-01` 做单平台环境预检；`P1-5` 在 `base-dev-01` 执行洁净建机冷启动，直接在 `base-dev-01` 开展 P2 稳定运行。

---

## 2. 批次拆解与并行轨道（`P1-0` ～ `P1-5`）

代码开发与脱敏控件树回放单测可按轨道并行推进（共享文件与 Schema 版本号由主协调 Agent 统一收口）；真机微信桌面验证按 [实机窗口 SOP](../development_workflow.md#8-实机验证窗口-sop防桌面焦点冲突) 严格串行。

| 批次 | 轨道归属 | 核心交付内容 | 验收出口（AC） |
|---|---|---|---|
| **P1-0** | **共用底座（先行）** | **锁层级 + 单一 UIA 写 Worker 框架**：<br>1. 统一 `Local\PRA.Desktop.UIA.v1` 内核互斥锁（并将既有 `app/uia_process.py` 的 `MP-RO1` 互斥锁迁入同一桌面锁；固定 `业务写锁 DB → UI 租约 DB → 桌面 Mutex` 顺序；等锁不持 DB 写事务；`WAIT_ABANDONED` 仅触发常规首页锚点复位；验证码等待期间保持持锁零键鼠输入且持续刷新 Worker 心跳，避免触发 Watchdog 30 秒失联误判）与 kill-on-close 有界子进程；<br>2. 落地单一 UIA 写 Worker（消费既有文件队列，内含按 `(platform_name, action_type)` 默认禁用的显式注册表，与冷备影刀抢同一队列停止锁；不改动已冻结的影刀旧 Worker，手动回切冷备仅按 SOP 确认队列排空与零写锁）；<br>3. 请求契约补可选 `executor_kind` 字段；补齐微信/WMPF 版本遥测与写前结构锚点自检（版本变化只告警不硬锁写） | 双进程争用、父进程强杀、超时、`WAIT_ABANDONED` 锚点复位、验证码 10 分钟持锁且心跳不断均通过定向集成验证；Core CI 全部历史 Task 12/13 哈希证据测试不破坏；未知/未启用 `(platform, action)` 启动前拒绝；`Linux Core` 与 `verify_packaging` 全绿 |
| **P1-1** | **轨道 A：蚂蚁写 UIA 化 + `base-dev-01` 隔离预检** | **发布端去影刀前提 + 蚂蚁 5 类写/对账动作纯 UIA 化**：<br>1. **发布端前置补齐**：`ExecutionAuthorization` 在 `executor_kind="WINDOWS_UIA"` 时解除对 `SHADOWBOT_APPLET_URI` 的强校验；在 `app/enums.py` 与授权白名单补齐 `UPDATE_EXPOSURE`；将 `SET_ONLINE`/`SET_OFFLINE`/`UPDATE_EXPOSURE` 统一并入既有 `continuations.accept()`（移除重复的同步 `v5_publish` 分支，不新建恢复状态机）；<br>2. 复用 12-03 已验新版「员工账号」UIA 登录链与本机 `test2` 已盘点的 65 个 MSAA/UIA 元素蓝图，覆盖**上架中**与**待上架**两套独立弹窗，实现 `UPDATE_PRICE`、`SET_ONLINE`、`SET_OFFLINE`、`UPDATE_EXPOSURE` 与 `RECONCILE`，显式界定提交点（`SUBMIT_INTENT_RECORDED`）与二次确认提示文本核对；<br>3. **`base-dev-01` 单平台隔离预检**：在 `D:\PRA_Runtime\` 用 `cpython-3.11.16` 建独立 venv + 系统 `pwsh 7.6.10` + 登录 `Weixin 4.1.13.12` + 核对电源不休眠/不息屏 + 使用**隔离临时库**跑通蚂蚁纯 UIA 读写冒烟与 `tailscale serve`（预检结论与 `P1-5` 正式冷启动结论分列） | 离线回放覆盖旧值漂移零写、意外弹窗中止、验证码续跑、批量写中途 `UNKNOWN` 后剩余项零写中止与唯一 `RECONCILE`，以及零 `SHADOWBOT_APPLET_URI` 授权交接单测；受控实机完成全部 5 动作独立回读；本机影刀保持停用冷备；`base-dev-01` 隔离预检报告记录 `Weixin 4.1.13.12` 兼容性与断开远程后 30 分钟连续采样通过 |
| **P1-2** | **轨道 B1：锦成读写闭环** | **锦成正式接入与纯 UIA 写执行**：<br>1. 先交付 `platform_product_identity` 规范、唯一性证明与 Runtime 映射导入（不唯一商品永久禁写）；<br>2. 基于已有 Full 原型（21 卡+尾标）与 `JINCHENG_RECONCILED` 对账，重做并闭环 **Light 正式完整性证明**（解决无尾标与售罄覆盖问题），接入正式 Automation 宿主；历史日结**只导入观察、不扣库存（D4）**；<br>3. 实现纯 UIA `UPDATE_PRICE`（固定只改**供货价**，白名单允许平台售价派生重算）、`SET_ONLINE`、`SET_OFFLINE`、`UPDATE_EXPOSURE`、`RECONCILE` | 同一隔离 Runtime 中完成锦成商品观察、Light/Full 与历史日结导入及幂等重放；写执行器提交前后核对「退货转代卖」开关零拨动，防范整表提交回写旧库存/媒体，正确区分「待激活」与「售罄≠下架」，完成写前比对与独立回读 |
| **P1-3** | **轨道 B2：寻梦读写闭环** | **寻梦正式接入与防联动纯 UIA 写执行**：<br>1. 先交付 `platform_product_identity` 规范、唯一性证明与 Runtime 映射导入；<br>2. 基于 [寻梦探索报告](../reports/xunmeng_platform_discovery_20261005.md) 补齐商品完整列表、非空今日销售统计与场次普通订单（显式过滤待付款/已取消及代卖订单）；历史日结**只导入观察、不扣库存（D4）**；<br>3. 实现纯 UIA `UPDATE_PRICE`（只改**供货价**）、`SET_ONLINE`、`SET_OFFLINE`、`UPDATE_EXPOSURE`、`RECONCILE` | 拒绝未付款/已取消与代卖订单混入有效销量；写执行器提交前后核验「补货自动上架」与「退货转代卖」开关均未拨动；检测到「补货自动上架」开启时零写拒绝并通知人工关闭；`UPDATE_EXPOSURE` 回读仍为下架后经 Web 快捷入口走人工 `SET_ONLINE` 二次确认（D3） |
| **P1-4** | **多平台授权与组合层** | **两阶段出口（授权前置 + 组合后置）**：<br>1. **出口 A（须先于 `P1-2/P1-3` 首次实机写完成）**：服务层多平台授权 DTO 与 `ExecutionAuthorization` 接线（确保新平台写验收统一走正式授权，禁止绕过授权直写）；<br>2. **出口 B（可随平台闭环推进）**：在服务层与 `Operations Web` 汇总展示三平台实时销量、商品状态/价格/可售量与来源健康度（Supply/Carryover 全局只算一次，Exposure 按平台独立），Web 实物库存余额显式标注“不含锦成/寻梦销量”；新平台 Emergency S4 自动下架默认关闭（蚂蚁 Emergency 迁 UIA 单独验收） | 单平台观察过期或失败不连坐其他平台且不补零；跨平台同名花材精确映射不串平台写；三平台人工授权与结果回读在 Web 端完整可见 |
| **P1-5** | **目标机 `base-dev-01` 洁净迁移上线（P1 出口）** | **零影刀洁净建机与冷启动（不迁历史数据，D6）**：<br>1. 更新 `base-dev-01` 代码至合并后的纯 UIA 稳定发布版本，将运行目录完全隔离在 `D:\PRA_Runtime\`（`data/`、`queue/`、`logs/`、`backups/`、`venv/`）；<br>2. 执行显式路径洁净冷启动：`pra init-runtime-db --runtime-db D:\PRA_Runtime\data\pra_runtime.sqlite3`（Web、宿主与队列服务统一指向同一库址）→ 录入当前在售花材 Product Master 与三平台 `VERIFIED` 映射 → 按实盘做一次实物库存初始入库 → 启用主数据与库存 `DB_AUTHORITY` 及 F3 时间策略/首个日结扣账日 → 在本机 Credential Manager 录入凭据；<br>3. 配置基于系统 `pwsh 7.6.10` + `D:\PRA_Runtime\venv` 的计划任务（绝不引用 Codex 临时目录）与 `tailscale serve` HTTPS 入口（供管理者手机/网页及后续 `fa-core-01` 访问） | `base-dev-01` 零影刀正式冷启动验收通过（独立于 `P1-1` 隔离预检）：三平台 UIA 只读定时采集、蚂蚁日结实扣库存且同日重放不重复扣减、Web 人工改价/上下架/可售量回读、断开远程后桌面持续存活与 Tailscale HTTPS 访问均通过；本机旧影刀保持停用冷备；正式移交 **P2 长期稳定运行验收** |

---

## 3. P1-0 启动前与迁移前实机检查清单（基于 2026-12-06 实测）

1. **工程准入（P0 收口后立即具备）**：本 P0 修订提交通过定向测试与远端 `Windows Core` / `Linux Core` CI 后合入 `main`，再从 `main` 切出 P1 并行轨道分支。
2. **本机实态已清点**：开发机影刀队列与写锁已全部为空（`0/0/0`），无需复杂在线排空（未来如人工切回冷备须现场复核排空与零写锁）；开发机实机调试一律遵循 [实机窗口 SOP](../development_workflow.md#8-实机验证窗口-sop防桌面焦点冲突) 且使用隔离库，严禁触碰工作区内 `data/runtime/pra_runtime.sqlite3`。
3. **`base-dev-01` 已核实的 4 项环境约束**（`P1-1` 预检直接落实）：
   - 避开已损坏的全局 `python`/`python3` trampoline（`os error 448`），显式基于 `C:\Users\etere\AppData\Roaming\uv\python\cpython-3.11.16-windows-x86_64-none\python.exe` 创建 `D:\PRA_Runtime\venv`；
   - 计划任务使用 `C:\Program Files\PowerShell\7\pwsh.exe`（7.6.10），数据目录放 `D:\PRA_Runtime\`（`D:` 剩 69.5 GB，避免挤占仅剩 19.8 GB 的 `C:`）；
   - 登录 `Weixin 4.1.13.12` 并预热三家小程序验证 UIA 控件树，确认交流电电源策略“从不睡眠 / 从不关闭显示器”；
   - 核实 `SessionId=1` 既有 `Farm_Assistant` / `hermes` 后台 Python 进程不抢占微信桌面焦点。

---

## 4. P2 冻结出口预留（影刀物理删除清单）

按 D5 裁决，P1 不删影刀代码；待 **P2 在 `base-dev-01` 稳定运行冻结时** 一次性清理：`shadowbot/` 目录、`app/services/shadowbot_*` 中仅服务影刀宿主的死代码、过渡期 4 份影刀运维文档归档、`scripts/verify_packaging.py` 的 `--scan-dir shadowbot`、`scripts/run_linux_core_tests.py` 的 `test_shadowbot_` 排除规则与 `MANIFEST.in` 的 `prune shadowbot`。
