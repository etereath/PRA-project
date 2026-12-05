# PRA 多 Agent 统一开发规格说明（Agent Development Spec）

角色：Canonical / Cross-Agent Architecture & Engineering Specification。适用于参与本项目的全部 AI 编码与研究 Agent（包括但不限于 OpenAI Codex、Google Antigravity、Claude Code、Cursor 及其派生的并行 Subagents）。

产品硬边界见 [Owner Product Boundary](owner_product_boundary.md)，业务定义见 [业务合同](business_contract.md)，实时任务位置见 [当前状态](project_current_status.md)。

---

## 1. 系统定位与三层解耦架构（强制约束）

PRA 服务于约 10 人规模的家庭农场（<=3 名管理者，每平台单受控经营账号）。系统按 **“P1 全面去影刀迁原生 Windows UIA + 多平台读写并行 → P2 Web 端上线稳定运行 → P3 作为 `farm-assistant-foundation-poc` 子项目供数与承接指令 → P4 远期微信小程序”** 路线演进。

为确保当前 `Operations Web`、P3 主项目子系统 API 与远期小程序共用同一核心且零重构，代码严格实行**三层职责解耦**：

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ 1. 接入与表现层 (Presentation / External Facade)                        │
│    • 当前现役：app/operations_web/*（薄 HTML 渲染、表单解析、Cookie/CSRF）│
│    • P3 演进：面向 farm-assistant-foundation-poc 的无状态 JSON API 路由 │
│    【禁令】严禁在本层编写业务资格判断、价格计算、锁释放或直接 SQL 操作  │
├─────────────────────────────────────────────────────────────────────────┤
│ 2. 核心业务应用与确定性账本层 (Application Services & Safety Spine)     │
│    • app/services/* + app/repositories/* + SQLite Runtime (Schema v20+) │
│    • 统一承载：供给/结余、当前销量选择、19:00 日结唯一扣库存、人工/外部 │
│      指令校验、持久交接 (TaskExecutionCoordinator)、写锁、唯一 RECONCILE│
│    【要求】所有输入输出使用显式结构化 dataclass/DTO，绑定主体与幂等键   │
├─────────────────────────────────────────────────────────────────────────┤
│ 3. 平台原生 Windows UIA 适配与执行层 (Platform UIA Readers & Executors) │
│    • app/adapters/* + app/uia_process.py（蚂蚁花团 / 锦成 / 寻梦 / ...） │
│    • 统一承载：桌面互斥、有界子进程、窗口与控件树语义定位、标准 Capture │
│      采集及“写前读→比对 expected_old→单次提交→独立写后回读”原子动作     │
│    【禁令】严禁新增影刀 (ShadowBot/xbot) 依赖；严禁在驱动层吞掉不确定态 │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 2. 原生 Windows UIA 平台读写与上下架接入规范

### 2.1 共用桌面互斥与有界子进程生命周期
Windows 桌面焦点、鼠标键盘与微信小程序宿主（`WeChatAppEx`）属于**单机全局排他物理资源**：
1. **跨进程系统互斥锁**：所有会触发窗口激活、页面切换、滚动或输入点击的 UIA Reader（只读扫描）与 UIA Executor（改价/上下架/可售量/对账），必须接入同一套跨进程 Windows 命名内核互斥锁与 Job Object 有界子进程机制（基于 `app/uia_process.py` 演进统一）。
2. **防孤儿点击**：导航/写子进程必须绑定 kill-on-close Job Object 及绝对截止时间（deadline）；父进程超时、异常退出或收到停止信号时，子进程必须立即终止且不得残留后续点击。
3. **不争抢人工焦点**：每步关键动作前核验前台目标窗口与业务页面锚点；若检测到人工切走焦点、锁屏或意外弹窗，立即安全中止本轮（提交前归为未启动失败，提交后归为 `UNKNOWN`），不得循环强抢焦点。
4. **桌面锁不等于业务写锁**：释放桌面互斥锁只代表让出物理屏幕；若写操作处于 `UNKNOWN`，对应 SKU 的业务写锁必须继续保持，直至唯一 `RECONCILE` 或满足停止证明的管理员零写兜底完成。

### 2.2 平台只读采集规范（Product / Current Sales / Historical Closing）
新增或扩展任一平台的只读 UIA 适配器时，必须满足：
- **范围与日期实读验证**：显式选择或核验页面实际展示的交易日/送货日/场次，不得把标题文案或残留旧日列表当成目标日数据（如锦成凌晨相对标签核验、蚂蚁 18:00–00:00 明日备货与 00:00 后今日供应切换）。
- **完整性证明**：列表必须具备可验证的尾标（`NO_MORE` / `TRUSTED_EMPTY`）或经批准的组汇总精确对账（如 `JINCHENG_RECONCILED`）；未冻结或无尾标的非空数据只能记为 `PARTIAL`，严禁伪填 `scope_complete=True`。
- **失败不补零**：超时、断网、登录失效或树节点缺失时返回明确错误码，保留上一份合格观察及其新鲜度状态，严禁生成 `0` 销量或清空在售状态。

### 2.3 平台写执行与上下架规范（替代影刀 Worker）
每个平台的 `UPDATE_PRICE`、`SET_ONLINE`、`SET_OFFLINE`、`UPDATE_EXPOSURE` 与 `RECONCILE` 必须完全复用既有 `TaskExecutionCoordinator`、尝试级围栏（attempt-bound fence）、结果 Importer 与回执协议，并在驱动层严格执行五步闭环：
1. **前置围栏与请求核验**：校验 attempt 租约与未过期授权，拒绝重放已被隔离（quarantined/fenced）的历史请求。
2. **写前实读与 `expected_old` 核对**：定位唯一匹配的 `platform_product_identity`，读取当前真实价格、上下架状态与可售量；若与授权绑定的 `expected_old` 不一致、商品出现多条歧义或控件不可读，**必须在发生任何修改前以 `zero-write` 退出**。
3. **显式隔离平台联动副作用（关键红线）**：
   - **蚂蚁花团**：冷启动/重登必须显式切至「员工账号」模式并确认身份标签；遇手机验证码写入 `LOGIN_VERIFICATION_REQUIRED` 交由既有通知与人工输入衔接，不剪贴板填密、不无限重试。
   - **锦成**：严格区分页面的「供货价」「平台售价」「结算价」字段，仅修改并回读管理员明确授权的目标价格字段，严禁跨口径误写。
   - **寻梦**：库存/可售量面板与「代卖设置」同页，且「补货」可能自动触发下架商品重新上架；执行器在修改可售量或价格前必须核验并锁死同面板其他开关状态，未获授权严禁连带改变上下架或代卖属性。
4. **单次提交与独立写后回读**：一个 attempt 最多点击一次最终确认/保存按钮；提交后刷新或重读目标商品行，独立验证目标字段已变为 `target` 且未产生非预期联动变更，生成标准 `WRITTEN` 回执。
5. **提交后异常一律 `UNKNOWN`**：点击提交动作一旦发出，若后续回读超时、窗口崩溃或内容不符，严禁在同一 attempt 内第二次点击提交，也严禁猜测失败，必须如实上报 `UNKNOWN / NEEDS_RECONCILIATION` 交由唯一 `RECONCILE` 处理。

---

## 3. 多 Agent / Subagent 并行协作协议

在推进 P1 多平台读写开发及后续维护时，不同 Agent 或同一会话内的并行 Subagent 必须遵守以下分工边界：

| 工作类型 | 是否允许并行 | 执行约束 |
|---|---|---|
| 跨平台代码调研、日志/脱敏样本分析、架构方案比对 | **允许并行** | 使用只读 Subagent，直接返回文件路径、行号与结论摘要 |
| 不同平台的纯解析器（Parser）、UIA Adapter 逻辑、脱敏控件树单测（如 `mayi` vs `jincheng` vs `xunmeng`） | **允许并行** | 按平台隔离模块（`app/adapters/<platform>_*.py`）或使用独立 Git worktree；修改共享文件（如 `order_observation.py`、`pyproject.toml`）由主协调 Agent 统一收口 |
| 独立临时 SQLite 库上的定向单元测试（`<=4` 个文件） | **允许并行** | 各自使用 `tmp_path` 隔离数据库，严禁共用固定文件名 |
| **真机 Windows UIA 桌面导航、微信窗口操作、登录验证** | **严禁并行（强制串行）** | 同一时刻全机最多 1 个进程触碰桌面，且须取得用户本轮实机授权 |
| **本机正式运行库（`data/runtime/`）读写与宿主启停** | **严禁并行（强制串行）** | 仅主 Agent 在获得用户明确生产操作授权后按标准停启流程单点执行 |

---

## 4. 面向 `farm-assistant-foundation-poc` 子项目化的接口预留准则

后续新增或重构 `app/services/*` 接口时，必须确保其天然满足 P3 主项目调用及远期小程序接入要求：

1. **上行供数 DTO 必备语义**：任何对外暴露的当前销量、商品观察、供给参考或日结查询结果，必须显式包含 `platform_name`、`trade_date`、`observed_at` / `as_of`、`fresh_until`、`coverage_status`（如 `ACCEPTED` / `PARTIAL` / `UNAVAILABLE`）、`health_severity`（`S0`～`S4`）及不可变证据引用（batch ID / content SHA-256），让上游主项目能够准确判断数据新鲜度与不确定性。
2. **下行指令承接 DTO 必备语义**：主项目下发改价/上下架/可售量指令时，服务层入口统一接收显式 `caller_principal`、`origin`（区分 `HUMAN_WEB` 与上游系统来源）、`idempotency_key`、`platform_name`、`internal_sku`、`action_type`、`expected_old`、`target_value` 与 `expires_at`；底层完全复用同一套 `Task` 创建、授权交接与 `TaskExecutionCoordinator` 调度管道，不维护两套写执行逻辑。
3. **无状态认证与安全边界**：核心服务层不依赖浏览器 Session 对象或全局变量；Web 层负责 Cookie/CSRF 转换，未来 P3 JSON API 层负责服务端 Token/签名鉴权并映射为受控主体传入同一服务方法。

---

## 5. 标准 Agent 任务交接与汇报格式

任何 Agent 完成一轮开发任务时，最终输出须自包含、结论先行（不残留内部思考缩写），并固定交代四项事实：
1. **交付目标与实际改动**：修改/新增的核心文件路径与职责变化；
2. **定向验证证据**：实际运行的命令、通过用例数与耗时（如 `pytest -q tests/xxx.py -> 18 passed in 3.2s`、`ruff check`、打包/编码检查结果）；
3. **跨平台与安全自检**：是否影响 `Linux Core` 导入、打包白名单或既有写安全边界；
4. **明确未验边界**：如“仅完成脱敏控件树回放，尚未执行真机微信窗口验证 / 未推送远端”，绝不将离线单测表述为实机验收通过。
