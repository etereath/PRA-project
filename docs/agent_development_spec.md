# PRA 多 Agent 统一开发规格说明（Agent Development Spec）

角色：Canonical / Cross-Agent Architecture & Engineering Specification。适用于参与本项目的全部 AI 编码与研究 Agent（OpenAI Codex、Google Antigravity、Claude Code、Cursor 及并行 Subagents）。

硬边界与 D1–D6 裁决见 [Owner Product Boundary](owner_product_boundary.md)，阶段路线总表见 [产品定位与主路线图](project_overview.md#2-阶段演进与主路线图p0--p4)，实时状态见 [当前状态](project_current_status.md)。

---

## 1. 轻量家庭农场定位与三层解耦架构（强制）

PRA 服务约 10 人家庭农场（1～3 名管理者，每平台单受控账号）。为保证当前 `Operations Web`、P3 `farm-assistant-foundation-poc` 子项目接口与远期小程序共享同一核心且零重构，代码严格实行三层解耦：

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ 1. 接入与表现层 (Presentation / External Facade)                        │
│    • 当前现役：app/operations_web/*（薄 HTML 渲染、表单解析、Cookie/CSRF）│
│    • P3 演进：面向 farm-assistant-foundation-poc 的无状态 JSON API 路由 │
│    【禁令】新增接口及本轮触及路径严禁在本层编写业务资格判断、价格计算、│
│      写锁释放或直接 SQL 操作（历史 `app/operations_web/queries.py` 只读查│
│      询按需渐进收敛，不在 P0/P1 做无关全量搬迁）                         │
├─────────────────────────────────────────────────────────────────────────┤
│ 2. 核心业务应用与确定性账本层 (Application Services & Safety Spine)     │
│    • app/services/* + app/repositories/* + SQLite Runtime (Schema v20+) │
│    • 统一承载：供给/结余、当前销量选择、DailyClosingService 唯一扣账、  │
│      人工/外部指令校验、持久交接 (TaskExecutionCoordinator)、文件队列   │
│      Importer/Watchdog/围栏、写锁、唯一 RECONCILE                       │
│    【要求】输入输出使用显式结构化 dataclass/DTO，绑定主体与幂等键       │
├─────────────────────────────────────────────────────────────────────────┤
│ 3. 平台原生 Windows UIA 适配与单一写 Worker 层                          │
│    • app/adapters/* + app/uia_process.py + 单一纯 UIA 写 Worker         │
│    • 统一承载：Local\ 内核桌面互斥、有界子进程、控件树语义定位、标准    │
│      Capture 采集及“写前实读→expected_old→单次提交→独立回读”原子动作    │
│    【禁令】严禁新增影刀 (ShadowBot/xbot) 耦合；严禁吞掉不确定态         │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 2. 原生 Windows UIA 平台读写与写执行器契约

### 2.1 三级锁层级、桌面互斥与验证码人工接管
Windows 桌面焦点、键鼠与微信小程序宿主（`WeChatAppEx`）是单机全局排他物理资源。所有触碰桌面的读采集与写执行必须遵守以下极简且防死锁的锁模型：

1. **固定锁获取层级**：**`业务写锁（DB） → UI 租约（DB，automation_runs） → 本地内核互斥锁（Local\PRA.Desktop.UIA.v1）`**（`P1-0` 将既有 `app/uia_process.py` 中的 `Local\PRA.MP-RO1.*` 互斥锁一并迁入该统一桌面锁）。
   - 命名空间固定为 **`Local\`**（正式计划任务、Web 与手工 CLI 均运行在同一普通非管理员交互桌面会话 `Interactive / Limited`，无 `SeCreateGlobalPrivilege` 创建 `Global\`）；
   - 等待 `Local\PRA.Desktop.UIA.v1` 时**严禁持有 SQLite 写事务**，等待须设有限超时（拒绝无限阻塞）；
   - 桌面互斥锁释放不等于业务写锁释放；`UNKNOWN` 写锁必须由 `RECONCILE` 或满足停止证明的管理员零写兜底释放。
2. **优先级与单次持有上限**：写执行 / `RECONCILE` > 历史日结 > Light / Full 扫描；长扫描（如 Full）在页间或平台间让出点检查超时，单次持有不超过有界截止时间（deadline），导航子进程绑定 kill-on-close Job Object，防止父进程崩溃后残留点击。
3. **`WAIT_ABANDONED` 语义（职责解耦）**：若获取到 `WAIT_ABANDONED`，说明上一个持有者异常崩溃、当前屏幕页面未知。后继进程**只需执行常规 UI 复位（返回已知首页锚点或重进目标小程序，不新建复杂锁恢复状态机）**后再读/写，不需要自行猜测前任是否写操作——崩溃写任务的 `FAILED` vs `UNKNOWN` 权威判定由既有 `ShadowBotQueueWatchdog` 依据心跳超时与 `working/*.phase.json` 完成。
4. **手机验证码/登录人工接管（不新建调度暂停状态机）**：Windows 内核互斥锁只阻塞其他 PRA 自动化进程，**绝不阻塞人类鼠标键盘**。因此当写 Worker 进入 `LOGIN_VERIFICATION_REQUIRED`（既有 10 分钟超时上限）时，**继续持有 `Local\PRA.Desktop.UIA.v1`、停止一切自动键鼠操作**，仅低频只读轮询首页锚点是否出现**并持续刷新 Worker 心跳（避免触发 Watchdog 默认 30 秒失联误判）**；全机其他 UIA 进程自然等待，一旦 Worker 超时或崩溃由 OS 自动释放锁，零孤儿状态。各平台受控账号凭据统一存放在运行机 **Windows Credential Manager**。

### 2.2 平台只读采集规范（Product / Current Sales / Historical Closing）
- **范围与日期实读验证**：显式选定并回读页面实际日期/送货日/场次，不得以标题文案或残留旧日列表冒充目标日。
- **完整性证明**：列表须具备可验证尾标（`NO_MORE` / `TRUSTED_EMPTY`）或经批准的组汇总精确对账（如 `JINCHENG_RECONCILED`）；未冻结或无尾标的非空数据保留为 `PARTIAL`，严禁伪填 `scope_complete=True`。
- **失败不补零**：超时、断网、登录失效或关键树缺失时返回明确错误码，保留上一份合格观察及新鲜度状态，严禁补零。

### 2.3 纯 UIA 写执行器契约（D1 方案 A + D2/D3 副作用红线）
1. **分派与队列边界（D1 方案 A）**：
   - 新建单一纯 Windows UIA 写 Worker，直接替代影刀 Worker 消费既有持久化文件队列协议（`inbox/*.ready.json → working/*.phase.json → results/*.result.json → Importer / Watchdog / 围栏`），`TaskExecutionCoordinator` 仅透传 `executor_kind` 并统一跟踪 v4/v5 持久交接（不承载具体平台执行分派）；
   - `(platform_name, action_type)` 执行器注册表置于该 Worker 内部，**按 `(platform_name, action_type)` 显式启用白名单管理（未通过实机验收的平台/动作默认禁用）**；
   - 请求 JSON 增加**可选向后兼容字段 `executor_kind`**（`"WINDOWS_UIA"` | `"SHADOWBOT"`；缺省等价 `"SHADOWBOT"` 且不改变缺省时的 `instruction_hash`，确保 Core CI 全部历史哈希证据 100% 兼容）；UIA Worker 严格只认领 `executor_kind == "WINDOWS_UIA"` 的请求，并与冷备影刀抢同一把队列停止锁实现互斥（已冻结的本机影刀冷备代码不改造，负责人如手动切回冷备前仅按 SOP 确认 `inbox/` 排空与零写锁）。
2. **明确“提交点”与五步安全闭环**：
   - **提交点定义**：第一个可能产生服务端写副作用的确认点击动作，对应既有队列阶段文件 **`SUBMIT_INTENT_RECORDED`**（点击前必须先落盘该 phase）；
   - **提交点前（Zero-Write 边界）**：核验围栏与窗口/商品身份、实读 `expected_old`、核验同面板开关；遇定位歧义、旧值不符、焦点切走或任何未建模意外弹窗，**严禁点击确认按钮，一律在提交点前 `zero-write` 失败**；
   - **提交点及之后**：一个 item operation 最多点击一次最终确认；越过 `SUBMIT_INTENT_RECORDED` 后若发生崩溃、超时、意外弹窗或回读不符，一律判为 **`UNKNOWN / NEEDS_RECONCILE`**，严禁二次点击或自动切影刀重试；
   - **批量写边界**：批次中每个商品为独立 operation 与独立提交点；任意一项变为 `UNKNOWN` 后，批次剩余未执行项一律 `zero-write` 中止（`NOT_ATTEMPTED`），不影响已完成项的独立回执。
3. **版本遥测与结构锚点自检**：
   - 记录可观察到的微信客户端 / WMPF / 小程序版本号到日志与回执用于排障告警，**不因无害版本号字符串跳变硬禁写操作**；写安全由写前 UIA 结构锚点核验与 `expected_old` 实读兜底（节点失效必然在提交前 `zero-write` 失败，连续结构锚点失败再自动告警降级）。
4. **分平台表单与副作用硬红线**：
   - **蚂蚁花团**：冷启动/重登须切至「员工账号」并确认身份标签，严禁剪贴板填密；同时覆盖「上架中」与「待上架」两套独立改价/改库存/上下架确认弹窗，核对二次确认弹窗提示文本中的商品与等级。
   - **锦成**：`UPDATE_PRICE` 固定只改**供货价**（D2），写后回读明确允许**平台售价/结算价随供货价自动重算的派生字段白名单**；绝不拨动编辑页「退货转代卖」开关（提交前后各读一次，变化即失败/UNKNOWN），防范整表提交回写旧库存/媒体字段，正确识别「待激活」与「售罄≠下架」。
   - **寻梦**：`UPDATE_PRICE` 固定只改**供货价**（D2）；执行器**从不拨动**同面板「补货自动上架」与「退货转代卖」开关，提交前后各读一次；若检测到「补货自动上架」开启则零写拒绝并通知管理员在 App 内关闭；`UPDATE_EXPOSURE` 回读确认可售量生效且上下架状态未变后，由管理员经 Web 快捷入口手动发起普通 `SET_ONLINE` 任务二次确认（D3 方案 (a)，不复活旧自动 `task_generation`）。

---

## 3. 多 Agent / Subagent 并行协作与共享文件约束

| 工作类型 | 是否允许并行 | 执行约束 |
|---|---|---|
| 跨平台代码调研、脱敏样本分析、方案比对 | **允许并行** | 使用只读 Subagent，返回文件路径、行号与摘要 |
| 独立平台 UIA Adapter / Parser / 脱敏控件树单测（`mayi` / `jincheng` / `xunmeng`） | **允许并行** | 各自开发 `app/adapters/<platform>_*.py` 与独立测试文件，使用 `tmp_path` 临时库 |
| **共享核心文件修改**（`app/runtime_schema.py`、`app/enums.py`、`app/services/order_observation.py`、Automation job 注册表、`pyproject.toml`、`MANIFEST.in`、`scripts/run_linux_core_tests.py`） | **主协调 Agent 串行收口** | **Schema 版本号由主协调 Agent 统一分配**（严禁两条并行轨道同时占用下一个版本号如 `v21`） |
| **真机 Windows UIA 桌面导航、微信操作、登录验码** | **严禁并行（强制串行）** | 全机同一时刻最多 1 个进程碰桌面，按 [实机窗口 SOP](development_workflow.md#8-实机验证窗口-sop防桌面焦点冲突) 执行 |
| **正式运行库读写与 `base-dev-01` 远端变更** | **严禁并行（强制串行）** | 注意本机历史正式库 `D:\PRA project\data\runtime\pra_runtime.sqlite3` 处于 `workspace-write` 沙盒可写范围内，未授权严禁触碰；目标机 `base-dev-01` 正式库隔离于 `D:\PRA_Runtime\data\` |

---

## 4. 面向 `farm-assistant-foundation-poc` 子项目化的接口预留准则（P3）

1. **上行供数 DTO（仅约束 P3 Read Facade）**：P3 新增对外供数 Read Facade 的 DTO 须显式包含 `platform_name`、`trade_date`、`observed_at` / `as_of`、`fresh_until`、`coverage_status`、`health_severity`（`S0`～`S4`）与证据引用（batch ID / SHA-256）。**P1 期间不需要为满足 P3 规范强行回补现有内部服务 DTO**，恪守克制抽象。
2. **下行指令承接（P3 Command Intake Facade）**：主项目下发 `UPDATE_PRICE` / `SET_ONLINE` / `SET_OFFLINE` / `UPDATE_EXPOSURE` 统一绑定 `caller_principal`、`origin`、`idempotency_key`、`platform_name`、`internal_sku`、`expected_old`、`target_value` 与 `expires_at`，100% 复用既有 `Task`、持久交接与 UIA 写 Worker 管道。**P3 启动前待负责人明确裁决**：上游主体的能力范围，以及风险增加类指令（如 `SET_ONLINE`、降价）是否强制人工二次确认。

---

## 5. 标准 Agent 交接汇报格式

每轮任务收尾须结论先行、表达自然自包含（不残留内部思考缩写），固定交代：
1. **实际改动**：核心文件路径与职责变化；
2. **定向验证证据**：命令、通过数与耗时（如 `pytest -q tests/xxx.py -> 21 passed in 9.9s`、`ruff check`、UTF-8/链接检查）；
3. **跨平台与安全自检**：`Linux Core` 导入隔离、`MANIFEST.in` / `verify_packaging.py` 合规性及安全红线核对；
4. **明确未验边界**：如实标注未运行全量测试、未触碰实机微信/正式库、未推送远端。
