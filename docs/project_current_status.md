# PRA 当前阶段与验证状态

角色：Current Status；项目实时状态、分平台能力矩阵与当前风险的唯一维护页（保持 <=100 行）。仅在阶段切换、能力矩阵变化、blocker 或验收结论发生实质变化时就地更新；阶段路线总表见 [产品定位与主路线图](project_overview.md#2-阶段演进与主路线图p0--p4)，P0 前历史流水账归档于 [archive/task13_7_slices/](archive/task13_7_slices/project_current_status_pre_p0_20261206.md)。

更新日期：2026-12-07（P1 全部代码与实机收口、`base-dev-01` 零影刀冷启动验收通过，正式转入 P2 分阶段稳定运行）。

---

## 1. 当前总体位置与主机实态

- **代码主干（`main@8985562`）**：已完成 P0（PR #71）及 P1 全部工作包（PR #72–#78，全部经远端 `Linux Core` + `Windows Core` 双绿合入，最新运行 `47785233740`），含统一桌面锁 `Local\PRA.Desktop.UIA.v1`、单一纯 UIA 写 Worker、蚂蚁/锦成/寻梦三平台纯 UIA 读写、三平台组合 Web 展示及 Win11 后台激活加固（`AttachThreadInput`）。
- **生产运行机（`base-dev-01` / SSH `basedev-win` / Tailscale HTTPS `https://base-dev-01.tail3cc047.ts.net`）**：
  - **零影刀洁净隔离部署**：代码位于 `D:\PRA_Runtime\app`（`main@8985562`），独立 venv `D:\PRA_Runtime\venv`（`cpython-3.11.16`），唯一正式库 **`D:\PRA_Runtime\data\pra_runtime.sqlite3`**（Schema v21，WAL + FK，位于代码仓外），队列 `D:\PRA_Runtime\queue`，凭据存 Session 1 Credential Manager。
  - **初始业务口径（Owner 2026-12-07 授权）**：录入 `艾莎` 与 `卡布奇诺` 共 10 个 A–E 级 SKU（不含 `紫霞仙子`）；主数据与实物库存均已切至 **`DB_AUTHORITY`**（10 SKU 初始库存全为 `0`，水位 `2026-12-07`）；已启用 `CN_SINGLE_TRADE_DAY_F3`（首个 19:00 实扣日结日 **`2026-12-08`**）；按分阶段上线策略**当前仅启用蚂蚁花团供应商**，待稳定后逐步开启锦成、寻梦。
  - **常驻服务与验收结果**：4 个 Session 1 计划任务（`\PRA\PRA-OperationsWeb`、`PRA-QueueServices`、`PRA-AutomationHost`、`PRA-UiaWriteWorker`）均 `Running`，零影刀进程，4 份 `.err.log` 均为 `0 bytes`，Tailscale HTTPS `Secure` Cookie 登录及全部受保护页面 HTTP 200；实机完成蚂蚁定时观测、飞书通知及 Web 端授权 `UPDATE_EXPOSURE` 写/回读复原闭环（`AISHA-D-50-Z` `1→2→1` 双次 `VERIFIED`，精确复原 `offline / 20.58 / 1`，无遗留锁与任务）。
- **本机（开发机 `LAPTOP-O9O76RQV`）**：历史库 `D:\PRA project\data\runtime\pra_runtime.sqlite3` 全程零触碰（`LastWriteTime: 2026-11-25 15:00:10`）；本机旧影刀保持停机冷备至 P2 冻结后清理。

---

## 2. 分平台能力与 UIA 迁移矩阵

| 平台 | 商品与状态观察（Light / Full） | 当日销量观察 | 历史订单日结 | 平台写操作（改价/上下架/可售量/对账） | `base-dev-01` 运行态 |
|---|---|---|---|---|---|
| **蚂蚁花团** | **纯 UIA 已上线**（10m Light + 每小时 Full，实跑稳定） | **纯 UIA 已上线**（18:00 明日备货 + 00:00 今日供应 + 员工登录） | **纯 UIA 已上线**（19:00 唯一实扣库存入口，首扣日 `2026-12-08`） | **纯 UIA 5 动作已上线**（本机与 `base-dev-01` 实机全通并复原） | **已开启**（P2 首阶段主运行平台） |
| **锦成** | **纯 UIA 已实现**（唯一身份 + 完整 Light/Full + 防覆盖） | **纯 UIA 已实现**（06:00 切日，非空无尾标保 `PARTIAL`） | **纯 UIA 已实现**（只导入不扣库存，D4） | **纯 UIA 5 动作实机验收通过**（固定改供货价，开关几何全程零拨动，PR #77） | **待分阶段开启**（蚂蚁稳定后由 Owner 放行） |
| **寻梦** | **纯 UIA 已实现**（完整商品列表与终点识别） | **纯 UIA 已实现**（含非空销量行与切日语义） | **纯 UIA 已实现**（过滤未付/已取消/代卖；只导入不扣库存，D4） | **纯 UIA 5 动作实机验收通过**（卡片快捷改价/改量；补货自动上架=OFF 守门，PR #77） | **待分阶段开启**（蚂蚁稳定后由 Owner 放行） |

---

## 3. 阶段进度看板

| 阶段 | 当前状态 | 关键事实与下一出口 |
|---|---|---|
| **P0：基线合流与文档治理重构** | **DONE（PR #71）** | 双 CI 全绿合入 `main`，D1–D6 裁决与文档治理固化 |
| **P1：去影刀迁 UIA + 多平台并行 + `base-dev-01` 迁移** | **DONE（PR #72–#78）** | 三平台纯 UIA 读写与实机验收全部收口，`base-dev-01` 零影刀冷启动建机与 Web→UIA 实机写回读闭环通过 |
| **P2：`base-dev-01` Web 端多平台稳定运行与冻结** | **IN PROGRESS（蚂蚁先行）** | 先观察 `base-dev-01` 蚂蚁稳定运行与 `2026-12-08` 首个 19:00 日结，再按 Owner 节奏分批开启锦成/寻梦，最终冻结并物理清理旧影刀代码 |
| **P3 / P4**：主项目 `farm-assistant-foundation-poc` 接入 / 微信小程序 | **PENDING / DEFERRED** | P2 稳定冻结后先对接 `fa-core-01` 双向 API，长期稳定后再评估 P4 小程序 |

---

## 4. 当前活跃运营提示与硬门禁

1. **本机历史正式库保护**：开发机 `D:\PRA project\data\runtime\pra_runtime.sqlite3` 仍位于沙盒内，严禁任何 Agent 读写；测试一律使用 `tmp_path`。
2. **实物库存口径标注（D4）**：当前仅蚂蚁日结扣减实物库存，锦成/寻梦启用后日结亦只导入观察、不扣库存，Web 余额已显式标注“不含锦成/寻梦销量”。
3. **`base-dev-01` 宿主焦点干扰观察项**：宿主机既有 `FarmAssistant-Edge-PushLot`（每 5 分钟 `:X0:31` / `:X5:31`，Interactive Session 1 下 `powershell.exe -WindowStyle Hidden`）瞬闪 conhost 窗口可能偶发中断正在进行的 UIA 扫描（触发 `WINDOWS_UIA_FOCUS_CHANGED`；PRA 已有 5 分钟保活自恢复与 PR #78 Win11 激活加固）；建议后续在适当时机将 `FarmAssistant-Edge-*` 改为无窗/S4U 执行。
4. **蚂蚁未映射商品复核队列**：首次全量扫描已自动识别 5 张未纳入当前 10 SKU 范围的 10 枝/O 级卡片（`卡布奇诺（10枝） A/C级`、`短枝单头玫—卡布奇诺/艾莎 O级`、`艾莎（10枝） A级`）并进入 Web 复核队列，Owner 可按实际售卖需要忽略或于 `/management` 补录映射。
