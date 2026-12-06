# PRA 当前阶段与验证状态

角色：Current Status；项目实时状态、分平台能力矩阵与当前风险的唯一维护页（保持 <=100 行）。仅在阶段切换、能力矩阵变化、blocker 或验收结论发生实质变化时就地更新；阶段路线总表见 [产品定位与主路线图](project_overview.md#2-阶段演进与主路线图p0--p4)，P0 前历史流水账归档于 [archive/task13_7_slices/](archive/task13_7_slices/project_current_status_pre_p0_20261206.md)。

更新日期：2026-12-06（P0 终版修订 + 本机与 `base-dev-01` 实机环境核查基线）。

---

## 1. 当前总体位置与主机实态

- **代码主干**：本地分支 `codex/p0-baseline-and-doc-governance` 已基于 `origin/main@aaa9349` 合流 `codex/f3-cutover-20261125`（Schema v20）、`codex/jincheng-delivery-day-sampling`（`MP-RO1` 与锦成扫描）、平台探索报告、新版蚂蚁员工登录定位逻辑及 P0 文档治理/D1–D6 裁决（尚未推送远端或触发远端 CI）。
- **本机（开发机 `LAPTOP-O9O76RQV`）实态核查（2026-12-06 只读核实）**：
  - 历史正式库位于工作区内 **`D:\PRA project\data\runtime\pra_runtime.sqlite3`**（Schema v20，3 VERIFIED / 14 DISABLED 映射）；
  - `PRA-F3-Host` 自 **`2026-11-25 15:00+08:00`** 起停机（`STOPPED / WINDOWS_UIA_DESKTOP_UNAVAILABLE`），因此 11 月 26 日以来**实际 0 次正式 19:00 日结、0 笔日结扣库存流水**，另存 14 条 `listing_location_anomaly` 未决复核；
  - 影刀队列（`D:\PRA_Runtime\shadowbot_queue`）已完全清空（`inbox=0 / working=0 / results=0`，Worker 自 `2026-09-08` 停机），活跃写锁与未关闭 continuation 均为 `0`；本机影刀仅存蚂蚁 `test2`（65 个 MSAA/UIA 元素），已落后仓库代码。
- **目标运行机（`base-dev-01` / SSH `basedev-win` / `100.110.48.57`）实态核查（2026-12-06 只读核实）**：
  - Win 11 家庭版（31.8 GB RAM，连续稳定运行 22 天，`D:` 剩 69.5 GB，1920×1080 100% DPI 未锁屏桌面，与 `fa-core-01` 同处 Tailscale 网），**零影刀安装**；系统原生 `pwsh 7.6.10` 与 `uv` 托管 `cpython-3.11.16` 可用，已安装 `Weixin 4.1.13.12`（尚未登录预热小程序）。

---

## 2. 分平台能力与 UIA 迁移矩阵

| 平台 | 商品与状态观察（Light / Full） | 当日销量观察 | 历史订单日结 | 平台写操作（改价/上下架/可售量/对账） | P1 目标批次 |
|---|---|---|---|---|---|
| **蚂蚁花团** | **UIA 已实现**（10 分钟双列表 Light、每小时 Full；本机 F3 宿主当前停机） | **UIA 已实现**（18:00 明日备货 + 00:00 今日供应接管；12-03 已验新版员工登录） | **UIA 已实现**（19:00 唯一锁定扣库存；本机正式库尚未产生实跑流水） | **本机旧影刀已停机冷备**（65 个元素已盘点清，含上架中/待上架两套弹窗） | **`P1-0` + `P1-1`**：单一 UIA 写 Worker 移植全部 5 动作，随后在 `base-dev-01` 做单平台预检 |
| **锦成** | **Full 原型已实读（21 卡+尾标）；Light 正式验收未通过**（无尾标且缺售罄覆盖） | **独立采样已实读**（12-04 验证 06:00 前切日，非空无尾标保持 `PARTIAL`） | **隔离导入已验证**（`JINCHENG_RECONCILED` 组汇总对账通过） | **未实现**（已完成 E01–E22 探索，D2 裁决固定只改供货价） | **`P1-2`**：补齐商品身份与 Light 完整性证明，接入日结（只导入不扣账）及纯 UIA 写执行 |
| **寻梦** | **已完成 X01–X24 探索**（商品终点已识别） | **独立采样空态已通**（非空行与登录恢复待补样） | **已完成 X11–X13 探索**（待过滤未付款/已取消与代卖订单） | **未实现**（D2 只改供货价；D3 补货自动上架开关保持关闭且不拨动） | **`P1-3`**：打通商品/非空销量/过滤日结（只导入不扣账）及防联动纯 UIA 写执行 |

---

## 3. 阶段进度看板

| 阶段 | 当前状态 | 关键事实与下一出口 |
|---|---|---|
| **P0：基线合流与文档治理重构** | **READY FOR MERGE（本地收口完成）** | 完成 Opus 5.5 与 GPT-6.2 Astra 双轮复审整改、D1–D6 裁决固化、`base-dev-01` 环境核查、队列入口拒绝显式无效 `PRA_ENV` 及 Windows/Linux CI 兼容修复；待推送验远端 CI 后合入 `main` 并启动 `P1-0` |
| **P1：去影刀迁 UIA + 多平台并行 + `base-dev-01` 迁移** | **READY AFTER P0** | 按 `P1-0`（桌面锁+UIA Worker）→ `P1-1`（蚂蚁 5 动作+`base-dev-01` 预检）‖ `P1-2/P1-3`（锦成/寻梦）→ `P1-4`（多平台组合）→ `P1-5`（`base-dev-01` 洁净冷启动）推进 |
| **P2：`base-dev-01` Web 端多平台稳定运行与冻结** | **PENDING** | 在 `base-dev-01` 上经 Tailscale HTTPS 验证多平台长期稳定运行、明确多平台库存扣减边界并冻结版本（出口物理清理影刀代码） |
| **P3 / P4**：主项目 `farm-assistant-foundation-poc` 接入 / 微信小程序 | **PENDING / DEFERRED** | P2 稳定冻结后先对接 `fa-core-01` 双向 API，长期稳定后再评估 P4 小程序 |

---

## 4. 当前活跃风险与硬门禁

1. **本机沙盒正式库风险**：开发机 `D:\PRA project\data\runtime\pra_runtime.sqlite3` 位于 `workspace-write` 沙盒内物理可写，未经明确授权严禁任何 Agent 读写；测试一律使用 `tmp_path`。
2. **P1 实物库存口径提醒**：P1 期间锦成/寻梦历史日结仅导入观察、不扣实物库存，Web 实物库存余额必须显式标注“不含锦成/寻梦销量”。
3. **`base-dev-01` 环境前置坑**：全局 `python`/`python3` trampoline 已损坏（`os error 448`），部署必须显式基于 `cpython-3.11.16` 创建独立 venv (`D:\PRA_Runtime\venv`) 并使用系统 `pwsh 7.6.10`；预检时须完成 `Weixin 4.1.13.12` 登录、电源“从不睡眠/息屏”核对及确认 Session 1 既有后台 Python 进程不抢占桌面焦点。
4. **远端 CI 未核验**：当前本地分支提交尚未推送远端，`Windows Core` / `Linux Core` 完整 CI 结果待推送后绑定实际 SHA 核实。
