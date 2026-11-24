# Task 13.7-F1 — 当前销售经营态完整功能

Issue：#62。规划基线：`main@aaa93497ea2862fc80d303be2aeafc65227d943b`（#61 已合并）。
任务目标：**用 UIA 替代当前由影刀承担的经营数据采集，并补齐原方案缺失的18:00～00:00真实销量观察。** F1交付持续的当前经营事实，F2交付使用同一UIA采集链的跨日经营与历史日结；正式后台、现有Importer/selector及业务消费者必须接通。
交付状态以[当前进度表](../project_current_status.md#当前进度2026-10-28)为准。午夜接管和清零、独立后台定时及商品候选已有有效证据，不重新列为待办；生产仍未切换。原流程有限实机见第26.24节，10月14日持续通过见第26.25节，晚间失败实机见第26.26节，异常处理离线补全见第26.27节，断网失败及修复见第26.28节，原跨日窗口失败及日结自然链通过见第26.29节，商品空态修复见第26.30节，修复版Full实机通过见第26.31节，午夜有界续跑通过见第26.32节；旧午夜事实见第26.21节。日内销量只读明日备货和今日供应，历史订单仅用于Closing，早期日内订单实现不作为当前口径。

## 1. 最新 Owner 裁决与后续任务

后续 13.7 按实际可使用的完整功能分配，不按技术构件设停工点：

| 功能 | 对应任务 | 必须交付 |
|---|---|---|
| F1 当前销售经营态 | #62 / 本 PR | 真实 Provider → 当前 Commitment → Health/恢复 → 当前 Web/API |
| F2 交易日经营周期 | #63 | Closing + purchase_sequence + Supply/Carryover + 消费真实 F1 服务的跨日旅程 |
| F3 Authority Cutover & S3 Retirement | #64 | 唯一记账/经营 authority、统一切换、整合验收和实际退役 |

旧 3B-R0、3B、3C、3D、3E、3F 仅用于追溯范围，不再逐个开工、暂停、审核。已合并的 S1/S2/2D/3A 不重开。
**没有 F3/S3，13.7 不算完成。** 这项最新用户裁决替代任何“retirement 可以省略”或“始终后置”的解释；不是删除仍有真实安全职责的代码。

一个功能负责人连续完成探索、实现、接线、定向验证和功能旅程后集中送审。普通内部 commit、函数、文件、最小 Schema 设计不逐次等待 Chat 再授权。

## 2. 功能完成后，管理者能做什么

从同一个当前经营入口看见：当前平台交易日已形成的销售承诺、实际粒度、来源、截至时间、可信度和故障下一步。在订单页仍显示旧日和已经 rollover 两种情况下均有明确结果，不能用旧 Summary 或零值掩盖缺失。

F1 必须交付整条 read-only 功能链，不接受只有 Provider、表、selector 或占位 UI：

`真实平台采集 → immutable observation → current selector → health/recovery → 正式查询服务 → 现有 Web/API`

## 3. 事实与功能范围

### 3.1 两个直接来源与接管

- 18:00～00:00：补齐原影刀方案缺失的窗口，通过UIA读取“明日备货”的当前交易日品种、等级、累计数量；确认数量含义、单位、reset、零值、完整性和适用窗口，进入正常定期采集与恢复。不存在的订单 ID、金额、下单时间不得伪造。
- 午夜后：显式选择目标销售日的今日供应，读取完整品种/等级累计。订单管理只供跨日结算，不作日内正常采集或恢复来源。两页累计切换须兼容 platform/trade-date/scope/unit/as-of，不把两个累计值相加。
- 不同时间的22→25可以是正常增长，不因此机械报冲突；较旧累计不能把新累计压回去。未证明覆盖时，不把差值自动标成精确区间销量。
- Light Scan通过UIA交叉读取今日供应和上架中商品列表，不进入逐商品详情。今日供应提供销售数量，上架中提供直接读取的售价、可售量及上架事实；按可证明商品身份关联，保留各自范围与时间，不用金额反算验价。两种列表Reader分别与累计读取、Full Scan复用；缺失不补零，不把销售量当Exposure。Full Scan完整范围独立验证，合格QUICK-derived仅作辅助。
- 页面能力、日期、行时间、尾部/可信空页和重放采用已有约定；取得 source acquisition 完成事实不机械要求整个父 Run/ACK/archive 终态。

### 3.2 粒度与健康

- 自然粒度为品种+等级。只有整个累计覆盖时间及业务范围内唯一映射时才投影 SKU；1:N 保留合格 aggregate 与缺失 SKU 归属，不按当前在线状态、比例或人工决定伪造销量。
- 可信 0 与缺失/partial/unavailable 分开；新的失败读取不得覆盖历史 evidence 或伪造 current=0。
- 实现现行 Observation Health S0–S4 与 Recovery Calibration 语义，不另造降配的五个文字标签替代业务合同。合法排队/资源等待不算恢复失败；单 SKU 问题不扩大成平台 S4。
- 使用既有 Automation、Incident/Review/Outbox 和最小动作范围；Observation S4 不继承 Emergency 自动下架权限。禁止通用 blocker framework 或第二恢复状态机。

### 3.3 实际接线与隔离

- 当前 Web/API 必须消费真实 selector 的同一份查询结果，并表达来源/时间/粒度/未知和恢复下一步；不是额外建一套长期 shadow dashboard。
- 在隔离 Runtime 中实际启用新读模式跑完功能旅程，并交付受控切换接线。真实生产部署和 authority 切换保留给 F3 授权窗口；合并 F1 不自动切生产 /today。
- 新采集/导入不得调用旧 `Order → Settlement → InventorySalesApplication` 的 post-import 链，不创建 Sales Task、扣实物库存或修改平台。
- 当前 `app/services/order_automation_runtime.py` 的 `refresh_settlement_and_inventory` 是必须隔离的旧副作用接线，不是新 Provider 模板。复用 Reader/Importer 等真实适用能力，不复制不适用的会计责任。

## 4. 集成责任和共同边界

同一主 Codex/功能集成负责人负责组合正确性；可并行委派，不强制多 Agent，也不把组合责任交还用户。
F1 是 current sales query/selection/health 接口的单一实现 owner；第一次真实接线时在本计划记录实际符号、输入输出和固定提交，F2 直接消费，不复制另一 selector。

共同语义只约定必要内容，不先造通用协议框架：
- 查询范围：platform、platform_trade_date、单位、品种/等级及可证明的 SKU 归属；
- 当前结果：value 或明确缺失、as-of/覆盖范围、provider、quality/health、source references；
- supply 使用独立 production_date，不把 Closing 历史日期混入 current trade date；
- evidence、派生 current、业务决定和执行责任保持区分。

共享 `runtime_schema.py`、Automation composition、Order capture 和 Web queries 修改由主 Codex 串行整合；不让并行分支各造一套版本/字段。首条真实服务出现即联调，不等 F3。
F1 第一批实现顺带一次同步 Current Status、开发入口与本功能涉及的旧规划冲突；不是另开 docs-only 审批阶段，不改写历史验收记录。

## 5. 功能级验收（同一个 Runtime，不按组件分别宣告完成）

| ID | 完整验收场景 |
|---|---|
| F1-AC01 | 18:00 后 D+1、订单页 D：真实累计读取、入库、查询及 Web 均明确归属 D+1；跨 cutoff 批次不得混日 |
| F1-AC02 | 同销售日明日备货到今日供应累计切换：兼容来源接替而非相加；正常采集及恢复均不读取订单；更旧证据不使较新current回退 |
| F1-AC03 | 1:1 与1:N：合格聚合保留，SKU 投影有完整范围依据；下架 B 不把其历史销量归入 A |
| F1-AC04 | 可信零、加载失败、partial、stale 与 provider recovery：UI/查询不补零，安全 READ_ONLY 可恢复，影响限于真实 scope |
| F1-AC05 | 重启、相同内容精确 replay、同 ID 异内容：无重复累计、历史不覆盖、来源可追踪 |
| F1-AC06 | 正式 Adapter/Importer/selector/Web 连通；新链不进入旧 Settlement/Inventory/销售写；新模式在隔离环境运行，生产 authority 未隐式切换 |

真实新采集能力按 IG-07 提供 READ_ONLY 证据；fixture/CI 不代替页面定位、字段语义及自然粒度验收。现场窗口尚未授权/无法取得时，继续其他可验证实现，明确未核验，不虚构 PASS。

## 6. 复杂度与连续施工

复用 Automation Run/claim/event/lease、TimePolicy、file Queue、Worker 生命周期、checksum、master-data mapping 和资格校验原则。累计事实不能塞入订单行或库存字段；必要最小 append-only 持久结构应说明旧模型为何不能承载，不预先指定新表数量或状态机。

不做多账号/session/page认证、provider DSL、新 daemon/Queue、Exposure allocator、Agent Controller、小程序、F2 输入重写。F3 的退役工作在本功能实现时就登记受影响旧路径；本功能内明显死代码随替代清理，不把所有减法无限推后。

只有真实业务事实否定合同、未裁决 authority/accounting、跨授权边界或会造成误写/重复扣减/数据破坏时升级问题；普通实现适配不停止整包。
测试继续遵守当前 AGENTS：功能内定向验证；超过预算或需全量/实机时，汇总本功能需要一次申请，不以压缩流程为由免除必要证明，也不反复读取/跑相同证据。

## 7. 送审和权限

送审提供固定 Head、完整功能旅程、实际接口/消费者、源码与具体断言、真实 READ_ONLY/CI/本地证据区别、未核验项、受影响旧路径。整包一次审查、冻结问题集中整改；不为每个 helper 单开验收。
保持 Draft。当前规划/开发不授权 merge、部署、生产迁移、真实平台写或实际 authority cutover；READ_ONLY 现场操作亦需已有对应授权。
F1 功能实现通过不等于 13.7 完成；F3/S3 是强制完成条件。

## 8. 首次无影刀 UIA 探索（2026-10-03，Asia/Shanghai）

本次基于 `99d8ed774859b8ad539a017c4e261a89f977041a`。用户授权通过已有 URI 打开小程序、使用已保存凭据登录和直接 UIA 只读探索，明确要求本次不使用影刀；随后确认冻结期 CurrentTradeDaySalesObservation 的实际入口为 **首页 → 明日备货**。该确认确定来源入口，不代替跨 cutoff 的现场证据。

已观察到的边界：

- Windows URI 启动成功；通过 Windows Credential Manager 读取原配置对应的单条凭据，UIA 选择员工登录、填写并提交后进入小程序。只复用无第三方依赖的凭据读取模块，未启动影刀、Worker 或 Queue Service；凭据未输出或保存到取证文件。
- `@oai/sky` 可读取小程序的 UIA 文档树与文本。明日备货页暴露“商品名称 / 汇总数量 / 金额”，本次在 18:00 前显示“暂无信息”。这只证明当时页面空态可读取，不能单独证明当前交易日可信零、日期归属或来源完整性。
- 今日供应页可读明确日期、接单状态和“销售量(扎)”；其商品列表可读等级、品种、包装规格、长度、合计及“没有更多了”。订单页可读交易日、订单数量、下单时间和尾标。这些是不同页面的已观察能力，不能假定明日备货的非空行结构与它们相同，也不能用今日供应代替冻结期来源。
- 订单页的“第 N 次购买”在 UIA 中拆为相邻文本节点，已有可读样本；尚未实现 F2 字段采集、完整性校验或持久化。
- 同一 UIA 树保留后台 Page-Frame，导航过渡时 `document_text` 也可能拼接旧页。采集必须确认当前页面及导航稳定状态，不可对整窗文本直接求和；控件索引只绑定当次观察。一个返回图形的索引点击未导航，使用截图确认箭头位置后返回成功。首次无截图索引点击曾报 `coordinate input geometry is unavailable`，补充窗口几何采集后可操作。因此本次证明是 UIA 文本读取加必要的导航定位，不声称所有控件均支持原生 Invoke 或无前台无人值守运行。

本地取证文件 `uia-discovery-1791016160219.json` 含 5 组允许字段观察，保存在 Git 外的本机 F1 取证目录，UTF-8 回读一致；SHA-256：`18cdca89f4b515f35bd12ffbb4095fb13f734eba42263fc3b390f9288bf2e310`。真实经营数值、账号、完整 URI 和凭据不进入 Git。源码基线、人工来源确认与现场观察分别记录；该记录不等于正式 Adapter/Importer 证据。

下一现场步骤由本会话 F1 实施者负责：在 18:00 后且订单页仍显示上一交易日的窗口，重访已确认的明日备货，记录时间/页面归属、非空品种等级与数量单位、完整尾部或可信空页依据；继续核对 cutoff 重置及订单 rollover 的来源接管。当前未取得该窗口，未验证非空行、重置、跨日或接管。失败/页面语义不符时保留缺失并报告，不补零、不改用旧 Summary。本次现场探索停止在此依赖，不启动定时后台任务；随后用户授权继续开发其他部分，见第 9 节。

本次未改生产 Runtime、平台商品、库存、价格或订单，未实施 authority cutover。尚无生产 UIA Adapter、累计持久结构、selector、Health 或 Web 接线；不把 Codex 的交互式 UIA 可用性当作无人值守执行链已交付。仅进行探索记录的语义、UTF-8 和 diff 检查，不运行 pytest、Ruff 或完整 CI。

## 9. 首批独立开发：订单事实到当前查询（2026-10-03）

用户在同一会话明确继续开发不依赖冻结窗口的部分。首批代码基于 `99d8ed7` 的本地工作区，未 commit/push；不是整包 F1 送审或功能通过。

复用判断：现有 `OrderObservationImporter` 已承担 claim/目标日期绑定、原子导入、内容摘要、append-only 和精确重放，不另建订单事实表。既有 `SalesFactSelectionService` 面向 Settlement，并使用其 scope、SKU dimensions 和估算优先逻辑；直接拿来作 F1 current 会缺少品种＋等级聚合、按观察时刻的新鲜度和冻结期来源接管边界。新增的 `CurrentSalesQueryService` 仅承担这段只读组合职责，没有新表、Schema、后台 owner、Queue、恢复状态机或扣减责任。

实际接口：

- `app/services/current_sales.py`：`CurrentSalesQueryService.read()` 输入平台、品种名、等级、带时区的当前时间、调用方显式传入的 provider cadence；从持久 TimePolicy 得到当前平台交易日，在同一 SQLite 读事务内读取 policy、order batch/items 和来源 run。复用原订单 canonical hash 重新校验完整内容、完整页/空页合同及 frozen target；拒绝跨 cutoff 批次、损坏或不完整来源。来源导入完成即可读取，不要求 run/ACK/archive 收尾完成。
- `CurrentSalesState` 返回 scope（含日期/单位）、quantity 或缺失、quality、freshness、采集区间、来源 ID/digest 和被拒绝来源。新鲜度按所选范围内最早 row observed-at 计算，扫描完成或导入时间不续鲜。SKU 映射歧义不会使合格聚合失效，但本批**不提供 SKU 投影**：导入时的 current mapping 不足以证明整个累计范围的唯一归属。
- `select_current_sales()` 是接管计算入口：兼容平台/交易日/品种等级/单位/覆盖起点才比较，以观察时间选一个累计值，不按到达顺序或数量最大值选择，也不相加。重叠采集区间出现不同值时保留来源并返回冲突，后续明确较新的直接证据可恢复。冻结期类型仅在合成单元用例中使用，尚无正式采集/导入入口，不能借构造内存对象声称 IG-07 通过。
- `OperationsQueryService.current_sales()` 已直接消费上述服务，为后续 F2 与页面共用保留实际查询接缝。尚未接入页面渲染或 HTTP 路由，现役 `/today`、Quality 和旧 authority 没有切换。本批不复制或调用旧 `refresh_settlement_and_inventory`。

测试扩展理由：原 Importer 测试覆盖导入/重放，不覆盖新 current 查询的来源选择、freshness、1:N 聚合和 Web query 消费。本批复用 `tests/test_order_observation.py` 的正式 Adapter/Importer/claim/mapping 夹具，在 `tests/test_current_sales.py` 验证临时 Runtime 导入→查询→重启/重放；查询前后全库逻辑摘要一致，未创建 Queue。另复用两个直接依赖文件内的明确用例，未运行整个文件或全仓回归。

验证记录：首轮 `tests/test_current_sales.py` 加 `test_order_observation.py::test_import_preserves_duplicate_identity_multiset_and_mapping_states`、`test_operations_web_read_models.py::test_today_uses_trade_day_summary_and_distinguishes_trustworthy_zero`、`test_today_does_not_query_a_guessed_trade_day_when_time_policy_is_unavailable` 为 **11 passed / 4 failed（11.66 秒）**。四个失败分别为夹具访问不存在的 `AutomationRun.status`，及三个故障模拟试图修改 append-only 事实；改用 `run_status` 和读边界故障注入，保留真实 DB guards。四项各复跑一次 **4 passed**；同批新增“较新采集失败”用例因夹具未先结束旧 UI 占用而失败，使用已有 `finish_run` 收尾后该项仅复跑一次 **1 passed（2.31 秒）**。中间批次为 **4 passed / 1 failed（5.19 秒）**。累计 **16 个定向用例有通过证据**，不是一次完整 suite 结果；目标文件 Ruff、严格 UTF-8 回读和 diff 检查通过。

下一步仍由本会话 F1 实施者负责：补齐真实明日备货证据后确定其持久输入合同，并继续 SKU 全范围归属、provider cadence/Health/Recovery 与同源 Web 展示。首批 freshness 字段不是 S0–S4 Health，也没有触发恢复或授权 gate；完整 F1-AC01～06 未完成。新增生产持久结构前仍须说明现有模型缺口。没有部署、生产 DB 修改、真实平台写或 authority cutover。

## 10. 订单来源到 Web 的隔离接线（2026-10-03）

用户继续要求推进不依赖现场的部分。本批补齐正式订单导入 → `CurrentSalesQueryService.read_all()` → `/today` 与 `/database/quality` → 既有 HTML renderer 的最小只读链。平台总量与品种等级明细复用同一次 SQLite 读取快照，整批只做一次来源资格校验；分页只切展示行，不以当前页计算总量。总量相同但明细冲突时，总量仍返回冲突与缺失数量，不能把抵消误当一致。没有新增持久结构、后台任务或写责任。

`create_application(..., current_sales_expected_cadence=...)` 显式注入正 cadence 后，仅这两处页面改用新查询；默认 `None` 与现役启动入口保持旧读源。该参数供隔离接线验证，尚不是完整 authority cutover：其他销售分析、历史结算、决策和 Health 消费者未在本批迁移，不能启用到生产后声称已经统一。新页面显示当前交易日累计销量、单位、完整订单来源、观察起止和状态；可信零、缺失、partial、过期保留值与冲突分别呈现。不补成交金额、均价或 SKU 归属；实物库存保持独立参考。质量页不支持的日期或平台返回不可用，不退回 Settlement。今日页链接至同源质量页，分页保留筛选条件，既有认证与登录 CSRF 流程不变。

测试扩展对应的生产风险是页面补零、过期续鲜、混用旧 Settlement、总量掩盖明细冲突，以及读路径产生副作用。原有查询单元测试未经过 HTTP/renderer，因此在原 `test_current_sales.py` 复用订单 Adapter/Importer/Run 与 Web 登录夹具，增加七种临时 Runtime 场景；没有新增测试框架。检查未登录重定向、登录后两个真实路由、异常筛选、单一读源、业务数据库逻辑摘要不变和未创建 Queue。冲突场景使用两个独立合法 Run 的合成重叠观察，不修改 append-only 数据。

验证：本批首轮为 `tests/test_current_sales.py` 加既有 Web 两个指定测试函数，共 **15 passed / 7 failed（16.74 秒）**。发现并修正今日页沿用旧标题/说明的问题；另修正新增夹具的大小写/排序预期、同 Run 异内容导入及零数量订单。保留 Importer 原约束，七项各复跑一次 **7 passed（15.04 秒）**。renderer 调整后，仅重跑默认读源两个指定函数的三个参数用例，**3 passed（4.31 秒）**。本批共 22 个不同用例有通过证据，非一次完整 suite；目标文件 Ruff、严格 UTF-8 与 diff 检查通过，未运行全量回归或 CI。

当前完成的是订单来源的页面接线与隔离 HTTP 验证，没有启动实际 Web 服务或做浏览器视觉验收。冻结期正式 Adapter/Importer、SKU 全覆盖归属、provider cadence 与 S0–S4 Health/Recovery 仍由本会话 F1 实施者继续；需要真实明日备货窗口的部分保留现场依赖。没有提交推送、部署、生产 Runtime 修改、平台写或 authority 切换，F1 功能验收尚未完成。

## 11. 订单 Provider 健康与只读恢复（2026-10-03）

复用与具体缺口：只返回 freshness 会使无人接管的缺失长期停留在页面，也不能区分实际恢复失败、UI 排队和人工暂停。现有 Worker Recovery 处理宿主/Worker 故障，不能代替业务 Provider 校准；常规 FULL_MARKET_SCAN 窗口会过期/合并，旧订单 composition 还带结算/库存后处理。因此新增 `CurrentSalesRecoveryService` 仅组合现有 Automation Job/Run/link/event/lease 与 OrderScanHandler/Adapter/Importer；两个显式 Job 配置使用已有 MANUAL_ONLY 父调度及 CHILD_ONLY 订单子任务。没有新增表、Schema、持久状态机、Queue、daemon、account 维度或平台写 handler。`current_sales_recovery_jobs()` 只返回待配置对象，不自行写配置；非本组 Job 存在时拒绝启动该隔离 composition，防止接管旧任务或被旧 handler 消费。F3 需把组合接入正式 Automation host 后统一切换，不能直接部署本隔离入口代替现役调度器。

实际链为 `CurrentSalesRecoveryService.run_cycle()` 读取正式 selector → S3 缺失/失鲜时创建持久恢复 Run → 原 AutomationService 的 UI gate/claim → 父任务原子交接 ORDER_SCAN → Reader/正式 Adapter/Importer → selector → 健康与现有 Web。这里注入的是 Reader 协议，没有构造影刀 transport，也没有旧 post-import 回调。新鲜度仍使用显式 provider cadence：首个超期周期为 S1，第二个周期起无合格备用来源则 S3；没有合格历史事实时直接请求恢复。S2 只接受同范围且新鲜的另一合格直接 Provider，当前订单 composition 尚未接入实际 fallback，S2 只有纯合同测试证据。

恢复事实由既有 Run 终态和事件派生，不另存恢复状态。每个事实基线的自动请求使用稳定幂等键并与请求事件原子落库；暂停和有效 UI 占用保持 S3/Automation 等待，重启后继续同一 Run。普通 Timeout/局部 SKU 失败仍为 S3，失败后转 Human 排查，不因时间推移或轮询自动再试。只有可信 Reader 明确发出 `ConfirmedCalibrationFailure(scope="PLATFORM", evidence_sha256=...)`，且对应子 Run 持久失败事件存在，才显示 S4；该接口要求真实采集实现提供平台级失败证据，当前测试使用合成摘要，不代表平台现场已失败。合格导入不因随后 ACK 失败而失效。排队跨 cutoff 的旧子任务在读取前 SKIPPED，新交易日使用自己的恢复请求。

人工重试接口为 `request(now=..., retry_of_run_id=...)`，引用当前终态恢复 Run；同一前序只生成一个后继，重复调用与并发调用复用同一结果。活动恢复不会因不同点击再创建一份。成功取得新鲜合格事实后恢复 S0。该命令目前供可信宿主使用，尚无已认证的 Web 重试按钮，不能把页面“显式重试”的说明当作操作者入口已经交付。两个既有页面读取同一派生健康结果与下一步；GET 不排队、不重试。质量页紧凑表格原先隐藏 detail，现通过该页 notice 展示处理说明。

新增验证覆盖的风险是重复恢复、排队误判 S4、宿主异常冒充平台故障、跨日错读和导入后 ACK 失败导致合格事实丢失。复用已有订单 fixture、Automation lease/dispatch、Web 登录夹具，新增 `test_current_sales_recovery.py`，没有另建测试框架。隔离链还比较所有非 Automation/Order 表前后内容，证明不生成销售 Task、不改 Settlement/库存；HTTP 读取比较全库逻辑摘要。四个测试文件内的定向记录：首批 **11 passed（22.74 秒）**；追加并发/ACK/跨日与七个现有页面场景 **10 passed（32.52 秒）**；HTTP S4 与两个既有依赖回归 **2 passed / 1 failed（13.95 秒）**，失败暴露质量页隐藏说明；修正后该失败项仅复跑一次，并随重试接口调整重跑三个对应案例，**4 passed（21.29 秒）**。共 24 个不同用例有通过证据，不是全量回归；目标 Ruff、严格 UTF-8、AST 与 diff 检查通过，新文件格式化前后 AST 相同。

剩余业务缺口仍由本会话 F1 实施者承担：真实 UIA Reader 与冻结期来源资格/持久合同、SKU 全交易日归属、实际 fallback、正式 Automation 宿主和人工重试入口、Incident/Outbox 以及写授权的 S2 确认/S3 覆盖/S4 风险增加阻止尚未闭合。本批健康结果是诊断与恢复输入，不授予写权限，也没有接入 Emergency 下架。没有运行全量回归/CI、生产服务、部署、真实平台写或 authority cutover；F1 功能级验收尚未完成。

## 12. 恢复管理入口与有证据的 SKU 投影（2026-10-03）

本批更新第 11 节的人工入口与 SKU 缺口。现有“业务管理”页新增当前销量只读恢复表单，POST `/management/automation/current-sales-recovery` 沿用 Session、MANAGE_BUSINESS、CSRF 与 PRG，不新增认证层。服务请求绑定页面交易日、当前恢复前序，并把已认证主体保存到同一持久请求事件；旧日表单、其他恢复前序、缺失 CSRF、无权限和未启用读源均不能创建请求。首次请求、终态重试和重复提交复用原有幂等链，GET 不排队，HTTP 不运行 Reader。专用恢复 Job 不再出现在普通定时扫描表单中，通用配置路由也拒绝将它改成定时销售扫描。暂停或配置不完整时不给出可执行表单；宿主配置仍由部署入口管理。

隔离旅程已通过真实 WSGI 路由：登录 → 管理页请求 → 持久 Run → 后台读取失败 → 管理页重试 → 重复提交不重复创建 → 重启后的既有 Automation 执行 → 合格导入 → 今日、质量和管理页显示 S0。没有通过 Web 请求直接调用采集器；正式生产宿主尚未安装/接线，不能把此隔离旅程写成部署完成。

SKU 证据缺口有明确实现依据：`MasterDataManagementService._import_payload()` 的历史导入事件只保存记录数量与文件摘要，MAPPING_MUTATION 保存变更请求的新行；订单 Importer 也只保存 accepted mapping version，不能据此重建任意时刻的完整旧映射。因此不为当前 1:1 映射默认补历史证明，也不新增历史表。本批复用现有 DB authority、快照摘要与不可变事件，支持“在完整累计时段开始前已进入 DB 权威，之后没有相关变更”的可证明子集。时间等于覆盖起点也不当作已在此前生效；读时有更新、在日内/边界才 cutover、仍用工作簿或摘要不匹配均不投影。

`CurrentSalesQueryService.read_all()` 在原订单读取事务内取得映射证明，返回 `CurrentSalesView.sku_projections`。每个 `CurrentSalesSkuProjection` 保留原始聚合 `source`（包括 quality/freshness）、SKU/数量或缺失、原因、映射快照摘要及权威事件引用。校验覆盖起点到观察结束的所有有效期边界，每个片段及端点均须有 VERIFIED 映射且始终唯一对应同一 SKU，数量单位也须一致；当前 sale_enabled 不参与历史归属过滤。1:N、日内 SKU 切换、映射缺口和单位不符只阻止 SKU 投影，不丢失合格聚合、不扩大 Health 影响。今日和质量表增加 SKU 归属/未证实原因。已有完整历史、但日内发生过映射变化的更一般场景，仍不尝试恢复或分摊。

验证复用已有 Web 登录、订单 Adapter/Importer、受控主数据 Import/Compare/Cutover 与工作簿夹具；新增 `test_current_sales_mapping.py` 的原因是既有测试没有证明整个累计时段的唯一归属，时间固定在夹具入口，没有改写不可变历史或删除 guard。两批恢复入口/认证回归分别 **14 passed（15.41 秒）**、**3 passed（3.24 秒）**；映射场景 **10 passed（7.44 秒）**；原当前查询及新增切换边界 **20 passed（15.55 秒）**。本批四文件内共 47 个不同定向用例通过，没有失败或全量回归。测试验证普通业务表和 GET 全库逻辑摘要不变；目标 Ruff、UTF-8/AST/diff 检查通过，格式化前后 AST 相同。

本会话 F1 实施者继续负责真实 UIA Reader/冻结期资格及导入、实际备用 Provider、正式 Automation 宿主、Incident/Outbox 和写授权健康门禁。涉及历史变化的 SKU 归属保留缺失，不能用本批稳定映射子集代替所有历史情况。没有启动生产服务、切换生产读源、操作真实 Runtime/平台、提交推送或部署；完整 F1 功能验收仍未完成。

## 13. 写授权的观察健康门禁（2026-10-04）

用户要求继续推进除实机外的部分，并明确裁决“涨价降低风险，降价增加风险”；已同步到业务合同 §13。上架按风险增加、下架按风险降低；混合调价批次包含降价即按风险增加处理。方向按 Task 的预期旧价格与目标价格判断，既有成本下限、identity/mapping、expected old、授权有效期、写前读取与写后回读仍适用。目标已由合格当前观察满足时，沿原零写收口，不因当前销量观察缺失要求额外写授权。

具体缺口：此前 S0–S4 只供诊断和恢复消费，用户可能在观察失效后仍沿普通执行入口提交降价/上架；仅在 Web 加提示也不能防止已接受授权排队期间事实恶化。本批直接扩展现有 `ExecutionAuthorizationApplicationService` 和 `TaskExecutionCoordinator`，复用确认摘要、不可变 continuation envelope、Task 审计、过期与 RECONFIRM 收口，没有新增表、状态机、Queue 或 blocker Service。

隔离接线仍由 `current_sales_expected_cadence` 显式启用；Web 与授权服务消费同一当前订单查询/健康逻辑，默认生产启动配置未变。预览把平台、交易日、cadence、健康级别、确认方式、风险分类、来源引用/摘要及恢复 Run 绑定进确认摘要；最终提交重新读取健康，不能靠客户端声称级别或已确认放行。S2 风险增加需单独勾选；S3 仅既有 `SYSTEM_ADMIN` 权限可显式覆盖，提交时再次核验权限；S4 风险增加拒绝。S3/S4 的涨价、下架可由具备既有提交权限的人员额外确认后继续。健康改善不要求重复确认，确认要求变高、跨交易日或 cadence 变化则重新预览。

价格最终授权沿既有原子 `accept()` 保存 envelope，Worker 前的 Coordinator 从持久记录恢复并在首次投递前再次检查。重启后丢失配置、旧 envelope 缺少相应授权、观察恶化或配置变化均以既有 RECONFIRM 结束旧授权；Task 保持待重新决定/确认，不自动补授予覆盖。已投递链路继续追踪及唯一 RECONCILE，不在健康门禁中猜测历史写入结果或重发。下架沿既有 v5 发布路径，在 Task 授权审计中保留健康确认；没有改造 v5 生命周期或执行协议。当前健康规则只作用于蚂蚁平台，没有新增 account scope 或跨平台阻断。

验证对应风险是客户端漏勾、越权覆盖、确认材料替换、排队后降级和进程重启丢失门禁。新增 `test_current_sales_authorization.py` 复用既有真实临时 Runtime、主数据、人工 Task、WSGI 登录、持久授权和正式 file Queue 发布夹具，没有新的测试体系或真实平台交互。真实缺失来源的 HTTP 旅程验证 S3→管理员勾选→持久交接→重启→发布；S0–S4 边界通过合成健康输入验证，S2 尚无真实 fallback，不能视为该来源的业务验收。已有价格执行/重启、UNKNOWN 唯一对账、v5 和零写结束用例作为直接回归。

三批结果为 **19 passed（18.92 秒）**、**9 passed（27.31 秒）**、**6 passed（7.21 秒）**；最后一批因调整配置绑定与摘要故障注入而定向复跑，四个测试文件共 29 个不同用例有通过证据，没有测试失败。最初 Ruff 发现一个新测试未使用导入，移除后目标检查通过；严格 UTF-8/AST、中文回读与 diff 检查通过。未执行全量回归、完整 CI、生产服务或实机链。

本批实现的是显式启用下的正式授权接缝，生产 Queue/Automation 宿主统一接线和 F3 authority cutover 仍未实施。真实 UIA Reader、冻结期输入资格/导入、实际 fallback、涉及历史变更的 SKU 投影以及 Incident/Outbox 仍由本会话实施者推进；不能以本批定向授权证据宣告整个 F1 或生产链可用。未提交推送、部署、改真实 Runtime 或操作平台。

## 14. 连续离线施工：宿主、正常采集与 Incident/Outbox（2026-10-04）

用户要求连续推进所有可推进部分，继续排除实机。具体缺口是：恢复函数缺少实际宿主入口，Web 与 Queue Service 的 cadence 注入未统一；只有 S3 恢复会让正常观察每次先过期再修复；健康诊断没有可重启的 Incident/通知交接。本批复用现有 Automation Run/事件、进程锁、heartbeat、Incident 和 Outbox，未新增表、Job 类型、并行恢复状态机或通用配置服务。

### 14.1 统一配置与正常观察

`PRA_CURRENT_SALES_CADENCE_SECONDS` 为唯一显式启动开关，空值维持既有路径，非空必须是正整数秒。Operations Web Settings、Web 查询/授权、Queue Service 的 Coordinator 和 Automation 宿主使用同一解析函数；不读取浏览器传入的配置。已接受的健康授权仍绑定自己的 cadence，后台重启后丢失或改变配置不默默放行。没有修改真实环境变量或配置文件。

`CurrentSalesRecoveryService.request_observation()` 复用现有只读父/子 Job 和 `ensure_run`：正常观察第一次到期（S1）时，一个合格基线只排一个普通读取 Run；事件使用 `CURRENT_SALES_OBSERVATION_REQUESTED`，与主动 Recovery 的事件区分。普通读取失败保持相应 S1，持续缺失到 S3 才持久请求真正 Recovery；只有 Recovery 的明确平台级失败可以 S4。成功观察形成新基线，按 cadence 持续读取；多次累计来源仍只取一个值，不相加。暂停不启动普通读取，合法 UI 占用继续沿既有 lease 等待；已排队的冗余读取如果发现新鲜合格事实则 SKIPPED，不重复访问页面。Adapter、Importer 与 Automation 的时间判断统一使用 Runtime 持久 TimePolicy，避免宿主加载策略后采集仍使用默认策略。

`scripts/run_automation_service.py` 在该开关下选择 F1 composition，沿用同一个 Runtime 对应的 `ProcessFileLock` 和 `AutomationHeartbeatStore`。空的隔离 Runtime 只配置原有两个读取/恢复 Job；已配置 Runtime 保留暂停和配置，拒绝混入旧 Job 或旧 handler 开关，不注册旧结算、库存回调、影刀 transport 或写操作。生命周期提供常规轮询、`--once`、STOPPED/FAILED heartbeat 和安全错误码；竞争进程拿不到锁时不覆盖运行者的 heartbeat。

Reader 必须由受信任的本地 composition 注入 `main(current_sales_reader=...)`，没有任意模块路径加载或从 Web 指定采集代码的入口。**当前 stock CLI 尚无已合格 UIA Reader，设置开关后直接运行会在打开 Runtime 前明确拒绝。** 这是待实机资格完成后的接入点，不是已可部署采集器。隔离测试实际调用同一 main/进程锁/循环/Adapter/Importer，注入合成 Reader；生产部署、真实 Reader 绑定及 authority cutover 仍保留给后续证据和 F3 授权窗口。

### 14.2 Incident 与持久通知交接

宿主在读取前后把健康状态投影到既有 Incident：`ORDER_PAGE_UNAVAILABLE` / `CURRENT_SALES_HEALTH`，保留平台和当前交易日，`blocks_finalization=false`，不进入价格 Emergency。相同基线、级别、恢复 Run、负责方和下一步不重复登记；恢复中由 Automation 执行，失败或暂停时管理页显示实际下一步。新鲜合格事实可结束当前 Incident；跨交易日仅结束旧当前观察责任并为新范围重新判断，明确不倒推历史平台恢复成功。

通知意图保存在不可变 Incident 事件内，再用该事件 ID 作 Outbox 幂等键。宿主每轮补齐没有 Outbox 的事件，包括已 RESOLVED 的 Incident，因此在“Incident 已提交 → 通知尚未入队”之间退出仍可重启续接。事件保存原 channel/内容，配置变化不改写旧通知。通知只含平台、交易日、健康和负责方/下一步，指向既有管理恢复入口；不含凭据、URI、token、经营明细，也不新建 Review。现有发送服务负责租约、重试和不确定交付；本次只用 `FakeSender` 验证，没有发送真实消息。

通知/Incident 投影异常不会阻止只读校准，也不把合格当前事实改判为 S4；本轮 heartbeat 的 errors 返回 `CURRENT_SALES_INCIDENT_SYNC_FAILED`，下一轮自动重试投影/补入队。进程退出则沿原宿主重启续接。Incident、通知都不承担自动下架授权，不生成销售 Task、Review、库存交易或平台操作。

### 14.3 验证与尚不可推进项

新增 `test_current_sales_host.py` 复用此前订单、恢复、Web 和 Queue 夹具，验证实际 main 启停/锁/重启/暂停、共同环境配置、正常 cadence 两次成功续读及失败转 Recovery、Incident 去重/跨日、事件提交后两处退出、Outbox 补齐与真实租约加 FakeSender 交付。原查询证明不能覆盖这些跨进程交接风险，因此补充该文件；原恢复与授权文件仅选直接受影响用例。

首批 **12 passed / 4 failed（14.15 秒）**；根因为既有状态转换事件把详情包在 `transition` 内，而新增通知补投只查了顶层，导致恢复通知遗漏，另一个断言也取错层级。修正查询/解包后四个失败项各复跑一次 **4 passed（7.95 秒）**。为避免通知故障阻断校准，新增隔离验证并把进程退出注入改为 `SystemExit`，连同直接恢复/授权回归 **16 passed（25.60 秒）**；正常 cadence 成功续读与宿主拒绝分支 **5 passed（5.08 秒）**。三文件共 31 个不同用例有通过证据，未运行全量回归或完整 CI。目标 Ruff、严格 UTF-8/AST、中文回读和 diff 检查通过。

当前可独立验证的查询、稳定映射投影、同源页面、正常订单采集调度、只读恢复、人工重试、授权健康门禁及 Incident/Outbox/宿主接缝已实现。剩余依赖不是待写的五个标签或占位服务：

- UIA 订单 Reader 的完整滚动/页面边界，以及“明日备货”冻结期的非空行、单位、交易日归属、重置与尾部资格仍需实机；在这些证据之前不编造累计 Adapter/Importer 持久合同。
- 实际备用来源尚未证明，S2 只有合成健康合同证据。不能把旧 Summary、未合格 QUICK 或内存构造对象接成真实 fallback。
- 日内曾变化的映射缺少可重建的完整历史；稳定映射子集外继续返回未证实，不补分摊或重写旧历史。扩建主数据历史超出本次最小 F1 子集，需另有实际输入依据。
- 正式部署和全消费者 authority 切换/旧链退役属于 F3 授权窗口；本批仅交付接线代码及隔离证据，没有启动实机或生产服务、操作真实 Runtime、推送或部署。完整 F1 业务验收仍未完成。

## 15. 冻结期 UIA 实读增量（2026-10-04）

用户随后授权实机验收。基于 F2 worktree 的 `bf93d38`，使用 `@oai/sky` 读取已登录的小程序；没有启动影刀、生产 Automation、Worker 或通知发送。沿用第 8 节已验证的 URI/登录结果，本轮未重新登录。实际保存的页面观察为 **20:03–20:11 Asia/Shanghai**，不能表述为跨 19:00 或跨 20:00 的连续实测。

- 首页 → 明日备货已获得非空明细：UIA 可读品种、附加颜色文本、等级、包装规格、汇总数量、金额和“没有更多了”。首页汇总单位为扎，明细规格为枝/扎；两次进入页面结果一致。详情页没有显式日期。本次证明非空字段及单屏尾标可读取，不证明 cutoff 重置、所有商品覆盖或空态可信零。
- 订单页可读明确选择日期、汇总、下单时间、商品等级、数量、金额及拆分的“第 / N / 次购买”。当前订单日期停留在自然日；尝试滚轮选择次日后回到当日，而选择前一日可以成功。由此推断存在未来日期限制，但页面未给出显式错误，不能推定具体解除时刻。
- 前一交易日首屏仅加载部分订单；滚动后收集完整明细和尾标，数量/金额与页头一致。明细包含前一自然日 18:00 后的下单时间，支持交易日并非自然日的日期语义，但不是对 18:00 临界点本身的连续证明。
- UIA 仍保留后台 Page-Frame，点击后的即时抓取也可能返回旧页面。Reader 必须等待目标日期/页面稳定，限定有效文档，按完整订单边界采集和核对汇总；不能合并整窗 document_text 或仅凭一次点击成功判定导航完成。日期滚轮需等待稳定后确认，文本点击不能代替已选值回读。

允许字段证据保存在 Git 外 `D:\PRA_Runtime\f1_uia_exploration\20261004`。发现记录 `uia-discovery-20261004.json` SHA-256 为 `31a01063a706a167ee06fc55f378472e6f69cee69230a8e3cde5e3aec75dbf54`；不保存凭据、完整 URI、买家信息或订单号到采集 JSON，真实经营明细不进入 Git。

本轮没有新增正式冻结期 Adapter/Importer 或合格自动 UIA Reader。实读订单在隔离 Runtime 的正式链回放见 F2 计划第 13 节；新日仍没有正式来源，结果为未知/S3，已验证不能以旧日订单填充或宣称当前链成功。下一实现责任仍在本会话：取得 18:00 重置与订单 rollover 的来源接管证据后确定冻结期持久合同，完成真实 Reader 和 Web 同源闭环。当前实机结果为 **部分证据通过 / 当前销售业务链未通过**，不是整包验收通过。

## 16. 累计观察的正式持久输入与同源接管（2026-10-04）

用户继续推进后，先补齐不依赖猜测平台日期的正式输入通路。具体事故是：把冻结页累计量写成订单会伪造订单时间/金额并污染历史事实，只留内存又会在重启后丢失。现有订单 Importer 的订单 DTO 不能承担累计事实；现有 Automation 事件可以保存完整白名单内容、摘要和 Run 绑定。因此增加 `current_sales_observation.py` 的输入 DTO、规范化、导入/复核函数，复用 Run 事件账本，没有新表、迁移、Service、调度器、account/page identity 维度或平台写。

- `CurrentTradeDaySalesCapture` 只承载目标交易日、采集区间、品种/等级/累计数量、单位、完整性/尾标及日期/页面证据摘要，不制造订单字段。现阶段只接收已验证日期基准 `EXPLICIT_PAGE_DATE` 或 `VERIFIED_CUTOFF_RESET`。摘要只是可信 Reader 已完成资格核验的引用，不能单凭哈希证明日期语义；页面标题和宿主时钟不是合格基准。上一节实读页面没有显式日期且未取得 reset 证明，**仍未被提升为合格事实**。
- 导入在 `BEGIN IMMEDIATE` 中重新验证 live claim、固定 F1 子 Job、平台/目标交易日/TimePolicy 和既有目标绑定；采集开始、结束与接收必须属于同一交易日。只接受扎、完整范围、严格非负整数及不重复的标准化品种等级。空集合须有可信空标记，缺失/部分页不补零。一个 Run 只保存一份事实，规范内容相同则精确重放，不同则拒绝；事件保存完整事实而不是只记“采集成功”。
- 同源查询在原 SQLite 快照内读取订单和累计事件，重建内容摘要/日期/Run 绑定，重复或损坏来源拒绝。两者统一使用原 selector、粒度聚合、freshness、SKU 归属和 Health；较新的订单累计值接管，不相加。旧累计证据仍保留，跨日不复用。
- 隔离宿主可选调用可信 Reader 的 `read_current_trade_day_sales_read_only(request)`。返回合格 Capture 则导入累计事实；返回 `None` 表示 Reader 根据实际页面确认可走原订单读取，交回既有 Handler。无该方法的 Reader 保持订单路径。错误/不合格 Capture 直接失败，不静默换成订单或零。沿用等待 heartbeat、lease、ACK 和 Recovery；已导入后 ACK 丢失不抹掉事实。Closing 始终使用历史订单方法，不调用累计入口。

新增测试针对生产风险是累计事实重复落库、失效 claim 越权落库、错误日期/部分页被当零，以及同宿主中污染旧日 Closing；此前只有纯 selector 的合成累计对象，不能证明持久化和宿主接线。复用既有 Runtime、Reader、映射、库存和 Web/Supply 夹具，新建一个聚焦测试文件。首批累计链及原查询文件 **30 passed（26.59 秒）**；追加新日累计/旧日 Closing 共存及直接 Recovery/Supply 回归 **6 passed（16.01 秒）**。共四文件、36个不同用例通过，无失败复跑，未运行完整回归/CI。新增文件格式化前后 AST 一致，目标 Ruff、严格 UTF-8/中文回读和 diff 检查通过。

本批为 **CUMULATIVE INPUT IMPLEMENTED / TARGETED PASS**，不是实机日期资格通过。尚待真实 UIA Reader 解析/采集、冻结页 reset 与订单 rollover 资格证据及实际同源页面旅程；没有启用 stock CLI、生产服务、迁移真实 Runtime、发送通知、写平台、推送或执行 F3 authority 切换。下一实现责任仍在本会话。

## 17. UIA 解析与同源页面增量（2026-10-04）

基于累计输入提交 `3cb60b9`，新增 `mayi_huatuan_uia.py` 纯解析/聚合模块，复用正式订单 Capture、Adapter 和累计 Capture。当前缺口是 UIA 中保留后台文档、跨屏重复卡片和不完整卡片，不能直接把整窗文本当成业务事实；不新增 transport、服务或持久表。

- 只处理现场布局最后一个 Page-Frame 的文本子树，拒绝仍打开的日期选择器；这属于已观察布局的解析假设，不是通用可见性证明。驱动仍负责导航、稳定读屏和实际滚动。
- 订单扫描核对明确日期、扎单位、稳定页头总量/金额、完整卡片、相邻视图重叠及尾标，最终明细求和必须匹配页头；第二个视图起须由驱动确认实际滚动。临时订单标识仅用于单次扫描去重，不进入正式 DTO。日期漂移、卡片变化、跳屏、未证实空态拒绝，不补零。复购序号缺失保持空，重叠可补齐但冲突拒绝。
- 明日备货解析品种、等级、包装单位、累计数量、金额列形态和尾标；金额仅做布局校验，不伪造成订单。当前只支持现场已观察到的单屏结构；升级为累计 Capture 还需首页扎数核对和独立合格日期证据，页面标题加时钟仍拒绝。多屏冻结页、空态可信零和一个订单多商品卡片尚未支持。
- 再次通过 `@oai/sky` 实读得到的单屏订单树，经新解析器进入正式 Adapter，结果 ACCEPTED，真实复购序号保留；冻结树字段解析成功，尝试以标题/时钟赋予日期资格被拒绝。采集文件已脱敏，未导入生产或作为新日合格来源。原始记录在 Git 外本地证据目录：`order-uia-native.json` SHA-256 `a225722cba01de435bb9cdc952923071a2fbe6d47bdf31b45156c1604060955a`；`frozen-uia-native.json` SHA-256 `091d4a77a80b6bd9d3106e13cf9cb1353b096e3c6ca34364a07e36cf45b4d93e`。

浏览器隔离验收发现累计来源仍被今日/质量页固定写成“完整订单页”。现已按持久来源统一显示“明日备货累计观察”或“完整订单页”，供给页同时显示来源及凭据；今日动态改成标题与说明分行，避免长说明把标题挤成逐字竖排。真实浏览器确认今日、质量、供给均读取同一个合成累计来源；该结果不是实机日期资格通过。

新增测试针对后台文档混入、跨屏重复/漏单、未证实日期/空态被接纳和业务来源误标，沿用订单 Adapter 与 Runtime/Web fixture。本轮四文件内 **28 个不同定向用例通过**：首轮订单解析及既有 Adapter 25 项、累计来源 Web 与 Supply 2 项；新增实际滚动约束后重验解析 15 项，其中新增 1 项。累计 pytest 约 9.15 秒，无失败复跑；目标 Ruff 通过。没有完整回归或 CI。

当前为 **UIA PARSER IMPLEMENTED / LIVE SNAPSHOT PARSE PASS / ISOLATED WEB PASS**。自动导航及无人值守 Reader 尚未接成 stock CLI；18:00 reset、订单 rollover 的现场证据仍缺失，当前销售实机闭环仍未通过。不能用解析成功、历史订单成功或合成浏览器数据宣称生产采集可用。下一步必须在实际边界时段观察并核定日期语义，再完成受支持的 Reader 接线；未启用无人值守等待、生产服务、平台写或 F3 切换。

## 18. 今日供应的人工确认（2026-10-06）

负责人在本会话明确确认：“我已经人工确认0点就是今日供应的重置的时间”。据此将**首页今日供应于 Asia/Shanghai 00:00 重置**记为人工确认的平台事实，不再作为未知项。该确认对象是“今日供应”；没有确认“明日备货”的重置或累计覆盖区间，也没有确认订单页接管时刻，因此不改变18:00经营交易日 TimePolicy，不将备货页直接提升为合格新日销量来源。

本次零点前定时核验遇到小程序登录页，未取得业务基线；用户恢复登录后取得的零点后观察只证明页面恢复可读及订单默认日期已进入10月6日。相关记录保存在 Git 外 `D:\PRA_Runtime\f1_uia_exploration\20261005\midnight-20261006-blocked.json` 和 `20261006\midnight-login-recovered.json`，不能补称为 Agent 已连续观察到重置。随后用户明确取消定时任务，`automation` 已删除；不再等待下一边界或自行恢复定时核验，不重复要求负责人证明今日供应零点重置。

## 19. 有界订单 Reader 与实读零销量链（2026-10-06）

用户要求推进至实际依赖阻断。纯解析器无法负责目标日期选择后的稳定回读、采集期间 lease heartbeat 和完整扫描退出；因此在原 `mayi_huatuan_uia.py` 中补齐 `MayiHuatuanOrderUiaReader`，复用正式 Order Reader/Capture、Adapter、Importer 和 Automation claim，不增加持久表、Queue、daemon、账号或页面认证层。可信本地 UI port 负责导航、每次新抓取和真实滚动；Reader 负责 READ_ONLY/平台/目标日校验、禁止并发重入、时间与观察/滚动次数上限、两次稳定文档、相邻重叠、汇总与明细及尾标，长 port 调用回到 Reader 后也检查时间预算。失效 claim、登录页、旧快照、日期仍不可用、部分页或 UI 异常都不能返回零；port 异常只保留固定错误码，不公开原始字段或 URI。

通过受支持的 `@oai/sky` 实际将已知非空历史订单切换到明确选中的10月6日，回读两次原生文档一致。当前空订单资格限定为完整活动文档内唯一“暂无订单”，数量/金额/买家/均价全部为零、单位扎，且没有订单卡片或加载/错误文案。后台保留的登录文档不用于判断当前登录状态；空态资格也不扩展到明日备货。

实读空页进入新 Reader → 正式 Adapter/Importer → 隔离 Automation → 当前查询，得到 **CONFIRMED 零销量 / S0**；重建服务复用持久来源，认证后的今日/质量页回读一致，库存未变。与上一日非空日结同 Runtime 的进一步回放见 [F2 第16节](task13_7_f2_trade_day_operating_cycle.md#16-实读新旧日的同-runtime-隔离组合2026-10-06)。这更新的是该明确日期范围的实读快照回放证据，不改写第15/17节当时缺新日来源的失败结果，也不是现场跨零点连续验收。

新增测试针对错选日期或旧文档被当作新日零、未知空态被误判、claim 丢失后继续滚动、无上限等待及重启重复采集的风险；扩展原 UIA/宿主 fixture，并通过实际 `main(current_sales_reader=...)` 验证宿主入口。三个测试文件内 **50个不同定向用例有通过证据**，累计 pytest 约14秒；没有全量回归或 CI。保存快照的两次隔离回放是额外的限定业务证据，不计入 pytest 数量；完整 Gate 尚未完成。

Git 外证据目录 `D:\PRA_Runtime\f1_uia_exploration\20261006`：初次样本 `order-reader-snapshots.json` SHA-256 `f95d4103b680c4ca536870385ddcbcbfcc2d8f87855f46400103063ba5007ada`；单日回放脚本 `reader-live-snapshot-acceptance.py` SHA-256 `9a60e30be3454d9714e5abad54225712a59ab441345fbbaa73ef37faad68d7fb`；结果 `reader-live-snapshot-result.json` SHA-256 `d80e0b7f37e408d8a1d17a4b54d3f6067a8336d99523f9bb3b74bb3d21be4055`。仅保存允许字段、实际读取时间和脱敏临时序号，没有凭据、完整 URI、买家资料或真实订单号；真实经营数据不进入 Git。

当前状态为 **ORDER READER CONTROL IMPLEMENTED / SAVED REAL UIA CURRENT ZERO REPLAY PASS**。本机 `@oai/sky` 可在 Codex `node_repl` 交互工具中使用，但独立 Node 进程无法解析该包，后台 Python 也没有已接入的 UIA port；接口和回放 port 不能宣称是真实后台驱动。stock CLI 继续在缺可信 Reader 时于打开 Runtime 前拒绝，URI 自动启动/登录及无人值守桌面接线未完成。“明日备货”的交易日和累计覆盖区间仍没有合格证据，今日供应零点重置不能代替它；订单可选择新日的首次时刻也未证实。多商品订单、多屏冻结页仍不扩展到未观察布局。

下一施工仍由本会话 F1/F2 实施者承担：有受支持的后台 UIA 接入后完成真实 port；取得明日备货日期/覆盖资格后完成累计 Reader 和实际接管。依赖不具备时保持明确缺失，复用现有人工恢复入口，不假填日期、不导入不合格累计事实、不自行启用生产或扩大真实操作授权。定时任务维持取消，没有推送、部署、真实 Runtime 修改、通知发送、平台写或 F3 authority 切换。

## 20. 独立 Windows UIA 驱动与实际宿主（2026-10-06）

本次关闭第19节的后台 UIA port 缺口。`app/adapters/mayi_huatuan_windows_uia.py` 通过公开的 Windows UI Automation SDK 直接接入小程序，复用既有有界 Reader、Capture、Adapter、Importer、Automation claim 与宿主，不依赖 Codex 交互工具包或内部 helper 协议，不使用影刀。新增的是 Adapter 内桌面驱动，没有新增业务 Service、持久表、Queue、账号 scope 或页面认证层。公开依赖及线程约束参考 [SDK 原仓库](https://github.com/yinkaisheng/Python-UIAutomation-for-Windows)和 [Microsoft UIA 线程说明](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-threading)。

驱动在每次操作前重新抓取 UIA、确认解锁且连接中的桌面和目标前台窗口，操作后回读；唯一目标窗口、活动文档、日期滚轮和实际选中日期均来自现场布局。只导航首页/订单/日期及滚动，不操作商品或发消息。采集必须读到完整明细/汇总/尾标，或符合既有严格资格的完整空态。订单搜索资格单独读取活动文档内真实可编辑子控件，要求输入为空；占位 wrapper 的 Value 不作为输入，也不写入树或 Capture。搜索仍生效、输入不可读或布局不识别时失败，不能假定返回首页已经清空筛选。

每次读取由一个可终止的自有进程持有 COM，父宿主持续续租；失去 claim、达到300秒读取上限加5秒进程启动预算或子进程退出时拒绝结果并结束自有进程，不结束微信。页面切换遇到 `UIA_E_ELEMENTNOTAVAILABLE` 时丢弃整个部分树，最多重新抓取3次；其他 COM 错误不泛化重试。异常日志仅保留固定原因、异常类型、源码位置与 HRESULT，禁止原始控件内容、URI 或凭据跨进程/进入公开记录。

stock CLI 现有显式入口 `--windows-uia-read-only`，要求 F1 cadence 已配置、固定平台及隔离 F1/F2 组合；缺依赖、同时注入 Reader、混用旧 handlers 或单独传 URI 参数时在打开 Runtime 前拒绝。宿主解释器需项目 `windows-uia` optional extra：固定 `uiautomation==2.0.29`、`comtypes==1.4.17`，只作用于 Windows。本次仅在 Git 外依赖目录安装 SDK，没有改生产解释器。可选 `--miniprogram-uri-file` 只读取本地 UTF-8 business URI，在目标窗口缺失时打开并复用已有登录；登录失效立即失败，没有新增凭据输入功能。URI 冷启动仅有模拟验证，未把已登录窗口验收写成新的自动登录验收。

独立程序已自动完成：首页→订单管理→选择目标日期→稳定读取→正式 Adapter。所选当前日空订单与历史日非空完整文档均 ACCEPTED；本机公开 UIA 一次返回全部已加载明细和尾标，所以实际采集没有使用跨屏滚动，不能宣告该分支已实机通过。加入搜索资格后，进一步通过真实 stock CLI 和同 Runtime 的 F1/F2 组合，详见 [F2 第17节](task13_7_f2_trade_day_operating_cycle.md#17-真实独立-uia-宿主的同-runtime-旅程2026-10-06)。这是实际驱动采集，不再只是保存快照回放；仍限定于现场已观察布局和所选日期。

新增测试覆盖断开/锁屏、焦点变化、模糊/缺失窗口、失效登录、URI 启动范围、过期 COM 树、筛选空态、子进程卡住、claim 丢失、私密异常和 CLI 接线/启动拒绝。最初驱动序列化缺原生 Page-Frame 后缀曾造成3项失败，宿主 fixture 计数器类型误用造成1项失败，分别修复后仅定向复跑一次；初次收集的保留参数名错误也已修正。两个文件内 **40个不同定向用例有通过证据**，累计 pytest 约28秒，目标 Ruff、UTF-8/AST/TOML/diff 检查通过。搜索 wrapper 的实机误判及修复后的单次完整旅程记录见 F2 第17节；格式化前后 AST 一致，不为格式化重跑已有效的验证。没有全量回归或主动 CI。

Git 外证据目录 `D:\PRA_Runtime\f1_uia_exploration\20261006`：独立采集脚本 `windows-uia-reader-acceptance.py` SHA-256 `4cc091f962400124028f19acb9db0bd1f61c827db4acca0a7725950440ca8d33`；初次当前/历史 Capture 分别为 `windows-uia-current-capture.json`（`685ad4d5acafdc65f34b84684cd96275c64a55e6045f6361648bd1216c280a33`）和 `windows-uia-historical-capture.json`（`57d74da5073d67644107b42fd9922f8a14ae470eded647b9cf376cc40d965fdf`）。仅 Capture 的允许业务字段持久化，原始树、搜索值、买家资料、真实订单号及完整 URI 不保存，不把真实经营数据提交 Git。

最新状态为 **LIVE WINDOWS UIA ORDER READER / ISOLATED STOCK HOST PASS，F1整包尚未完成**。仍缺“明日备货”的交易日与累计覆盖资格、实际累计→订单接管，以及多屏冻结页/多商品订单的已观察布局；不能把今日供应00:00重置当作它们的证据。URI 冷启动、失效登录、多屏自动滚动仍缺相应实机验收，完整 Gate 待对应范围授权。定时任务保持取消，不等待下一边界；没有推送、部署、生产 Runtime 修改、真实通知、商品写或 F3切换。下一实际依赖是合格冻结来源证据，后台订单接入已经具备。

## 21. 今日供应保留旧选中日期（2026-10-07）

负责人新增现场发现：“重置后‘今日供应’页面依旧显示上一日交易信息，需要手动切换日期到最新”。本次接受为人工报告的平台行为；没有将其写成 Agent 已重新实机验证。第18节的00:00重置确认保留，但重置不意味着页面自动选择新日，也不能要求历史日记录随之消失。上一日信息可以是所选历史日的有效事实，不能据此判断当前交易日销量或重置失败。

采集合同明确区分实际选中日期、页面事实和读取时刻。读取今日供应必须先选择任务要求的目标日期，再在刷新后的活动文档中回读实际选中日期及相应数据；标题“今日供应”、宿主时钟、点击成功或页面仍有旧数据都不能代替日期校验。“最新可选日期”也不能直接替代任务的目标交易日，尤其既有18:00经营 TimePolicy 与自然日可能不同；目标日期无法选择或回读不匹配时保持缺失，不借用旧日数量或补零。

现有 `WindowsOrderUiaPort._open_order_date_read_only` 已显式选择订单目标日，`MayiHuatuanOrderUiaReader._stable_order_view` 回读明确日期并等待稳定文档。其首页等待仅定位导航入口，没有读取或导入今日供应的日期/销售量，因此本次发现不推翻第20节限定日期内的订单验收，也不需要新增一个无调用方的今日供应 Reader。

“明日备货”仍是已确认的冻结期来源。今日供应的日期控件是否影响首页明日备货入口、切换后备货明细是否归属同一日、累计范围是否覆盖该经营交易日，尚无对应证据；不能把今日供应手动选日直接提升成明日备货的日期资格。这些后续核验由本会话 F1/F2 实施者承担，沿用已有只读授权；没有重建定时任务或等待另一窗口。本轮只修正事实与采集合同，进行 UTF-8、引用和局部 diff 检查，不运行 pytest、全量回归或真实平台操作。

## 22. 今日供应逐次选日实机确认（2026-10-07）

本轮使用受支持的 `@oai/sky` UIA 与截图，在已登录小程序只读核验第21节报告。首次进入“今日供应”，活动文档的选中日期仍为2026-10-06；打开日期选择器时，滚轮已居中显示2026年10月07日，但确认前正文仍归属旧日。确认选择后，重新采集得到2026-10-07及变化后的销售汇总、接单状态，两次稳定回读一致。

确认后的第一份过渡观察出现日期标题先变、正文仍保留旧数据，UIA也尚未完成切换；此观察已排除，不作为成功证据。**退出后重新进入“今日供应”又回到2026-10-06**，两次新采集一致。因此每次进入都须显式选择任务目标日，并等待活动文档的日期与数据稳定，不能依赖上次选择、滚轮默认值或已变化的标题。核验结束再次选择2026-10-07并完成两次稳定回读，页面停留于该日。

切日前后首页允许汇总字段相同；“明日备货”的完整有效文档均为“商品名称 / 汇总数量 / 金额 / 暂无信息”，未读到明确日期、非空明细或“没有更多了”尾标。两侧重复观察一致，但只能记录**同为空态、变化未证实**，不能据此认定日期控件独立或联动，也不能形成可信零、交易日或累计覆盖资格。冻结来源仍为“明日备货”，不改用今日供应销量。此次没有跨午夜连续观察，第18节00:00人工确认与本次页面选日证据分别保留。

Git外证据为 `D:\PRA_Runtime\f1_uia_exploration\20261007\supply-date-switch-live-1791309271949.json`，SHA-256：`5b691bb0e49e1877f74657287f2d3b53494a3bcbfa68319633f333fbd56de17a`。文件显式UTF-8保存并回读，仅保留允许业务字段、观察范围、切换对照和拒绝的过渡状态；有实际采集区间的样本记录区间，早期未记录精确时刻的样本不把落盘时间冒充读取时间。原始树、截图、凭据、完整URI、买家资料和订单号不落盘，真实经营数值不进入Git。

本轮完成页面日期行为实机确认与文档更新，没有修改运行代码、导入生产Runtime、操作商品或发送消息；不运行pytest或扩大验证。现有订单Reader的显式选日合同继续有效，F1/F2整包及冻结来源资格仍未完成，定时任务维持取消，无部署或推送。

## 23. 负责人日期口径与冻结期运行链（2026-10-07）

负责人补充确认：“数据属于本销售日（18:00～次日18:00）”及“12:00已经确认过”，后者对应订单页接管。以[业务合同第10.4节](../business_contract.md#104-当前销量来源与1200接管负责人确认2026-10-07)为主要定义处；不再要求通过定时观察重复证明该业务口径，也不改写此前证据不足的历史记录。

缺口是stock Reader此前只有订单方法，18:00至次日12:00不能向既有累计导入入口提供合格Capture。新增 `MayiHuatuanCurrentSalesUiaReader` 复用有界订单Reader、只读port、Automation租约和现有事件账本：冻结期读取两次稳定首页汇总→两次稳定明日备货有效文档→返回首页两次稳定汇总，核对前后数量/单位及明细合计；非空必须有“没有更多了”，空态必须为明确“暂无信息”且汇总为零。使用 `OWNER_CONFIRMED_SALES_DAY` 与负责人语义摘要标记日期依据，不冒充实测重置；持久TimePolicy必须仍为18:00，否则拒绝把另一覆盖区间标为该负责人口径。跨12:00、目标日不符、旧快照、汇总变化、缺尾标或不合格空态均拒绝；午夜不更换销售日。

12:00后累计入口返回订单路径，原正式Handler显式选目标日期、稳定回读并导入完整订单；时钟不证明订单读取成功。Closing始终调用历史订单方法。Windows port新增只读首页/备货导航和已观察顶栏返回控件定位，进程宿主沿用有界子进程、心跳、claim丢失终止和错误脱敏；stock factory直接提供两个既有Reader入口。未新增表、Schema、业务Service、Queue、账号scope或helper协议客户端。

定向证明限四个既有测试文件：订单与冻结UIA、Windows port/进程、累计事件持久合同、stock CLI接线。共105个不同用例最终有通过证据，pytest累计约62秒。初批94通过、两个新导航夹具因连续读取不推进模拟时钟被拒绝为旧快照，修正夹具后两项仅复跑一次通过；新增正式组合用例因合成订单号不符合现有数字格式失败，修正该夹具后仅复跑一次通过。正式链验证冻结累计→历史Closing→重启不重读→同销售日12:00订单接管，新订单累计替换旧累计而不相加，历史来源和库存不变；另两个定向案例验证负责人覆盖口径与持久TimePolicy必须匹配。目标Ruff、UTF-8/AST/diff检查通过，四个格式化文件前后AST一致，不执行全量回归或主动CI。

随后用受支持 `@oai/sky` 重新取得六份真实允许字段样本：首页前基线、明日备货完整空态、首页后回读各两份。排除导航过渡文档并核对稳定汇总。保存样本回放新Reader与正式Automation累计导入，在新隔离Runtime得到合格冻结期来源，重启保留；F2通过明确合成结余/包装输入形成经营参考，库存不变。初次脚本遗漏既有Job必填 `enabled` 参数，保留失败Runtime，修正后在另一个新Runtime单次复跑通过约3秒。这是**真实允许字段的正式组件回放**，不是本轮独立Windows冻结驱动的无人值守实机验收，也不是跨18:00/12:00的连续观察。

Git外目录 `D:\PRA_Runtime\f1_uia_exploration\20261007`：`owner-qualified-frozen-samples-1791317718378.json` SHA-256 `2e06cb2119594955ccc9b342755119e0bba2a73086c3fa0da7480e7a4bd3e36b`；`owner-qualified-frozen-replay.py` SHA-256 `dfc0b3c82681babde73c5cbe25c52599d55de08da63d2bd83049028b1c081586`；结果 `owner-qualified-frozen-replay-result.json` SHA-256 `e273d8219283f0d86238051569d3215af01c8aca262792d5ed2bc4670347b6ba`。样本仅保存允许token和实际采集区间，不保存原始树、截图、凭据、完整URI、买家资料或订单号；真实经营数值不进入Git。

当前为 **MAIN RUNNING CHAIN IMPLEMENTED / TARGETED & SAVED REAL FROZEN INPUT PASS**。日期/覆盖与12:00接管的业务口径已确认，冻结Reader及累计→订单接管实现已补齐；整包验收仍缺独立Windows冻结驱动实读、多屏冻结页/多商品订单等对应布局、URI冷启动/失效登录等完整实机场景，真实备用来源和变化映射历史也未被此次证明。现有已登录订单stock宿主验收保留。正式部署与跨消费者authority退役仍属F3窗口；定时任务维持取消，无推送、部署、生产Runtime修改、商品写或真实消息发送。

## 24. 多商品订单核对与备货多屏（2026-10-07）

负责人打开一笔含两种商品的订单后，本会话通过受支持 `@oai/sky` 实读活动 UIA 文档，并以截图核对：每条商品各有等级、品种、包装规格、数量、扎单位和单价；一笔订单共用下单时间、总数量、合计和复购序号。明细数量与订单数量一致，单价乘数量的金额之和与订单合计一致。所选日期为2026-03-13；三次只读滚动取得相邻重叠和原生“没有更多了”，各视图两次稳定读取，共保存八份允许字段样本。真实订单号只在采集内存中临时去重，保存时替换为明确标记的本地序号占位；不保存买家资料、原始树、截图、凭据或完整URI，真实经营数值不进入Git。

订单解析器现将同一临时订单键对应到有序商品行组，各行保留共用下单时间和复购序号。多商品金额按可见单价乘数量计算，并核对订单合计；不能说明的折扣、运费或金额差异直接拒绝，不重复赋予每行整笔订单金额。单商品沿用订单合计语义。相邻视图整组比较与去重，同订单中的相同商品行仍分别保留，由既有Importer处理 occurrence；跨屏商品名称变化，即使数量和金额未变，也拒绝。至少一份视图须读全订单卡片；本次没有实现任意截断字段的猜测拼接。

负责人说明明日备货超过一屏很难出现，并确认按订单管理的多屏方式处理。为避免只读第一页造成销量少计，冻结Reader增加有界滚动、相邻完整行重叠、按品种/等级去重、数量变化拒绝和完整尾标结束，最后仍核对首页前后汇总与全量明细总数。Windows port每次刷新活动树，确认备货列头和前台窗口后，仅在明细表内作与订单相同的小幅滚动。复用现有Reader时间/页数上限、claim心跳与进程终止，不新增表、Service或Queue。截断行、缺重叠、缺尾标、汇总冲突等仍不能成为合格事实。这是**负责人确认的分页方式加实现与定向模拟验证**，不是已观察到真实多屏备货页。

保存的真实订单允许字段在新隔离Runtime回放有界Reader、正式Closing父子Automation handlers、Adapter、Importer和日结锁定；重启及相同维护请求重放保留同一历史来源、明细和复购序号，库存不变。历史日期不冒充当前销售日；映射明确为合成VERIFIED，仅证明解析与持久链路。本次读取实际跨度289.103秒，回放显式使用300秒上限，包含人工观察间隔，不能声称默认90秒或独立Windows无人值守多商品采集已通过。首版脚本误将既有维护接口返回值当成二元组，失败脚本和Runtime保留；修正后另建r2 Runtime一次回放通过约3秒。

Git外目录 `D:\PRA_Runtime\f1_uia_exploration\20261007`：样本 `multi-item-order-allowed-1791320518283.json` SHA-256 `ea1f55dd73b611b97e15e48d18049fac0a36dbb0446961ef57847cb78a54f98f`；通过脚本 `multi-item-order-formal-replay-r2.py` SHA-256 `7b7e5a97d0f6857a4a696526be4f080c60cab8f1f165aeee2566b465c42d039d`；结果 `multi-item-order-formal-replay-result-r2.json` SHA-256 `2d91814480f5dd1990f12951926cbf45c22d35b70a8e0bd6ee6f8c37d4b4f0a1`。

定向检查限四个既有文件：订单/冻结UIA、Windows port/进程、累计持久合同和Closing；131个不同用例最终通过，pytest实际累计约125秒。新增案例复用既有夹具，针对多商品漏计/金额重复分配、同订单同商品误去重、跨屏商品变化，以及冻结多屏缺行、变化和错误滚动页面等直接风险。一个新增测试先后误用不存在的方法和输入DTO属性，分别修正测试调用与断言后通过；其余通过证据不重复重跑。目标Ruff、UTF-8/AST与局部diff检查通过，没有运行全量回归或主动CI。多商品布局已实机核对；独立Windows冻结驱动实读、URI冷启动/失效登录及整包实机验收仍待完成。无生产Runtime修改、商品写、真实消息、推送、部署或F3切换；定时任务维持取消。

## 25. 保存凭据重登与午夜后接管修正（2026-10-08）

10月7日23:55的单次任务在导航首页后出现登录页，Agent此前错误地把可恢复的登录失效配置成终止条件，23:57停止，未取得合格临界前基线。负责人指出后，本会话使用受支持Sky UIA完成员工登录：仅复用既有无依赖Windows凭据模块读取配置对应的单条记录，凭据在Node内存传递，`set_value`填写刷新后观察到的输入框，回读仅判断匹配，再提交和稳定回读首页。不启动影刀、Worker或生产宿主，不保存凭据、完整URI或输入后的原始树。00:38提交后恢复业务读取。定时任务的错误终止条件已改为先使用保存凭据有限重登，凭据不可用、登录明确失败或需人工认证时才报告阻碍；任务保持PAUSED，没有新增日期或循环等待。这是本会话调度Agent的登录恢复证据，独立Windows后台Reader仍不内置凭据登录。

00:40至00:42取得首页/完整备货/首页各两份允许字段、订单默认目标日期及显式确认2026-10-08后的两份稳定完整订单。活动原生文档日期、汇总、商品、前一晚18:00之后的下单时间、复购序号与“没有更多了”均可读；订单数量/金额与明细一致。同期首页今日供应和目标日订单非零，备货汇总及完整空态为零。因此不能再把午夜后的备货空态作为当前零承诺。真实经营数值和商品名称只保存在Git外，订单号替换为明确本地序号，不存买家资料、原始树或截图。

复现证明旧Reader在午夜后、12:00之前会返回备货可信零，即使目标日已有合格非零订单；这属于已验证失败。最小整改仅调整现有读取窗口：18:00至午夜继续稳定备货读取，从午夜起交回既有订单Handler显式选日、完整性资格和正式Importer。目标日不可用或不完整保持未知，不回退备货零；午夜改变读取尝试而不改变18:00销售日，跨窗口批次拒绝。不把此次缺少临界前证据的观察写成精确00:00接管证明。日期依据摘要只保留负责人确认的18:00覆盖语义，移除已经不适用的12:00限制；历史事件与摘要不改写。主要定义见[业务合同第10.4节](../business_contract.md#104-当前销量来源与实际接管)。

正式回放先用既有订单Reader导入当前日；修正后另建r2隔离Runtime，以stock当前销量Reader和正式Automation/Adapter/Importer/selector重放显式选日的真实允许字段。得到当前CONFIRMED订单来源/S0，重启保留，库存不变；映射明确为合成VERIFIED，未把回放冒充独立Windows驱动实读。复用既有UIA/累计持久夹具添加“午夜后合格订单不得被备货零替代”风险用例，修复前确定失败一次（1.25秒）；整改后两文件81项通过（26.86秒），覆盖同销售日接管不相加、历史Closing与重启保留。目标静态、UTF-8/AST和局部diff检查通过，没有全量回归、主动CI、推送、部署或生产修改。

Git外证据目录 `D:\PRA_Runtime\f1_uia_exploration\20261008`：`midnight-login-recovered-1791391405879.json` SHA-256 `8ff5d099f346bf9ce3e77403b71f3399b37912651ab6466a029ecdab5eed9442`，包含原阻碍记录引用和明确不足的临界前证据；通过脚本 `recovered-current-order-replay-r2.py` SHA-256 `4bac44a04f376a4d60c189a7d353e92c307b477ba49326d89480377aa08a809e`，结果 `recovered-current-order-replay-result-r2.json` SHA-256 `c63a5b73c40bd02f2e9e801a7403adf93bba81aa08e3e1e8f16944d31f3d1a7c`，Runtime同目录独立保存。当前已完成保存凭据重登、午夜后目标日完整读取及修正组件隔离回放；仍不声称精确零点时刻、独立Windows登录恢复、URI冷启动或整包实机验收完成。无商品操作、真实消息或F3切换。

## 26. 跨日证据汇总与处理方案（2026-10-09）

**订单管理只在跨日结算时读取。日内销量来自明日备货和今日供应。** 负责人本次重申了已经明确的要求，纠正了此前把订单接进实时销量的方案。第9至25节保留历史实施与验证事实，其中订单作为日内来源、12:00或午夜订单接管的叙述不再作为当前业务规则。主要定义已同步到[业务合同](../business_contract.md#104-当前销量来源与实际接管)。

### 26.1 正确读取顺序

以10月9日销售日为例，统计范围仍为10月8日18:00至10月9日18:00，过零点不换销售日。

| 场景 | 数据入口 | 使用方式 |
| --- | --- | --- |
| 18:00至零点 | 明日备货 | 使用已确认属于当前销售日的完整品种/等级累计，核对汇总、单位、稳定读取和结束标记 |
| 零点后至18:00 | 今日供应 | 每次明确选择目标日并回读实际日期、汇总及完整商品列表；确认累计覆盖，替代之前的累计，不重复相加 |
| 已结束销售日的跨日结算 | 订单管理 | 显式选已结束销售日，读取完整历史订单、共用下单时间、复购序号和尾标，仅写历史日结 |
| 日内读取缺失或恢复 | 明日备货/今日供应的适用入口 | 记录失败并沿现有恢复处理，不回退订单、不使用旧日数据、不把空白备货页补成当前零 |

本次实读确认今日供应选择10月9日后总量可读；商品列表完整性及前一日18:00以来的累计覆盖尚需核实。订单页面可读与否不再是日内销量的准入条件。首次页面差异、午夜重置和完整范围取得时间只按真实读取区间记录，缺边界前证据就不宣称精确零点变化。

### 26.2 已修正的实现与尚缺部分

现有 `CurrentSalesRecoveryService.run_cycle()` 原先在没有累计结果时回退订单。此次删除该回退及日内OrderScanHandler；缺少累计方法或返回None时记录 `CURRENT_SALES_CUMULATIVE_UNAVAILABLE`。Closing仍使用单独的历史订单handler。既有Job ID/类型作为兼容实现保留，不表示允许日内读取订单。

`MayiHuatuanCurrentSalesUiaReader` 的午夜后阶段改为 `TODAY_SUPPLY`。完整今日供应读取尚未实现时明确报告 `UIA_TODAY_SUPPLY_READER_NOT_IMPLEMENTED`，不导航订单页，也不把备货空态当零。独立后台员工登录恢复仍未实现；本会话保存凭据重登证据不能代替后台能力。

下一步补齐今日供应完整实读，再接入现有Port、累计Capture和Importer，让经营页面、供给参考、健康/恢复使用同一累计服务。查询层仍保留早期订单来源的兼容能力，需要在统一运行与旧链退役中收敛，不能把历史订单回放通过当作符合最新日内规则的验收。销售观察、供给参考、历史日结与实物库存继续分责。

原项目[小扫描默认每10分钟、完整扫描每小时 `HH:10`](task13_5_3_automation_service_contract.md#2-默认作业)，小扫描观察价格、可售量和上下架，并可支撑辅助估算；它不是新累计销量Provider已被单独确认的频率条款。后续累计采集接线采用10分钟作为可配置默认方案，沿用 `PRA_CURRENT_SALES_CADENCE_SECONDS` 的统一注入，供宿主、页面、授权和健康/恢复使用。这是当前工程选择，尚未实现默认接线或启用生产；900秒只是隔离验证参数。原13.5中的小时订单扫描和20:00结算不恢复。销量只在成功获得合格新观察后更新，失败不补零也不续鲜；新鲜度按实际来源周期判断，不把默认值写成所有平台的固定门禁。完整项目要求见[项目交付清单](../project_overview.md#当前项目要求与交付清单)。

### 26.3 验证与证据边界

本轮针对“日内缺累计时不得打开订单”“正常累计仍可恢复”“历史日结仍可读订单”复用四个既有测试文件及夹具。首轮121项通过、4项失败；失败均是旧订单路径夹具/预期尚未同步。修正后只复跑这四项，三项通过；另一项已通过累计可信零入库、重启、页面200和零销量展示，在旧“完整订单页”标签断言处失败，现已改为“明日备货累计观察”，未再次复跑。不宣称最终全部测试通过。pytest累计134.67秒，超过原预计两分钟；没有继续扩大或重复测试，没有全量回归或主动CI。

实机原记录和汇总索引保留在 `D:\PRA_Runtime\f1_uia_exploration\20261009\cross-day-evidence-index-20261009.json`；它们证明当时读取事实，不能代替当前规则或今日供应完整读取实现。历史两日订单回放、库存表不变及一次截图误输出偏差仍按原记录保留，真实经营数据不进入Git。

项目总目标仍是完成PRA。这次移除了错误的日内订单回退，没有完成今日供应读取、整体统一运行、旧链退役、正式微信入口或整体验收。定时任务已暂停，不新增定时等待，不恢复03:55；未启动生产宿主、Worker或影刀，未修改生产Runtime、操作真实商品、发送消息、推送或部署。

### 26.4 原影刀职责的UIA替代范围

2026-10-09负责人明确，本次F1/F2要替换原影刀采集方案，并补18:00～00:00的缺口。UIA是正式采集通道；采集后的业务服务、数据校验、持久化和经营消费者按职责复用。

| 原职责或缺口 | UIA交付入口与结果 | 2026-10-09施工前缺口（后续见26.5） |
| --- | --- | --- |
| 原方案缺少18:00～00:00当前销量 | 明日备货完整累计→现有累计Capture/Importer→当前销量、健康/恢复和经营页面 | 已有部分读取与回放证据，完整销售日归属、范围及正式后台持续运行仍须补齐 |
| 午夜后当前销售日销量采集 | 今日供应显式选目标日→回读实际日期、完整明细/尾标及稳定累计→同一当前销量服务 | 今日供应完整Reader尚未实现；总量可读不代替完整累计覆盖 |
| 原影刀Light Scan / ONLINE_PULSE | 默认10分钟，UIA交叉批量读今日供应销售数量和上架中直接价格/可售量/状态，按商品身份关联；不逐商品扫描或金额反算 | 今日供应与上架中列表Reader、交叉范围/稳定性验证及周期接线尚缺；分别与累计读取、Full Scan共用Reader |
| 原Full Scan的LISTING_STATUS_SCAN商品部分 | 默认每小时 `HH:10`，UIA完整读取上架中、待上架两页→完整商品状态及既有观察Importer | 原 `listing_automation_runtime.py` 仍构造ShadowBotFileQueueOrderTransport；现有UIA组合未注册LISTING_STATUS_SCAN，完整商品扫描尚未替代 |
| 原影刀历史订单采集 | F2通过UIA读已结束销售日完整订单→独立Closing与历史查询 | 已有历史订单UIA及部分宿主证据，仍须按最新规则验证正式组合接线、19:00触发和失败收尾 |
| 登录、周期运行与失败恢复 | 复用登录；失效时按已授权单条保存凭据和受支持UIA完成员工重登；现有Automation负责周期及恢复 | 会话重登证据保留，独立后台登录恢复及完整替代运行尚未完成 |

当前 `CurrentSalesRecoveryService.run_cycle()` 只注册FULL_MARKET_SCAN父分派与ORDER_SCAN子读取，实际用于累计销量/Closing；stock UIA入口还拒绝混入旧listing handler。此处复用作业名称不代表原Full Scan的完整商品范围已实现。原Full Scan订单职责按最新合同归入历史Closing，不恢复小时日内订单扫描；已有UIA历史订单读取不能代替完整商品扫描。Light Scan与Full Scan应分别补UIA读取、完整性合同、调度注册、Importer及消费者证据。

Light Scan最新入口是今日供应和上架中两张商品列表，主要定义见[业务合同6.2](../business_contract.md#62-light-scan-与-quick-derived)。复用今日供应完整列表读取取得销量，上架中列表直接取得实际可读价格、可售量和上架事实；后者也供Full Scan复用。两页保留各自范围、身份、单位和时间，不要求行数相等，不把销售数量当可售量；关联不唯一或缺字段时保留缺失。交叉读取受现有UI资源协调，期间有改价/内容变化时回读新的稳定事实。18:00～00:00当前销量仍读明日备货，Full Scan完整商品范围和历史订单Closing继续独立。

按负责人要求撤销上一轮金额计算核实与差额告警改动：不新增该算法、金额基线、对应Capture字段或通知接线。上一轮仅修改四份文档，没有金额检查代码可回退；既有源码、测试及此前改动保留。本轮更新读取方案，双列表Reader及组合接线尚未实现或部署。

完成替代需要UIA实际读取进入同一Runtime，并被现有经营页面、供给参考和健康/恢复消费；同一业务采集职责由单一有效通道承担。原影刀采集入口、触发器和重复消费者逐项登记到F3切换/退役；不为UIA另造一套经营系统，不以手工探索或保存字段回放宣称后台替代完成。真实商品写仍由既有授权执行链负责，当前授权范围继续是只读采集和隔离开发验证。

### 26.5 UIA替代源码与接线交付（2026-10-10）

本次在既有`codex/task13-7-f2-trade-day-operating-cycle`、交接HEAD`0ecb019`上保留11个原有未提交文件继续施工。未另建分支、reset、推送、部署或切换生产。

源码已落盘：

既有`ListingStatusScanHandler`的采集边界绑定影刀Queue/Worker，不能在本轮支持约束内直接调用Sky；仅复用解析器会令原Full商品职责继续留在旧通道。新handler只补采集端口和既有只读合同的衔接，复用原snapshot/receipt/Importer/UI lease，不复制状态机。把Sky伪装为影刀Worker或继续SDK回退均不符合当前约束；旧transport和SDK在F3完成真实接线证据后按下表退役。

- `mayi_huatuan_uia.py`补共享今日供应/上架中/待上架列表Reader：限定活动Page-Frame，显式选日、有界稳定读取、重叠/尾标、数量/单位/规格、逐行观察时间；两页完整范围重复回读，变化时最多重新取得一次。Light按品种/等级/规格/单位精确关联，不等行、不补零/下架、不把销量当可售量。今日供应标题和统计起点分别校验；无前一日18:00覆盖证明则拒绝当前累计资格。当前严格表头合同尚未由完整实读确认，未知实际布局失败，不能称真实页面已适配。
- `uia_listing_runtime.py`把Light接ONLINE_PULSE、Full接FULL_MARKET_SCAN→LISTING_STATUS_SCAN。复用既有Automation时间窗/UI gate/lease、不可变事件、v5只读快照及正式Importer、商品观察和当前selector，无新表、调度器、写状态机。Full保存UTF-8允许字段归档和正式receipt，逐行时间不因最后尾标而续鲜。中断后复用已持久capture/source，失败不留下无owner的PREPARED。旧v5结构名保留兼容，但该入口不发布影刀Queue请求、不调用Worker。
- Light默认10分钟、Full每小时HH:10；Full不能覆盖Light的今日供应责任。白天普通累计由Light导入，S3恢复仍走既有只读恢复；18:00～00:00保留备货周期读取。UIA组合安装后当前查询排除早期日内订单，Closing/历史证据不删除。Web通用来源标签改为“平台累计销量观察”，不把今日供应误标为备货。Full遇同品种等级多规格而既有映射不能表达时明确失败，保留capture，不猜SKU或价格分量。
- `mayi_huatuan_windows_uia.py`工厂只接受受支持Sky port，缺失时在Runtime打开前失败；历史SDK类不再作为stock入口回退。`mayi_huatuan_sky_stdio.py`与`scripts/mayi_huatuan_sky_port.mjs`仅衔接Python同步Reader和node_repl内公开Sky API，操作白名单限读/导航/选日/滚动。凭据入口复用无依赖`shadowbot_credentials.py`，只读既有配置指定的一条记录，在node_repl内存输入、仅检查匹配，不输出或保存凭据；一次员工重登失败/验证码等停下。这个登录入口未取得实机通过证据。

新增测试对应四类生产风险：旧日期/不完整累计变成当前零；销售量误作Exposure或从缺席推断下架；多屏较早行被扫描结束时间续鲜；重启后重新采集/重复消费。扩展既有UIA端口、Automation和Runtime夹具，没有新增测试体系。四个既有文件定向运行：首轮收集因fixture定义顺序失败，修正后41 passed/2 failed（35.31秒）；两项一次复跑1 passed/1 failed（3.73秒）。相邻区间公共端点断言已通过；组合消费者夹具随后在“product name and grade are required”失败，调用已修正为明确品种/等级，未继续复跑。其后新增/直接受变更影响的Sky内存通道、归档恢复、逐行时间、Light实际当前查询/S0及旧订单authority退役等8次用例执行均通过（含仍有效用例复用）。合计47个不同用例取得通过证据，1个失败用例最后修正未复跑；包含收集失败的pytest累计53.22秒。限定文件Ruff、AST/Node语法、UTF-8回读通过，完整Gate未运行，不能宣称最终全绿或整包验收通过。

实机通过受支持Sky取得新UIA文本，曾看到活动页保留10月9日；跨午夜不能用作10月10日当前销量。进入商品列表的调用返回`coordinate input geometry is unavailable`；刷新目标窗口、激活和回读成功，单次导航重试仍同样失败。最后首页回读没有日期证据，操作结果不作成功推断。没有保存原始树、截图、真实订单号、买家资料或真实经营数据到Git。Git外元数据证据：`D:\PRA_Runtime\f1_uia_exploration\20261010\uia-supported-port-blocker-2026-10-09T161721858Z.json`，含精确末次读屏区间；两次失败输入的精确区间未记录，保持空值，不补造。

独立Node模块解析确认`@oai/sky`不可用；本会话node_repl可导入公开Sky，但该事实不等于部署运行时可用。会话桥接只允许`once=true`，必须在同一node_repl调用中等待`completion`，不留下会话外桌面操作；持续模式明确报`SKY_BACKGROUND_RUNTIME_UNAVAILABLE`。隔离组合入口是现有宿主的`--windows-uia-read-only --sky-stdio-read-only --enable-uia-listing-read-only`，同一进程锁；`PRA_CURRENT_SALES_CADENCE_SECONDS=600`，按需`PRA_ENABLE_DAILY_CLOSING=1`，Runtime、heartbeat、locator和数据工作簿必须指向Git外新隔离目录。直接stock CLI没有注入port时拒绝，不自行安装SDK、查找helper或构造内部协议。脚本提供composition接缝，本轮未用它启动实际UIA宿主，不能把mock/合成Runtime称字段回放或无人值守完成。

本节交付时剩余真实依赖是可操作的受支持桌面几何、三页完整布局/日期/尾标样本、今日供应18:00累计覆盖，以及受支持后台Sky运行时；导航几何后续恢复见第26.6节。日期窗口不再等待、不恢复Codex定时任务；旧2026-10-07/08窗口的缺失仍保留。Normal Light失败由下一个10分钟周期继续；Full失败由下一个HH:10周期继续，既有恢复/人工入口负责当前缺失；已持久采集在有效同日claim中复用，跨日旧run跳过。Closing维持成功锁定/一次重试/两败人工，不扣实物库存。

F3切换与退役清单（准备供review，未执行）：

| 对象 | 切换或退役步骤及防重复边界 |
| --- | --- |
| 原`--enable-order-read-only`、`order_automation_runtime.py`小时订单dispatch | 真实切换前停用原周期触发；订单只保留Closing及管理员历史维护。移除`refresh_settlement_and_inventory`采集后消费者，核对无新Settlement/InventorySales/销售Task；保留历史证据。 |
| 原`--enable-listing-read-only`、`listing_automation_runtime.py`的ShadowBot transport | 切换为UIA Full handler；原FULL_MARKET_SCAN/子作业不得与新UIA同职责并行，旧prepared/queued只读请求按现有owner收尾。新Composition拒绝混入旧handler/其他jobs。 |
| 原ONLINE_PULSE影刀轻扫描及外部触发器 | 切到UIA双列表10分钟作业；登记Windows/影刀实际周期入口和停止证据，现阶段未核查真实部署，不能声称已停。Full不吞掉Light销量责任。 |
| 早期日内订单查询兼容与旧统计消费者 | UIA组合安装即排除当前订单authority，历史Closing独立；F3核验同Runtime Web/供给/健康来源、保留不可变订单，不重复累计/扣库存/生成计划。旧Runtime兼容仅在明确切换后退役。 |
| 历史Windows SDK/自有读进程、URI启动及登录路径 | stock工厂已禁用SDK回退；受支持独立Sky接入、登录/重启证据具备后删除不再需要的旧依赖与类。现在不恢复旧通道，不把历史stock宿主PASS当本轮支持资格。 |
| 宿主启停/真实Runtime及客户端启用 | F3须取得有效生产切换授权；单宿主进程锁、同UI资源、持久授权写链保持，关闭新读模式的回退不得重新启用日内订单或旧扣库存消费者。凭据/URI/生产数据不进入Git。 |

## 26.6 导航几何恢复（2026-10-10）

负责人追问geometry错误后，核对第4节已有的同类恢复记录与公开Sky接口，发现新port的`fresh()`一直关闭截图。只读UIA能取得控件文本，但索引点击需要坐标回退时缺少窗口几何；此前仅激活窗口及重新读UIA，不足以排除这项原因。

实机通过公开Sky先激活目标窗口，再`get_window_state(include_screenshot=true, include_text=true)`，把当次`screenshotId`与当次控件索引一起交给`click`。今日供应输入于北京时间02:01:32.912～02:01:33.251成功，商品列表输入于02:01:54.640～02:01:55.010成功；每次立即回读仍可能是旧页，后续独立新观察分别确认进入今日供应及“供应列表”，并读到“没有更多了”。首次未激活的截图曾包含遮挡窗口，因此不能仅凭UIA可读就使用该截图坐标。本次不是几何错误重试碰绿，而是补齐此前缺失的截图几何后验证原入口。

`scripts/mayi_huatuan_sky_port.mjs`导航输入改为激活目标、联合取图/UIA及绑定当次截图ID；返回、选日与确认复用同一点击边界，缺截图ID在副作用前报`SKY_INPUT_GEOMETRY_UNAVAILABLE`，失败不自动重复点击。普通观察仍只取UIA；填写后的凭据不采集截图，登录提交及恢复未取得新通过证据。扩展一个既有Sky mock合同，模拟没有截图ID就报geometry、索引随观察变化及截图缺失拒绝输入；定向1 passed（1.60秒），Node语法和该测试文件Ruff通过，无全量回归。真实恢复使用同一公开调用顺序，没有启动组合宿主验证全部操作。

Git外允许字段元数据：`D:\PRA_Runtime\f1_uia_exploration\20261010\uia-geometry-recovery-2026-10-09T180154640Z.json`，UTF-8回读一致；SHA-256 `729897c2b80a87de97e5ab9b597f4609579ca6e5e1a3a6c160189a055132cca2`。不保存截图、原始树、经营数值或凭据。父页仍选择2026-10-09，本次未选日，不将其作为2026-10-10当前销量；列表打开不替代正式字段适配、完整性与前一日18:00覆盖证据。三页Reader实机适配、独立后台Sky及F3仍未完成；未操作商品、导入Runtime、启动生产宿主、推送或部署。第26.5节失败记录保留为当时事实，导航几何已不再作为当前不可操作阻碍。

## 26.7 原生页面适配与隔离实机链路（2026-10-10）

本次继续同一worktree及交接HEAD，原有改动保留。实机确认原生供应列表为“等级、品种、包装、成熟度、长度、合计、待入位”七列；日期、销售总量留在父页。上架中/待上架为商品卡片，直接读取库存和价格，忽略“已售”历史数字；实机等级包括E/O。Reader保留旧表格合同并适配这些原生结构，父页日期/总量/单位通过刚取得的上下文和实际内容哈希绑定，无法证明前一日18:00覆盖时保留缺失。供应页规格完整、商品卡片仅有包装；不补猜规格来关联销量和价格。

Sky port补齐异步导航回读、原生“确认”按钮、供应列表/明日备货的原生标题栏返回、空搜索框的嵌套输入校验及有范围的短步滚动。登录首页也包含欢迎文案，按首页业务入口先识别已登录状态；实机仅提交一次员工登录并确认成功，账号/密码只在内存，已填字段没有截图或日志输出。每个port实例最多一次登录尝试，成功后再次过期也停止，需新的有效授权与调用。单轮宿主退出后等待正在进行的Sky调用结束；桥接仅记录安全错误码，不记录原始错误正文。

隔离Runtime及测试主数据位于Git外目录 `D:\PRA_Runtime\f1_uia_exploration\20261010\isolated-uia-full-only-2026-10-10T13-55-48-037Z`。12个商品/SKU映射明确为合成测试映射，不能据此宣称生产映射或生产部署合格。实机业务结果为：

| 入口 | 实际结果 | 资格与范围 |
| --- | --- | --- |
| 18:00～00:00明日备货累计 | 当前平台交易日10月11日的累计子任务SUCCESS；同Runtime查询CONFIRMED，分组合计一致 | 当前销量直接来自冻结累计，不以今日供应或订单补数 |
| Full Scan | 上架中2项、待上架12项，两页完整重复回读；导入14条商品观察、1份VERIFIED完整快照，receipt ACK WRITTEN、归档内容哈希一致 | 新进程重开Runtime，12个测试映射SKU的价格/库存事实全部通过现有ListingScanQuality消费者；测试映射不代替生产SKU资格 |
| Light Scan | 今日供应显式选10月10日、4行、有尾标且总量匹配；上架中2项，重复回读后导入2条直接价格/库存观察 | PARTIAL / UIA_TODAY_SUPPLY_PRIOR_SALES_DAY；旧日销量没有覆盖10月11日当前销量。前一日18:00覆盖仍未确认 |
| 同时间窗重启 | 单轮宿主0次桌面请求，原完整快照仍只有1份 | 没有重复采集、消费或商品副作用；不是独立后台持续运行证据 |
| F2历史Closing | 10月10日首次选日前失败；补齐导航等待及空搜索后，既定一次重试仍FAILED，历史批次0、锁定日结0 | 末次页面4张订单均能解析且有尾标，但明细数量及金额均与顶部统计不一致，UIA_ORDER_TOTAL_MISMATCH。既有S2 Review已持久化，owner SYSTEM_ADMIN，无第三次自动重试；详见F2增量 |

所有这些隔离运行的执行Task、平台operation、inventory transaction均为0，未发送Outbox消息。Full失败的两次较早隔离尝试均为UIA_READER_SNAPSHOT_STALE，后来完整读取成功不证明这项稳定性问题已经修复；现已细分早于导航/未来/重复快照原因，时间门禁保留。另一次暂停恢复的配置诊断返回CURRENT_SALES_RECOVERY_PAUSED、没有桌面请求；当前宿主暂停设置控制整轮组合，本次未扩展其语义。最后补强父页内容哈希后，首次导航即时观察仍是未完整渲染的行；后续新观察通过最终解析、日期/摘要哈希、4行总量及尾标校验，覆盖起点仍缺失。

本轮定向测试仅用两个既有文件：首轮13 passed/1 failed（8.59秒）；失败用例及变更Sky mock一次复跑1 passed/1 failed（6.09秒）；后续端口安全码、原生返回/异步订单选日/空搜索和滚动合同2 passed（1.83秒），原生字段/摘要一致性11 passed（1.32秒），最终一次登录尝试门禁的扩展合同1 passed（1.87秒）。这些执行有重合，不合并为不同用例数量。第26.5节未复跑的旧组合消费者夹具已在首轮通过。新增原生组合用例最终在误把Full正常Review投影列入零副作用断言处失败，已按既有Full合同修正，执行Task/平台operation/库存流水门禁保留，未第三次运行；不宣称最终整包全绿。限定Ruff、Python AST、Node语法、UTF-8及局部diff检查通过，无全量回归或主动CI。

允许字段元数据主证据为上述隔离目录下 `read-only-live-evidence-2026-10-10T14-17-30-940Z.json`，SHA-256 `67b55b19786d0afced7c1c0e2ef0113aa5b707203dd81567907c8c3f599bfc1c`；重启消费者证据 `consumer-verification-20261010T140304708786Z.json`，SHA-256 `e03fdb66d66f21bb338a293b7ea79ca10765ad9edc9a96c418bbd8990d495033`。Full/Light导入先于最终空搜索及父页哈希补强；最终补丁的实机导航/父页绑定另列，不混称为修改后完整矩阵。早期失败Runtime和历史证据保留，截图、原始树、订单号、买家资料、凭据和经营数值没有进入Git。

剩余依赖是今日供应累计销售日起点、Closing顶部统计与明细的范围/不一致原因、早期快照时间失效，以及可受支持的独立后台Sky运行时。两项来源语义已集中询问负责人，等待确认期间不改变资格门禁。三页适配及实机隔离Importer/消费者已有证据，F1/F2完整替代和F3仍未完成。所有单轮宿主已停止，客户端已返回首页；未恢复定时任务、启动生产宿主/Worker、导入生产Runtime、执行商品写、发送真实消息、推送或部署。

## 26.8 本会话零点只读验收（2026-10-11）

负责人授权在本会话执行一次蚂蚁平台F1/F2零点接管只读实机验收。实际使用受支持Sky会话，未创建定时任务。结果为 **INCOMPLETE / NOT PASS**：23:59:48.127～23:59:48.650取得零点前首页汇总；准备耗时及随后缺截图几何的导航失败，使完整备货明细未在零点前取得。该缺口属于本次执行不足，不能由历史样本、首页总量或零点后补读代替。

零点后明日备货于00:00:33.273～00:00:33.465稳定读到有效空态；首页随后刷新为新日供应汇总。今日供应首次进入仍选中10月10日；显式确认10月11日后，00:01:30.805～00:01:30.981取得新日正文，00:01:45.872～00:01:46.038及00:02:07.184～00:02:07.384取得两份相同完整商品列表与“没有更多了”。00:02:55.005～00:02:55.210父页重新回读日期及汇总一致。新日明细合计与父页一致，也与临界前首页备货总量一致；仅此不能证明完整18:00累计覆盖、同一商品逐行连续或平台精确00:00切换时刻。销售日仍为10月10日18:00至10月11日18:00，过零点不换销售日，空备货不代表当前零销量。

允许字段保存后，用现有`parse_product_list()`及`sales_capture()`做一次明确标记的字段回放资格检查。两份列表稳定且合计相符，但得到 **UIA_TODAY_SUPPLY_COVERAGE_UNPROVEN**，没有形成合格当前capture，也未尝试Runtime导入或F2持久接管。首次回放诊断因document text合并等级/品种而在字段重建处报`UIA_PRODUCT_LIST_ROW_INCOMPLETE`；显式拆分保存的允许字段后仅复跑一次。该字段回放不证明实时后台Reader、Importer、重启或F2消费者已验收，未改变覆盖门禁或运行源码。

Git外证据目录`D:\PRA_Runtime\f1_uia_exploration\20261011`：`midnight-takeover-readonly-20261011.json` SHA-256 `fd7518ca7dd6e29e85ff7a2a38032b5abce64757c8181bd6c8a6e739485be849`；`midnight-formal-qualification-20261011.json` SHA-256 `4b0f3153d123671531df66c713f70ee198f3550bcd610a6c87f064f94c1e564b`。首页部分后续时间是记录时刻，不能冒称精确capture边界，补充证据已明确；未取得的输入失败精确起止保持null。首页初次诊断输出曾包含非验收身份/客服字段，后续改为允许字段；这些字段未写入证据或Git，未保存原始树或截图。

本次单次实机输入已结束，客户端返回首页。F1/F2零点完整接管未通过，F3未实施；未启动生产宿主、Worker或影刀，未修改生产Runtime、操作商品、发送通知、推送或部署，也未运行全量回归。若后续重新安排临界窗口，须作为新的有效授权范围，不能把本次补读算成完整通过。

## 26.9 负责人确认18:00累计与午夜接管（2026-10-11）

负责人明确“每日销量从18:00开始在明日备货中统计，0:00接管到今日供应”。当前定义见[业务合同第10.4节](../business_contract.md#104-当前销量来源与实际接管)：目标日销量自前一天18:00起算，午夜后今日供应继续同一累计。因此第26.7/26.8节当时缺少的今日供应覆盖语义现已确认，不再要求页面存在统计起点标签；上述失败记录保持为当时事实，不能改写为实机完整接管通过。

负责人随后补充00:00后明日备货清零。这是预期的页面行为，午夜后的零备货不能成为本销售日的零销量。现有按时段选择来源的代码已符合规则，无须新增运行机制；在既有接管旅程中显式注入午夜首页备货0及完整空备货页，分别验证今日供应正常及暂缺两条路径。该增量定向2 passed、16 deselected，12.44秒：正常接管为9，暂缺时仍保留晚间7并标过期，均未读取清零备货；重启、独立Closing与库存断言保留。四个改动文件UTF-8回读、测试AST及局部diff检查通过，无新增实机读取或生产操作。

复用现有Reader、累计导入和selector，不新增Schema、Service或后台机制。原生列表仍先验证父页日期/总量/单位、绑定时效及内容哈希；已确认语义给出前一日18:00覆盖起点。旧标签式列表缺统计起点时使用同一规则，存在显式冲突起点时仍拒绝。capture使用既有OWNER_CONFIRMED_SALES_DAY，摘要绑定确认日期、页面规则、所选日和覆盖起点。旧持久capture缺覆盖时仍被拒绝；18:00后Light读到的旧日今日供应不能覆盖新交易日的明日备货累计。

定向验证复用三个既有测试文件，31 passed、108 deselected，16.45秒。对应风险为新增合格来源在午夜重复累计或丢失晚间销量：既有隔离持久旅程扩展为“明日备货7→午夜原生今日供应9”，同销售日当前查询为9、两份累计观察保留、重开Runtime仍为9且不重复读，独立Closing原数量5与库存均不变。缺午夜输入的原路径继续保留晚间7并标过期；缺日期/单位、父页哈希错误、明细总量不符、尾标缺失和显式冲突起点仍拒绝。原生Light当前销量及价格/库存正式导入、同窗重启也通过。限定四个源码/测试文件Ruff、Python AST、八个文件UTF-8回读及局部diff检查通过；没有全量回归。

本轮只完成业务规则确认及源码/隔离定向验证，没有新增实机读取或生产运行。第26.8节零点前完整备货未取得、没有该窗口正式Importer/消费者接管的结论保留。Closing统计与明细不一致、早期Full时间失效和独立后台Sky运行时仍待解决；F1/F2完整替代及F3未完成，没有推送、部署、生产Runtime导入、平台写或真实消息。

## 26.10 时钟修正与新汇总绑定（2026-10-11）

继续推进时复现了跨进程时间误拒：2048次Node时间传入Python 3.11的同轮比较中，普通Windows时钟327次早于已收到的采集时间，最小差值为-0.981毫秒；精确UTC时钟0次，最小差值为0.403毫秒。Reader、stdio期限和既有宿主统一使用Windows精确UTC，保留采集原时间及BEFORE_START/FUTURE/REPEATED拒绝，不增加容差、等待或时间改写。精确时钟的系统接口依据见[Microsoft文档](https://learn.microsoft.com/en-us/windows/win32/api/sysinfoapi/nf-sysinfoapi-getsystemtimepreciseasfiletime)。这证明了一类误拒原因；第26.7节两次早期失败没有精确分支/时间证据，不能倒推其唯一根因。扩展现有夹具，时钟、时间拒绝与宿主等9项定向通过，10.03秒。

00:52:18至00:53:31（上海时间）的新隔离单轮使用合成产品/映射，未重新登录。目标10月11日今日供应经正式当前销量链导入，查询CONFIRMED；Full成功导入14条ProductObservation、1份VERIFIED完整快照，回执WRITTEN，归档哈希匹配。新进程重开同Runtime，同一证据时点的当前查询仍合格，12个合成SKU的商品快照资格保留；当前销量的SKU映射历史仍为MAPPING_HISTORY_UNPROVEN，不能把组累计或测试商品快照资格冒称生产SKU销量合格。Light该轮实际FAILED/UIA_TODAY_SUPPLY_TOTAL_MISMATCH，进程退出0和Sky请求无错误不代替业务通过。

00:58:03至00:59:08的第二个隔离单轮尝试重开页面，Light及当前销量均以同一汇总不一致原因失败，未导入；同时间窗重启0次桌面请求，未复派。重开机制无实机证明价值，已删除。后续新UIA状态显示：供应列表保留的父页新汇总与明细一致，桥接却复用了进入页面时的旧汇总。最终修正是在每份新列表观察中，从同一份UIA树重新绑定唯一父页日期、总量、单位、采集时间和内容哈希；不删除Python总量或稳定性校验。既有Sky用例扩展覆盖“进入时8、列表刷新7”及错日期、缺父页、重复父页拒绝，1 passed、94 deselected，1.92秒。现场两次新读取也稳定且父页/明细匹配、累计覆盖和时间顺序合格；仅做解析诊断，未再次导入，**最终Light完整宿主仍未实机通过**。

复用首个Runtime的合格组累计，在保存证据时点调用既有DailySupplyService，使用明确的合成组主数据、结余40和供给120验证经营参考。既有授权录入、幂等重复提交、两份不可变修订及新进程重开通过；参考值使用同一来源累计，Task、operation和库存流水为0。这是同源消费者与合成录入的时点回放，不证明生产主数据资格、当前实时新鲜度或完整F2实机旅程。

源码哈希、时钟测量、两轮真实成功/失败、最终解析诊断及消费者证明统一保存于Git外目录 `D:\PRA_Runtime\f1_uia_exploration\20261011\isolated-precise-clock-edcf9f59f9e1`：`continued-development-evidence-2026-10-10T17-28-15-612Z.json` SHA-256 `0f344e18badd7824fd1ee315d31ee23497966d5963b905b10054587353ded2ca`；其引用的 `f2-supply-asof-proof.json` SHA-256 `fca2c6a691d84b36ad49d75c2a5a9808614d41008d1de256a92093b50dbed50e`。未保存原始树、截图、买家资料或凭据。

最终局部检查：五个Python文件AST及五个源码/测试文件Ruff、Sky模块语法、九个文本文件UTF-8/中文回读和局部diff通过。初次Ruff模块调用使用的宿主Python未安装Ruff，随后用已安装的Ruff CLI取得通过，未安装依赖或重跑测试。没有全量回归、全仓静态检查或主动CI。

收尾返回首页未获确认：受支持索引、父Group、键盘及实见坐标输入报告成功，UIA仍为供应列表，未出现geometry异常。截图可见桌面菜单遮挡，激活和Escape后仍在；遮挡是否导致输入失效未证实，不新增盲点或旧SDK旁路。失败元数据 `navigation-no-effect-2026-10-10T17-37-15.633Z.json` SHA-256 `d32adb3ab7f5488ce1b8482e65a5e45ee8052744281496964bba61d4811fec1f` 保存于同目录。开发者继续负责修复/验证导航与最终Light；Closing仍等待顶部统计范围确认，独立后台Sky仍无受支持运行时。所有自建单轮宿主已停止，客户端保留供应列表，未启动生产宿主/Worker、修改生产Runtime、执行商品写、通知、推送或部署。第26.8节零点窗口INCOMPLETE/NOT PASS及两次Closing FAILED事实保留，F1/F2完整替代和F3未完成。

## 26.11 订单完整读取核对与整改（2026-10-11）

负责人追问顶部总量是否与全部订单明细不相等。此前第26.7节只证明当时解析到的4张卡片不匹配，不能把这4张称为平台全部订单，也不能据此认定平台统计错误。重新只读进入目标2026-10-10订单页，第一屏4张卡片中只有3张完整，实际尚未到尾；继续滚动后累计取得12张订单，数量与金额均匹配顶部。经营数值、名称、标识及原始树不进入Git。

现场发现两项直接读取缺口：订单Tab保留滚动位置，重新进入/选择同一日期并不保证从首屏开始；实际“没有更多了”之后还有固定首页、商品管理、可选未读徽标、订单管理、我的收益菜单，原Reader把它们当作业务正文后缀。整改复用已有Sky滚动能力：选日及空搜索核验后，限定订单页面向上滚动至稳定正文，再开始原正式扫描；向下扫描仍为保留重叠的小步。订单解析只移除已观察的精确原生导航后缀，须先匹配订单号搜索、日期、数量和金额头部；未知后缀不泛化过滤。日期、单位、逐单/全量合计、稳定性、重叠、时间与授权范围校验均保留，没有新增持久结构或后台机制。

整改前本次直接stock Reader只读诊断为UIA_ORDER_SCAN_REJECTED，未导入。最终源码的同一Reader和Sky stdio组合重新从头读取，30次请求、0次Sky失败，9个稳定视图取得12条完整明细，尾标合格，数量/金额与顶部均一致；这是正式Reader的实时只读证据，没有回放替代实际滚动。未调用Importer或Closing服务、未产生第三次自动Closing、未锁定日结或结束旧S2。旧两次Closing FAILED事实保留；历史失败未保存原始树，不能倒推其唯一根因。此前询问统计范围不再作为开发推进的负责人前置条件，本目标日已经证明可取得一致明细，后续由开发者继续验证既有历史维护/锁定链和19:00真实触发。

扩展既有卡片、分页、空态及Sky mock夹具，补覆盖带徽标/无徽标的原生尾部菜单、缺行/缺尾/未知菜单仍拒绝、空态不误入、选日后向上复位及过滤搜索在滚动前拒绝。原夹具均把尾标放在最后，不能覆盖这次生产布局；复用一个既有测试文件，32 passed、71 deselected，2.58秒。两个Python文件AST/Ruff、Sky模块语法、三文件UTF-8/中文回读及局部diff检查通过，没有全量回归或主动CI。

源码哈希及整改前后真实诊断保存在Git外 `D:\PRA_Runtime\f1_uia_exploration\20261011\isolated-precise-clock-edcf9f59f9e1\order-complete-reader-2026-10-10T18-39-38.256Z.json`，SHA-256 `456c863a2a0d830932c6c737e38de9eab05037d13344fc5df0d5b8ef6dd00ffa`。没有保存原始树/截图、访问凭据、重新登录或修改生产数据。订单页选日、滚动及返回首页此次已确认，所有诊断子进程停止；第26.10节供应列表返回失败仍为当时事实，不能把订单路径通过推作所有导航修复。最终Light完整宿主、Closing持久业务结果、独立后台及F3仍未完成。

## 26.12 旧失败维护链与现场前置状态（2026-10-12）

继续推进复核两个既有测试文件内的5项直接用例，5 passed、42 deselected，37.23秒：Light/Full同Runtime消费者及重启、原生累计/商品导入、19:00合成日结锁定、两败后停止重试、认证维护及来源保留。此前组合用例未复跑的缺口现已补齐；不是全量回归，也不证明实机准点触发。

用SQLite只读backup复制第26.7节两次Closing FAILED与PENDING维护的隔离Runtime，原库及旧证据不改写。在副本使用合成管理员和合成订单，走现有认证/CSRF表单、持久交接、精确Run的既有UI租约、正式Importer/锁定及同提交重放；HTTP未直接执行读取，旧两次AUTO仍FAILED且没有第三次AUTO。副本维护完成、Review APPROVED、关联Outbox CANCELLED；新进程重开确认同一不可变来源和锁定，无活动维护、Task/operation/库存流水仍为0。首次验证脚本漏传显式cadence，日结页面未启用；修正脚本后仅复跑一次通过，不是产品失败或新的后台机制。此证据不代表原库S2已解除、实际管理员维护完成或新实机订单已导入。

更新后的电脑操作插件仍只提供node_repl中的公开Sky入口；独立Node导入仍为ERR_MODULE_NOT_FOUND，后台周期不可用。最初现场供应商窗口关闭，恢复微信后停在“进入微信”登录页。负责人随后完成微信登录，并明确要求通过URI打开小程序；已只读取配置的URI并经系统注册的weixin/launchapplet处理程序打开，未读取或输出凭据、完整URI。供应商窗口已确认出现，但小程序自身仍为登录页；依技能禁止自动操作登录界面的规则，已请求手动完成员工登录。没有点击登录或启动UIA宿主，最终Light与实机维护继续等待这一现场前置状态。URI启动证据为同目录`uri-open-evidence.json`，SHA-256 `990f55bd8c36c7e1717df63ecf58b2b736c1fd1ba4e1f0d1bf409ccf0671382b`；不等于宿主具备URI冷启动或后台登录恢复。可独立推进的合成维护链已完成，不把登录等待扩展为业务口径询问。

Git外证据：`D:\PRA_Runtime\f1_uia_exploration\20261012\continue-f1-f2-1848\continuation-evidence.json`，SHA-256 `07d90a7d0174838a435590d9b3b4c97c77f134ba8993ca3420f7f799c6557d4a`，绑定源码、测试及副本维护/新进程证明。文本UTF-8回读；无原始UIA/截图、生产修改、真实通知、商品写、推送或部署。19:00实机触发、后台连续周期及F3仍未完成。

## 26.13 登录恢复、Light与真实来源日结（2026-10-12）

负责人明确要求开发者恢复小程序登录，已使用既有Windows凭据记录完成一次员工登录并确认首页。此授权取代第26.12节当时的手动登录等待；未输出或保存凭据、完整URI及填入凭据的截图。收尾再次确认首页，全部自建采集和维护子进程已停止。

首轮脱离活动node_repl调用的宿主3次请求均失败，未取得新业务结果，具体SDK根因未唯一证明。改为在活动调用内等待宿主结束后，67次请求中当前销量CONFIRMED、Full正式导入成功，Light因供应列表返回失败；修正返回路径后最终Light为13次请求、0失败、SUCCESS，导入3条商品观察，当前销量分组合计一致。新进程重开消费者保留，12个合成映射SKU合格；同窗口再启动0次桌面请求，没有重复采集。这只证明受支持会话内单轮，不代表独立后台已可用。

原生供应列表索引点击返回无效，已在Adapter内按既有精确标题结构及三个列表列名识别该入口；仅使用刚激活窗口返回的562×1054截图，在可见返回箭头位置点击，再回读确认页面减少并返回首页。其他尺寸或未知标题在输入前拒绝。扩展既有公共Sky用例覆盖该实际入口、错误尺寸和未知标题，1 passed、102 deselected，2.34秒；未新增页面身份、状态机或旁路。早期返回失败保留为历史事实，不能据此宣称所有尺寸均已验证。

复制旧两次AUTO失败和PENDING维护的隔离Runtime，用合成管理员通过既有认证/CSRF、持久交接及精确Run租约，正式Reader读取目标日12条真实历史订单。27次Sky请求、0失败，来源合格，Importer/历史锁定SUCCESS；同提交重放不重复采集，新进程重开保留同一来源和1份历史版本。副本Review APPROVED、关联Outbox CANCELLED，旧两次AUTO仍FAILED，没有第三次AUTO；无其他Task/operation/库存流水。原库S2未修改，此证据不等于实际管理员已完成原库维护，也不证明19:00准点触发。

新实时销量分组与副本测试商品主数据不匹配，正式供给消费者在生成任何修订前停止；未猜测商品对应关系。当前销量SKU仍为MAPPING_HISTORY_UNPROVEN，之前合成供给旅程不替代正式主数据资格。独立Node公开Sky入口仍不可用，后台连续周期、真实19:00触发、正式供给旅程、F3生产切换/退役及整体项目交付继续未完成。

Git外证据：`D:\PRA_Runtime\f1_uia_exploration\20261012\continue-f1-f2-1848\login-light-closing-live-evidence.json`，SHA-256 `d8bd9deebcc0020ea2dd141bfa7e18b4280c1fdd2208512cb8b098b487f4a55b`，绑定源码、登录恢复、Light消费者及真实订单维护/重开证明。未保存原始UIA/截图，未修改生产Runtime、操作商品、发送真实通知、推送或部署。

## 26.14 无人值守与正式商品切换准备（2026-10-12）

负责人要求继续推进无人值守、正式商品对应关系及生产切换准备，尚未授权生产切换。本轮只读正式配置指向的v18 Runtime与商品/映射工作簿，真实业务数据、配置、平台商品及旧运行任务均未修改。以已保存的实机时点核对14个规范化平台品种等级：3个匹配现有VERIFIED关系、6个明确DISABLED、5个缺失或不唯一；不是14个均取得生产资格。当前配置有12条商品及12条PRODUCT映射，另8条PLATFORM行是平台配置；9项映射与旧库VERIFIED状态冲突，9个可销售商品中6个缺有效PRODUCT映射。候选沿用当前工作簿，不自动恢复禁用关系；完整差异表保留Git外。

实际当前销量组已有正式SKU关系，但平台等级带“级”，商品资料等级不带“级”，旧供给消费者直接比较文字会漏接。供给计算现复用既有全范围SKU资格投影，绑定当前mapping digest与商品品种/等级/单位；仅CONFIRMED投影可跨名称或等级标签关联，同源直接匹配与SKU投影不重复相加，多个已确认来源保留各自凭据。晚建立关系、历史未证实、单位不一致仍拒绝合并，不猜测未映射项。原精确组消费与空平台零销量语义保留；未新增表、状态机、认证或记账事件。Sky单轮宿主补传既有账号兼容配置，不新增经营scope。

复用两个既有文件取得8个直接用例通过证据：最终供给7 passed、3 deselected、10.84秒，覆盖正式等级、直接路径去重、别名汇合、晚生效、单位错误及既有供给/日期旅程；同源Sky用例此前通过仍有效。累计pytest24.41秒，无全量回归或CI。正式等级与别名消费使用合成授权主数据/订单；真实资料核对与候选副本不等于当前实时供给旅程已验证。

原库只读backup的普通升级已验证FAILED（旧映射表缺account_id），不能直接运行新版本。第二个隔离副本先完整保留旧商品/映射原行，再只替换过时主数据候选表，复用v20 Schema、正式Workbook import、幂等重放及shadow compare，均通过；新进程重开健康、候选PRE_CUTOVER。14张相关表的原有字段及行保持一致；旧订单仅新增purchase_sequence空列，没有编造复购序号。此为受控迁移演练，未实现自动原地迁移；兼容账号标记仅供准备使用。候选保留旧作业目录，现有F1宿主已拒绝该composition，不能直接启动或替换生产库。

无人值守仍缺独立桌面入口：公开Sky限定node_repl内调用，插件检索未找到直接替代能力；保持once=false拒绝门禁。已请求负责人明确是否允许项目自己的只读Windows UIA进程及隔离实机验证，等待答复期间不使用另一SDK或内部helper旁路。任务推进责任仍在本会话；实现旧作业保留/退役的安全F3接线也未完成。

切换前仍须完成：独立采集入口与持续/重启证明；正式经营范围和映射差异核定；受控旧表迁移及精确作业接线，保留历史且防止旧待办被新handler消费；在授权窗口停止相应旧采集、重新绑定当时源哈希并核验当前事实后再激活。商品对应需在新经营周期覆盖起点之前稳定生效，当日中途生效不能倒推旧累计的SKU历史。当前候选可能随正式经营变动而过时，禁止直接用这份准备副本覆盖运行库。19:00真实触发、F3切换/退役及整体交付继续未完成。

Git外证据：`D:\PRA_Runtime\f1_uia_exploration\20261012\cutover-prep-0354\readiness-evidence.json`，SHA-256 `498b3b2ac8a0c0c739c698344aece2f6ae64d927ccdf039419501893a4f944b9`，绑定四个源码/测试文件、正式资料核对、差异CSV、失败升级、候选及新进程保留证明。所有文本UTF-8，CSV UTF-8-SIG；不包含凭据或原始UIA/截图，无生产修改、商品写、真实通知、推送或部署。当前cutoverReady=false。

## 26.15 独立原生后台与定时验证（2026-10-12）

负责人明确同意项目自己的独立只读Windows UIA采集进程，并授权约15分钟、两个真实10分钟窗口及停止/重启的隔离验证。这一授权更新第26.14节的等待状态。原Sky组合仍保留，原生入口必须显式选择，不在Sky失败后自动切换。复用既有有界子进程、Automation锁/租约、持久Capture、v5 Importer与消费者；桌面必须已登录且解锁，不解锁Windows或切换桌面。公共`uiautomation`/`comtypes`依赖只安装到Git外隔离目录，没有修改共享Python环境。

原生实机适配覆盖供应列表页外的真实返回控件、Page-Frame之外的底栏、嵌套搜索输入、日期读取、订单列表起点及员工登录恢复。登录失效由既有Windows Credential Manager配置提供凭据；账号/密码不进入日志、业务Capture或证据。初轮出现登录按钮/文字同名导致拒绝，随后又因输入已有值、提示文字消失而拒绝；均保留失败及STOPPED记录。最终唯一按钮、已确认员工表单结构和写后首页确认已通过独立子进程实读；同一宿主失败后不反复尝试凭据。

本轮将旧作业目录从“必须空目录”改为“旧作业已禁用且新宿主精确限定作业ID”。不新增经营账号维度或第二套调度器。调度、coverage协调和原子领取均限定当前组合，尤其不领取禁用旧作业的过期RUNNING或旧子任务。UIA子读取使用独立作业ID，避开旧影刀子读取的静态身份冲突；旧作业及执行历史不删除，旧作业仍启用时拒绝启动。此为候选接线完成，生产旧owner/作业尚未实际退役。

隔离后台使用正式工作簿、正式locator及旧库准备副本，经现有`run_automation_service`独立隐藏进程运行。12:40窗口只作启动追赶，12:50和13:00均由真实时钟自动启动并SUCCESS，实际开始相隔598.695377秒；没有缩短cadence或回放页面。12:57停止后确认STOPPED，12:58新进程重启，同一窗口新增Run和价格库存观察均为0。13:00读取中发出停止信号，本轮在13:00:37完成后正常STOPPED；四个本轮宿主及其子进程均已退出，停止信号已清除。最终合格宿主验证区间12:46:37～13:00:37，约14分钟。

完整商品采集实读上架中4行、待上架10行。首次v5快照已保存并ACK，但ProductObservation导入FAILED：v5冻结的无SKU候选身份不能表达DISABLED，旧比较把明确禁用误判为映射漂移。整改复用原合同，只允许无SKU的AMBIGUOUS/UNMAPPED来源保留更严格的DISABLED解析结果，SKU及候选集合仍精确比较，不能转为VERIFIED。经显式隔离只读修复验证请求，第二份真实完整读取、归档、ACK和价格库存导入SUCCESS；原失败Run/快照未改写，不把该修复请求说成新的每小时自然窗口。

停止后的新进程消费者确认当前累计CONFIRMED/FRESH、5扎、S0；正式AISHA-B-60-Z、AISHA-C-55-Z、AISHA-D-50-Z三个已有VERIFIED关系的商品事实及归档资格均通过。旧Run/Event、Task、商品执行Operation和库存事务保持不变；隔离Importer生成的观察、异常Review及未发送Outbox是预期数据。正式源文件未改写，原生产库仍v18且主数据不变。此证据不证明14个商品均有可执行SKU，也不消除PRE_CUTOVER下的累计SKU历史覆盖限制。

旧库准备步骤现已接入现有`runtime_master_data_cutover.py prepare-copy`。该命令只接受已观察的v18旧表结构、全新输出数据库和全新私有证据目录；源库以只读事务backup，先归档旧主数据，再在新副本替换旧候选表，复用Schema、Workbook preview/import、幂等重放和shadow compare。它不覆盖现有文件、自动禁用旧作业或激活生产authority。最终命令实跑及新进程重开确认v20健康、PRE_CUTOVER、12商品/12 PRODUCT映射，49张原有非主数据/非Schema表的原字段与行保持一致，新增purchase_sequence全空。切换时必须重新生成候选，禁止直接拿本次副本覆盖运行库。

复用四个既有测试文件，49个不同定向用例最终取得通过证据，覆盖原生输入/导航/进程边界、登录表单、Light/Full及来源复用、旧作业隔离、禁用观察与候选漂移拒绝、准备输出门禁、共享UI原子门禁和Closing直接回归。过程中夹具/接线失败均按直接原因修正，不写成初轮全绿；限定源码Ruff、AST、UTF-8回读及局部diff检查通过。未运行全量回归、完整矩阵或主动CI。

当前独立原生入口、持续窗口/重启证明、精确候选作业接线及受控旧表准备命令已完成。正式候选继续沿用当前文件的禁用状态，9项新旧状态差异保留，5个缺失/不唯一平台对应仍待经营核定；未修改生产Runtime、正式商品或发送消息，未部署、提交或推送。19:00真实触发、生产切换/旧owner退役、正式供给完整旅程及整体交付仍未完成。最新Git外证据为`D:\PRA_Runtime\f1_uia_exploration\20261012\native-uia-0428\native-runtime-evidence.json`，SHA-256 `9f85a436104433d8595bee19ef1575f187639046e25636b26da2fe9c108f5d78`；绑定19个源码/测试文件及20项冻结证据，不包含原始UIA、截图、凭据或完整URI。

负责人随后明确选择“保留当前禁用（推荐）”：切换准备继续保持这9项DISABLED，不按旧库恢复VERIFIED。只读核对最终命令候选为9项DISABLED、3项VERIFIED，正式映射文件哈希与已验证来源一致；无需修改候选、工作簿或生产库。该裁决解决9项状态差异的处理选择，不表示5个缺失/不唯一对应已确认，也不授权生产切换。新增决定记录为Git外`D:\PRA_Runtime\f1_uia_exploration\20261012\native-uia-0428\mapping-owner-decision.json`，SHA-256 `337bd6ca9be9152583925ebbe43e7559514740ecd9a8b3e82251b54279bd430c`；原冻结证据保持不变。

## 26.16 五项独立规格核对与候选收口（2026-10-12）

负责人明确要求开发者继续核定，不把“待核定”当作停止理由。本轮复用已合格的真实Full Capture、正式12个商品档案、当前12条PRODUCT关系及正式locator，核对五个缺失身份。确认艾莎（10枝）A级、卡布奇诺（10枝）A级和C级均为独立10枝/扎平台规格；艾莎/卡布奇诺A级已有页面实读为20枝/扎，不能按扎直接合并。卡布奇诺C级正式SKU档案未明确声明10枝包装，当前Full没有普通C级行，不能把包装等价当已证实。短枝单头玫—艾莎/卡布奇诺均为O级、20枝/扎；正式档案没有同品种O级商品，不能套用其他等级或紫霞仙子数字0级。未猜测枝长、成本、库存单位转换或新SKU。

核对结论已经具体落实到独立切换候选：新增五条精确名/等级的DISABLED关系，internal_sku和candidate_internal_sku均空，保留原始价格/数量观察，退出SKU自动经营范围。原九条禁用和三条VERIFIED关系保持原业务含义，原八条PLATFORM配置行也保留。候选有12个原商品、17条PRODUCT关系，其中3 VERIFIED、14 DISABLED；实际观测到的14个身份明确解析为3 VERIFIED、11 DISABLED、0 UNMAPPED、0 AMBIGUOUS。这是“本次切换只观察的独立规格”已经核定，不表示五个商品的新SKU建档和可执行映射已经完成。

候选工作簿由Artifact Tool在新私有输出中生成，原正式文件没有修改。导出把三个已验证行的六个可选空单元格从null保存为空字符串；经既有编译器和业务元组比较，原20行业务含义及12条PRODUCT身份/状态完全一致，未把空值改成SKU、日期或0。新增范围已目视检查，公式错误扫描为空，回读与UTF-8-SIG核对通过。原模板较早列宽不足只在新身份/状态所需列做了局部适配。

在新的候选数据库副本复用既有candidate refresh、幂等重放和shadow compare，均通过，仍PRE_CUTOVER；51张非主数据/非主数据治理表的原字段与行保持一致。该比较绑定新增候选表17条PRODUCT，不冒称仍与原正式12条表一致；真实切换必须显式采用该新增输入、重新生成候选并绑定当时的哈希。所有较早已冻结证据保持不变。

新进程用已保存、合格的真实Capture做隔离重导入，时间固定在来源时点12:59:37：14条价格库存观察入库SUCCESS，3 VERIFIED/11 DISABLED，五个新增身份没有SKU；三个既有已确认SKU的事实消费者资格均通过，同窗口再运行不重复。Task、商品Operation、库存事务保持不变。此为离线真实来源的重解释/消费者验证，没有新的实机读取，不作为14:xx新鲜事实或完整销售日SKU历史覆盖证明。

另一个新副本沿既有activate/rollback接口演练：精确候选Product/Mapping哈希及shadow compare receipt激活DB_AUTHORITY、幂等重放通过，派生locator仅输出艾莎B/C/D三个已确认SKU；原九条禁用和五个无SKU身份均不进入可操作locator。回退到PRE_CUTOVER通过，Task、Operation、库存、旧作业/Run/Event全部不变。该副本演练不等于生产切换，正式候选仍PRE_CUTOVER；没有真实商品写、通知、提交或推送。

五项开发核对与本次候选范围收口已完成，不再把它们列为笼统的“等待核定”阻碍。后续若要把这些独立包装/短枝商品纳入SKU经营，须按具体规格建档和验证，不能恢复旧SKU或猜测单位换算。该轮随后申请本日18:55～19:10约15分钟隔离验证；最新授权及定时安排见第26.17节。生产源切换、旧owner退役及正式供给全日历史资格仍须分别证明和取得真实切换授权。本轮没有运行pytest、全量回归或CI，验证针对新增候选数据及其直接消费者。

本轮Git外材料集中于`D:\PRA_Runtime\f1_uia_exploration\20261012\mapping-qualified-5`：`classification.json`、`核定结果.csv`、候选工作簿、`candidate-proof.json`、`replay-proof.json`及`cutover-dry-run-proof.json`。冻结清单`scope-evidence.json`的SHA-256为`4e8bd24e8011acf02cf322e89bfe620dbb989fe45f617f8abfa19c3fdace905c`，绑定原正式源、七项新增材料及七个直接消费者源码哈希。新增核对采用包规/档案存在性证据，不依赖模糊名称匹配；技术责任仍由本会话继续推进。

## 26.17 19:00自然日结隔离验证已获授权并定时安排（2026-10-12）

负责人明确答复“允许这次19:00隔离验证（推荐）”，范围为本日Asia/Shanghai 18:55～19:10约15分钟副本实机验证，不改生产库、不操作商品、不发送消息。已在当前会话创建一次18:55唤醒（`19-00`），由本会话启动、跟进及收尾；尚未到窗口，不能把安排完成描述为自然触发或日结通过。电脑须开机、桌面登录并解锁、微信在线；员工登录失效仍由已授权的既有凭据恢复链负责。

Git外`D:\PRA_Runtime\f1_uia_exploration\20261012\closing-1900`已准备最新candidate-17的独立SQLite副本及授权记录，保留原三项VERIFIED、十四项DISABLED及全部旧历史。只在该副本禁用原八项启用旧作业，未退役真实旧owner。限时wrapper调用既有原生只读宿主，开启Closing、600秒采集，通知通道fake且无sender；仅允许18:55～19:00前首次启动，检查候选输入和十个直接源码哈希。19:10发出停止信号，有界读取完成后退出；若退出异常，仅清理自身进程树并保留失败证据。

准备阶段UTF-8、AST、源哈希及保护表检查通过，窗口外启动明确拒绝，没有实机读取或pytest/全量回归/CI。窗口内须证明目标2026-10-12的AUTO attempt1由真实19:00 tick产生，完整历史明细与顶部数量/金额一致、来源导入及唯一日结锁定、新进程回读，并确认旧Run/Event/Job、Task/operation/库存及发送尝试未被改变、宿主及子进程已退出。自然触发成功与日结业务成功分别记录；失败仍保留既有两次自动上限及Review/Outbox收尾，不用手动请求或第三次AUTO补成自然触发证据。第26.16节冻结清单中当时的“授权待定”不改写，新授权记录承接该历史事实。生产切换和正式供给全日历史资格仍未完成。

## 26.18 19:00实机结果：自然触发通过，日结及定时退出失败（2026-10-12）

18:55:31启动已准备副本，候选和直接源码哈希未变；19:00前无Closing请求。真实tick在19:00:02.076创建目标2026-10-12的AUTO attempt1，scheduled_for精确为19:00；第二次请求为19:00:48.194，没有第三次AUTO。两个历史订单子Run均CLOSING_READ_FAILED，分别于19:00:15和19:01:04结束；父Run的SUCCESS只表示派发完成。历史来源导入和日结锁定均未完成，锁定版本为0，既有daily_sales_closing复核PENDING。新进程回读确认该失败状态，不能把它写为未验证或日结成功。

既有安全诊断日志将两次失败定位到订单数量解析。单次不创建Automation请求、不入库的有界只读诊断，重现UIA_ORDER_SCAN_REJECTED，触发值为要求正整数的0数量。随后只观察安全布局类别与零值条件，确认两张“已退款”卡片的商品数量、卡片总数量和总金额都为0；未保存原始UIA树或订单标识。这是零退款卡片兼容缺口，不是顶部数量/金额已经证明算错；完整订单及汇总一致性仍未取得证据。现有观察表仍要求order_qty>0，后续修复须保留退款原始事实和完整性核对，不能直接放宽校验或静默丢弃该事实。独立18点后累计另有WINDOWS_UIA_NAVIGATION_NOT_CONFIRMED，失败位于明日备货入口标签唯一性检查，仍未修复。Full实机上架中3行/待上架11行，14条商品观察ACCEPTED，新增批次3 VERIFIED/11 DISABLED；原映射限制保留。这不替代当前累计或日结成功。

19:10定时退出验收也已失败。Windows系统事件确认19:07:54因Lid进入新型待机，19:13:20短暂恢复后再入待机，22:21:04因鼠标输入恢复。停止信号实际于19:13:20发出，宿主直到22:21:06才以0退出；没有强制清理，STOPPED及LEASE_LOST保留。副本还在19:13:25开始补领过期19:10小扫描，最终留下一个过期RUNNING及一个SCHEDULED记录；真实进程均已退出，不能把这些状态改写成采集成功。此副本仅作冻结失败证据，不再由宿主消费；后续直接整改和新授权窗口的新副本验证仍由本会话负责。停止信号已在确认本轮宿主及子进程退出后清除，唤醒19-00已PAUSED。仅独立停信号进程不足以证明待机恢复后的绝对截止保护，后续需在新领取/读取前检查实际截止时刻。

源候选、正式输入及十个直接源码哈希不变，旧Run/Event/Job以及Task、operation、库存和发送尝试保持原值；未修改生产库、商品或发送真实消息。新进程当前查询UNAVAILABLE/MISSING，与读取失败相符，没有伪造有效累计。本轮没有业务源码修复、pytest、全量回归或CI；不能将故障定位称为实现完成。冻结证据为`D:\PRA_Runtime\f1_uia_exploration\20261012\closing-1900\closing-evidence.json`，SHA-256 `11a4e4594a2605517150c0a264dd5cac0e774eb503c33efcbdb2ef76483f163e`，绑定授权、窗口、消费者、进程、系统电源事件、诊断及源码/输入哈希。生产切换仍未进行。

## 26.19 午夜前今日供应冻结快照确认与已有实机证据复用（2026-10-12）

负责人补充确认：00:00前平台今日供应保持18:00时的快照，可以用于实机验收。主定义已纳入业务合同第10.4节；今晚今日供应所选10月12日代表刚结束日的冻结事实，新销售日10月13日仍从18:00开始读明日备货。该确认不把旧日快照变成新日当前累计，也不改写第26.18节日结及退出失败。

复用第26.18节Runtime中已保存的两次合格原生Light capture，不新增实机读取或改写Runtime。第一份今日供应页面观察始于18:55:43，第二份始于19:00:17；均显式选择2026-10-12，统计起点为10月11日18:00，有完整尾标、3条商品明细，汇总11扎且明细相加均为11扎，忽略观察时间后的品种/等级/包装/单位/数量业务字段完全一致。两份都在18:00至00:00前观察完成，原生列表资格及纯解析的sales_capture回读通过。已有实机来源由此提供冻结销量的核对依据，不宣称观测过精确18:00时刻或整个六小时连续稳定。

旧Light Run的UIA_TODAY_SUPPLY_PRIOR_SALES_DAY/PARTIAL保留：它说明今日供应不能导入新日当前累计，符合上述页面事实，不是冻结旧日快照读取失败。快照可与10月12日完整日结订单数量比对，但不提供订单金额或退款明细；目前历史订单仍读取失败，不能据快照锁定日结或称订单明细全部通过。明日备货导航、退款原始事实保留和待机恢复截止保护继续为直接整改项。

证据为`D:\PRA_Runtime\f1_uia_exploration\20261012\today-frozen-confirmation\snapshot-proof.json`，SHA-256 `161add3631931e9436a14a569f007bb1d8bf39c5111190cf6c0a6cdea3936ce9`，绑定两个Run、各自源事件/合格capture、统计范围及不含观察时间的业务字段哈希；源Runtime哈希未变。首版验证脚本误用sales_quantity字段，改为既有quantity后一次复跑通过，属于辅助脚本错误，不是平台采集失败。本轮仅业务定义和既有证据回读，没有业务源码修改、pytest、全量回归、CI、生产修改或真实通知。

## 26.20 退款、晚间入口与截止保护直接修复（2026-10-12）

本轮继续完成第26.18节三个直接整改项。零数量退款不再使整批读取失败：只有明确已退款、整张卡及全部商品数量0、卡片金额0才进入zero_refund_rows；数量、金额、单位、所选日、尾标及滚动重叠检查保留。现有order_observation_items仍要求正数量，没有新增表或Schema迁移；退款事实进入同批requested_range_json的可选zero_refund_items/zero_refund_count，参与批次哈希及新进程资格回读，旧批次无退款时的哈希保持兼容。全退款页走有明细NO_MORE合同，日结明细展示退款、原下单时间及复购序号，不生成额外库存或SKU权限。新合同与所有哈希重建入口、Adapter及JSON传输已同步。

晚间首页改为校验唯一“明日备货→数量→扎”汇总组；重复导航文字不会冒充第二份业务汇总，两个汇总组仍拒绝。原生点击忽略不可见文字，存在ButtonControl时选择唯一可见按钮，两个实际入口仍在点击前失败。截止保护复用既有宿主/Automation/Native组合：独立只读模式增加带时区--stop-at，宿主到期退出、周期和每次领取前重新检查、已领取未执行时跳过；原生父进程在启动/等待/收取结果前检查绝对时刻，子进程在接触桌面及每次SDK输入前也检查，取消仅清理自己的子进程。无截止参数时保留正常经营周期；没有新调度器、状态机或页面认证层，也没有修改电脑电源设置。

四个已有测试文件共22个不同定向用例有最终通过证据，累计pytest46.33秒。覆盖混合/全退款、未证明退款/非零金额/顶部不符拒绝、同源ACK丢失恢复及重复请求、持久来源不可改写与读取篡改拒绝、新进程回读/退款展示、隐藏标签/嵌套按钮与真实入口歧义、首页汇总歧义、截止后不再领取、模拟待机恢复、子进程到期先于桌面/SDK访问。退款中未取得的复购序号也计入历史页缺失行数，不误报为已完整取得。首轮6个失败保留：2个公共拒绝码断言、2个首页重复标签稳定性缺口、2个试图改写append-only表的测试夹具；集中修正后失败用例一次复跑通过，未移除持久化门禁。限定14个源码/测试文件Ruff、UTF-8、AST和局部diff检查通过，无全量回归或CI。

一轮共享60秒绝对截止的原生只读采集实际44.447秒，取得合格新日明日备货空累计及完整旧日订单：9条成交和2条零退款，数量与第26.19节冻结快照一致，金额与平台顶部一致。没有再读订单补成第三次AUTO或改写旧19:00失败。首次辅助摘要误用当前capture日期字段且未给出合格历史摘要；原文件保留，保存的允许字段在明确工作树的新进程完整合同回读通过。随后使用最新candidate-17的新副本、正式候选映射及既有持久化handlers离线回放真实来源，导入、唯一日结锁定、退款展示、新Repository重开及同请求不重复历史采集通过；源候选、Task/operation/库存/发送尝试不变。首版回放脚本误调用不存在的install_jobs，失败副本保留，改用既有作业组合后在r2一次通过。

采集后补齐的子进程截止检查通过定向模拟，不宣称相同最终源码完整实机生命周期已通过；真实待机/19:10退出和新的19:00自然窗口均未重验。22项定向证据、两份原生允许字段capture、首次失败摘要、副本及最终回读由`D:\PRA_Runtime\f1_uia_exploration\20261012\fix-refund-navigation-deadline-2315\repair-evidence-final.json`绑定，SHA-256 `f22942220d4afc64fe3d1cbe3dba6584672f596b5feb3f22574663cd32671531`；前份冻结清单保留，最终清单承接退款序号缺失计数的修正。三项实现整改完成，原第26.18节两个自动失败、旧PENDING复核和退出失败仍保留；本轮未生产切换、真实商品操作、发送消息、提交或推送，正式供给全日历史资格仍未完成。

## 26.21 午夜接管实机与微信风控阻碍（2026-10-14）

负责人要求准备进行00:00跨日实机检验，沿既有独立只读原生UIA授权，限定10月13日23:55至10月14日00:10、candidate-17新副本及既有小扫描/大扫描/当前累计恢复链。实际driver于23:56:53开始，副本八项原启用旧作业禁用、历史保留，三个VERIFIED及其余禁用关系不变；600秒节奏、fake通知通道且无sender，关闭DAILY_CLOSING，没有生产或商品写操作。

午夜前完整明日备货1行/1扎归属10月14日，后台接受并持久化。旧今日供应的UIA_TODAY_SUPPLY_PRIOR_SALES_DAY/PARTIAL保留，不混入新日。00:00唯一Light由既有周期自然创建，00:00:05开始、00:00:53成功；保存的原生today页面显式选择10月14日，覆盖起点仍为10月13日18:00，完整尾标、顶部及明细均1扎，与午夜前商品/等级/数量一致。每Run仅一份合格累计来源，离线新进程重开得到CONFIRMED/FRESH、1扎，没有把两份累计相加成2扎，故接管及持久化通过。

宿主00:05:04按--stop-at正常STOPPED/STOP_DEADLINE、退出码0，没有强制清理。随后独立today回读为UIA_READER_PORT_FAILED，追加的明日备货检查为WINDOWS_UIA_TARGET_WINDOW_UNAVAILABLE；本次没有取得新的清零证据，driver于00:05:14完成，宿主、driver及相关Python采集子进程均已退出。负责人明确报告“操作太机械触发微信风控了”，SDK仅证明随后窗口不可用，不伪写成已取得风控页面机器证据。本轮重复读取/切页的采集方式须调整，当前owner为本任务开发者；不再UIA读取、URI重开或登录重试，后续实机仅在平台可用性恢复且范围有效时继续，不以等待或重试冒充整改。

当前业务结论：**午夜自然接管、累计保留、唯一保存、重开查询及在线截止退出通过；明日备货清零复用第26.8节已取得的实机证据，不再列为待办。** 10月11日00:00:33.273～00:00:33.465已经稳定观察到有效空备货，负责人随后确认清零语义；既有证据文件哈希复核未变。此前漏用该证据，把本次追加读取失败表述为清零未验成，现更正。失败的是00:05额外读取，不是平台清零行为；当前直接阻碍为平台采集可用性及重复切页。没有真实待机恢复、新19:00自然日结或完整销售日SKU历史资格，不替代第26.18节失败；生产未切换。源候选/正式输入/直接源码及副本内旧run/event/job、Task/operation/库存/发送尝试均未变。

Git外本窗口证据`D:\PRA_Runtime\f1_uia_exploration\20261013\midnight-20261014\midnight-evidence.json`，SHA-256 `401f47794a3c6161357a5f3a260fe70194ed061ffe594b278eb634018121d351`及失败摘要原样保留，不改写其追加检查失败。补充的`acceptance-reconciliation.json`，SHA-256 `4450f969096b02ced838daa5456c7204d4ee827005c5fafd773521c6ae09a121`，绑定本窗口证据与10月11日`midnight-takeover-readonly-20261011.json`（SHA-256 `fd7518ca7dd6e29e85ff7a2a38032b5abce64757c8181bd6c8a6e739485be849`），明确既有清零验收有效、不重复验证。辅助报告字段/序列化及诊断导入路径修正未影响stock宿主；结论更正仅离线回读证据，没有新增平台读取。本轮无业务源码修改、pytest、全量回归、CI、发送消息、提交或推送。

## 26.22 以原有实机流程为迁移基线，删除Full额外整轮复读（2026-10-14）

负责人明确：数据完整性不能以无限增加操作和风控影响为代价；本任务是迁移已经实测的流程，不从头另造流程。新增检查必须对应实际经营风险并说明操作代价，实际可用性是交付条件；保留授权、幂等、有效日期、不造数及真实写前后核对等必要边界，不追求两个页面同一瞬间的理论快照。业务合同第6.2节已同步。

已读取仓库与本机现有影刀`vertical_slice_read_price.py`，对应`_run_listing_sync_v5`、`_v5_scan_page`、加载/恢复顶部、刷新、标签切换及同批列表复用函数逐项AST身份相同；两份源文件不同的全文哈希不被误当业务差异。迁移依据是这些实际函数及已有实机记录，而非重新假设“旧流程可能怎样工作”。

| 原流程与有效依据 | 当前迁移处置 |
| --- | --- |
| `_run_listing_sync_v5`首次刷新后扫描上架中，再切待上架扫描 | UIA Full删除额外第二轮全列表复读，完整列表读取由4次降为2次；各页稳定读取、滚动重叠、尾标、数量/直接价格及独立观察区间保留 |
| 原首次商品列表刷新已有7月11日实机证据；原v5加载END后恢复HOME再枚举 | 首次刷新不能直接删除；原生UIA导航仍有回首页绕路，标签切换及加载/恢复顶部须继续按原方法迁移，未声称本轮全部对齐 |
| 原`_prepare_product_list`已有同批复用能力，周期/Queue/Importer/结果保存已存在 | 优先迁移现有职责和结果合同，不新增调度器、表或另一套恢复机制；跨任务复用须尊重原有效范围，不能把旧结果当新采集 |
| 最新Owner新增18:00累计、午夜接管及双列表Light要求 | 属于必须补齐的业务增量；不能因照搬旧流程恢复日内订单、金额反算或旧记账。Light整轮交叉复读本次未修改，后续同样先对照已有流程及明确业务必要性 |

扩展已有Full夹具验证正常两列表、任一列表缺尾标拒绝、页内价格变化后的稳定事实；Light直接字段/范围不同/员工改价和有界子进程协议直接回归保留。三个已有测试文件共10项定向通过（8.93秒+2.79秒），既有同Runtime导入、消费者和重启旅程通过；限定两个Python文件Ruff、UTF-8/AST及局部diff通过。首次在Hermes Python调用Ruff模块不可用，改用已存在的Ruff可执行程序通过，没有重跑已通过测试。Git外`D:\PRA_Runtime\f1_uia_exploration\20261014\original-flow-migration\migration-evidence.json`绑定原函数身份、修改后源码、模拟完整列表次数和验证结果。此为Full第一项迁移实现及离线证明，不是微信风控解除、全流程迁移完成或修改后实机通过；没有微信操作、生产修改、全量回归、提交或推送。

## 26.23 原流程导航、END/HOME与Light单轮读取离线迁移（2026-10-14）

继续第26.22节迁移，复用原v5首次商品管理刷新、标签等待1秒、聚焦商品名称、END加载0.8秒、HOME后等待0.1秒再枚举的次序；原生商品列表只首次进入商品管理，同一读取进程内直接切上架中/待上架，离开该区才重新刷新。不在END加载之前强求价格和库存已齐全，不点击商品动作按钮；空列表无键盘输入。END缺尾标、HOME未恢复可读完整树、筛选非空、失焦或截止时拒绝本轮；原生加载路径没有额外滚轮、重开或无限重试兜底，焦点/截止守卫沿既有能力保留。

Light也删除额外整轮复读，两页各取得一次完整稳定观察，分别保留时间后按身份关联；读取期间页内价格变化等待稳定，页读完后才出现的新价不倒写旧观察、不强制重跑两页。两扫描完整列表调用均4→2；模拟Full只一次商品管理入口、一次上架中/待上架标签切换，每个非空页一次END/HOME，滚轮为0。这里是模拟动作数量，未测量修改后实际HTTP请求数、实机耗时或风控发生率。

扩展现有原生SDK模拟、列表和宿主夹具，新增迁移后的原生Full→既有v5结果/Importer→合格商品消费者→重开/同窗口不重复最小链；不生成Task、商品operation、库存交易或发送尝试。最终源码三个已有文件29项定向通过（9.26秒），覆盖初始中段位置、初始价格暂缺、空列表、无尾标/恢复失败、禁止聚焦动作文字、失焦/截止、各页独立时点、数据身份范围不同、读取中/读取后员工改价、缓存来源重用和后台时窗。此前8项首次失败来自模拟搜索框缺wrapper及错误码预期，集中修正一次复跑通过；另一个初始字段暂缺用例错误使用了整页加载提示，修正该夹具后一次通过，旧失败未改写。五个直接Python文件Ruff、UTF-8/AST及局部diff通过，没有全量回归。

Git外`D:\PRA_Runtime\f1_uia_exploration\20261014\original-flow-migration-navigation\migration-evidence.json`绑定原流程函数身份、当前源码、动作路径和各轮定向结果，承接第26.22节冻结证据。导航、产品列表加载和两扫描单轮采集的实现及离线最小链已完成；修改后原生SDK的实际页面等效性、风控解除及持续运行未证明。微信操作保持停止，不重新验清零/午夜接管/映射，不运行真实待机/19:00窗口，不改生产或源候选，不提交、推送、部署或发送消息。现有持久来源复用继续使用原handler，不新增共享缓存表或跨任务数据旁路。

## 26.24 原流程迁移后的有限实机与新进程重开通过（2026-10-14）

负责人明确要求“进行实机验证”。核对真实时间、离线证据绑定的源码及输入后，在candidate-17新副本执行一轮Full和一轮Light，共用120秒采集截止；副本八项原启用旧作业禁用，旧历史和商品限制保留。首次验证脚本将新作业全部禁用，请求未领取且没有任何微信输入；该准备记录保留，修正为既有Full父派发/子任务链及Light作业，每次仅启用一个采集入口，没有更改业务源码或绕过领取门禁。

实际采集于02:26:00开始，02:26:52结束，Full和Light均SUCCESS。Full读取上架中2行、待上架12行，两页都有完整尾标；只进入商品管理一次，直接切标签，实际5次点击，每个非空页各一次END/HOME，商品列表滚轮为0。Light读取今日供应1行/1扎及上架中2行，实际10次点击，上架中一次END/HOME，列表滚轮为0；各页仍保存各自观察区间。该轮没有窗口或登录错误，没有失败后的重开、登录重试或第二次整轮读取；动作数只代表此次初始页面和数据条件，未测量平台HTTP请求数或长期风控发生率。

今日供应显式日期为10月14日，覆盖起点为10月13日18:00，顶部和明细均1扎。既有v5归档/ACK、商品Importer和累计导入完成，新增1份完整商品快照、2个商品观察批次/16行、1份合格累计事件；三个已有VERIFIED SKU的商品消费者事实资格通过。新进程查询累计为CONFIRMED/FRESH、1扎；在相同真实调度窗口重新启用既有作业、使用不具备桌面读取能力的Reader重开，新增Run、读取调用和导入均为0，随后全部验证作业禁用。首次准备产生的无父链接SCHEDULED验证记录保留在冻结副本，未消费，不交给正式宿主继续运行。

旧run/event/job、Task、商品operation、库存交易、发送尝试和主数据均未变；源候选、工作簿、locator及直接源码哈希不变。宿主及两轮采集子进程均自然退出，无强制清理，已确认无活动进程。Git外`D:\PRA_Runtime\f1_uia_exploration\20261014\migration-live-0225\live-evidence.json`，SHA-256 `0738a7741ddbdb3df68c348b34113520dea61e604f903c5f599a1dac9e7449de`绑定实际动作、消费者及来源；同目录`acceptance-reconciliation.json`补充新增行数、日期语义、开启作业的新进程重开和最终副本哈希，`cleanup-proof.json`绑定证据及进程收尾。原离线及午夜失败证据不改写。

本轮已证明修改后的原生SDK能在实际页面按原加载/切页方式完成有限采集并接通既有消费者，不能再写成“修改后实机等效性尚未验证”或“当前完全无法读取”。这不证明长期无人值守可用、平台风险限制永久解除、真实待机恢复或修复后自然19:00整条日结组合；这些仍是对应剩余验证。清零、接管和映射核定没有重做；生产未切换，无商品写、真实消息、提交、推送或部署，本轮没有新增pytest或全量回归。

## 26.25 原频率无人值守持续窗口通过并完成收尾（2026-10-14）

负责人要求继续推进无人值守持续运行验证，按原流程控制操作频率，遇微信限制停止，且不重复验证已经通过部分。授权覆盖本次持续实机；安排北京时间02:40～03:32有界窗口，目标自然完成02:40/02:50/03:00/03:10/03:20/03:30六个Light，以及03:10一次Full，沿用10分钟轻扫描/每小时第10分钟大扫描、LATEST_ONLY、既有派发/领取/Importer，不追加当前累计恢复或历史订单入口。上一轮成功Runtime作为新隔离副本的来源，保留已完成02:10 Full、02:20 Light及其事实，从已有真实调度位置继续，不启动时重复补读大扫描；02:30错过窗口由既有调度事实记录，不补跑。

准备核对已冻结Runtime哈希、UTF-8、Schema和源文件；生产、源候选、映射及上轮冻结副本不变。所有原非UIA作业仍禁用，仅新副本在窗口启用三项既有UIA作业，使用原生有界Reader，最长单轮115秒并共同受03:32绝对截止约束。读取异常、PARTIAL/FAILED或数量上限会停止后续输入，保留失败事实，不URI重开、重试登录或手动补跑；不增加独立调度器、业务表、跨任务缓存或sender。生命周期wrapper仅负责此隔离验证的频次上限、立即停止和证据收尾，非新增正式运行系统。

独立进程于02:38启动，启动器PID34996、宿主PID65960；开始前WAITING且读取次数为0。`D:\PRA_Runtime\f1_uia_exploration\20261014\continuous-original-flow-0240`保存授权、基线、允许字段动作日志、heartbeat及有界执行脚本。六个Light均由既有真实tick按02:40～03:30窗口产生并SUCCESS，五个计划间隔均600秒，实际开始间隔598.289～604.852秒。03:10 Light先完成，既有父派发随后产生唯一Full子任务，03:10:29开始、03:10:48成功；父SUCCESS和子SUCCESS分别核对，没有额外整轮回读、补跑或失败重试。

首个02:40 Light由真实tick于02:40:00.211开始，02:40:26.861 SUCCESS；02:30窗口记录为MISSED且未读取，已完成的02:10 Full没有补跑。52分钟有界持续窗口内仅七个原生采集进程：六次Light各10次点击、一次商品管理入口及一对END/HOME；Full六次点击、一次商品管理入口及每个非空页各一对END/HOME，列表滚轮均0。各页独立观察区间仍保留；这些动作数只代表本轮起始页面和数据条件，不当通用固定值，未测HTTP请求数量或全天风控发生率。

六份今日供应均显式10月14日、顶部及明细一致1扎，六个Light各有唯一capture和唯一合格累计事件；Full仍为上架中2项、待上架12项并完整尾标。新增1份商品完整快照、7个观察批次/26行；三个VERIFIED SKU均由本轮03:10来源取得合格经营事实及健康归档，禁止项不获SKU权限。新进程查询累计CONFIRMED/FRESH、1扎，没有把六份累计相加；本轮没有出现读取失败或因平台限制停止，异常停止守卫未被实机触发，不能据此声称风控永久解除。

宿主03:32:00.122以STOP_DEADLINE正常停止并禁用副本全部作业，03:32:02新进程报告完成；七个原生worker、宿主、启动器及报告进程均已退出，无强制清理或残留停止信号。监测`pra`已PAUSED，不会再次唤醒重跑。旧run/event/job、Task/operation/库存交易/发送尝试和主数据均未变，源Runtime、工作簿、locator及直接源码哈希不变；生产未切换。本次不重验清零、午夜接管、映射核定、停止重启、自然日结或待机恢复，没有真实商品写、消息、提交、推送、部署或测试。

Git外`continuous-evidence.json` SHA-256 `35a66010f3da9c551b11efe23343b9133c0e4dc758fdd72bd315ef00f1fd03ec`原样冻结。其间隔摘要按仓库Run倒序相减得到-600，属于报告排序表达；`cleanup-proof.json` SHA-256 `95a161efef1b3ad22bc487f04e795c7e050b421211bd1f3976dfa50baf225597`在新离线进程按真实scheduled_for升序核对为五个+600，并绑定来源、动作、唯一保存、消费者和进程收尾，不改写旧报告、不改时钟或补做采集。**本次原频率52分钟有界持续采集及收尾通过，此项已完成，不为凑时长自动扩大验证。** 全天/更长使用、真实待机恢复、修复后自然19:00整条日结组合及正式供给经营旅程仍按各自实际缺口判断，不以本轮结果代替。

## 26.26 晚间持续验证重启与登录恢复（2026-10-25）

**实际结果：前五轮晚间累计及22:10商品大扫描成功，第六轮累计读取超时，22:22:34自动停止，本次持续验证FAILED。** 没有补跑或重试，失败停止收尾已实机触发；不能写成六轮持续通过或仍待结果。现有日志只能证明稳定表读取未在预算内完成，不能单凭超时判定微信风控。

负责人要求“重启无人值守持续验证”。核验工作树、规则身份、直接源码及10月14日冻结副本未变，未发现活动旧采集进程，继续在本分支隔离副本执行，不变更生产或原有禁用商品。当前为18:00之后，当前销售日是10月26日；旧商品Light仍读取10月25日今日供应并以UIA_TODAY_SUPPLY_PRIOR_SALES_DAY诊断，不把它当成新日累计。本轮已向负责人说明聚焦既有CurrentSalesRecoveryService的明日备货累计（600秒cadence）及每小时一次Full，不启用反复读取旧供应页的商品Light，不将本轮结果宣称为完整晚间Light验收；业务源码和生产调度未修改。

首个21:20窗口沿已登记供应商快捷方式解析的URI尝试一次打开，21:20:04累计子任务以WINDOWS_UIA_TARGET_WINDOW_UNAVAILABLE失败；父SUCCESS仅表示派发，累计导入0、当前查询UNAVAILABLE，21:20:05已停止，21:20:07新进程报告完成。副本全部作业禁用，采集宿主和worker退出，旧Run/Event/Job、Task/operation/库存/发送/主数据及源哈希保持。该失败保存在`D:\PRA_Runtime\f1_uia_exploration\20261025\continuous-evening-restart`及`failure-cleanup.json`，不改写为通过、尚未验证或已确认微信风控。

只读检查随后实际看到微信“使用小程序需要先登录微信”提示及“进入微信”按钮。按既有登录恢复授权关闭提示、进入微信，小程序窗口返回；负责人随后明确“我已经完成登录”。微信主程序虽由首轮URI的worker启动，属于保留的业务应用，不能因父PID关联而当采集残留杀掉。新一轮使用另一份冻结来源副本，不继续消费失败副本；新Reader显式禁用URI和凭据恢复，只复用已确认登录，后续失去窗口或登录状态立即停止，不重开或登录重试。

新进程21:26启动，启动器PID27228、宿主PID47228；计划21:30～22:28，明日备货累计最多6轮，观察间隔由既有合格来源和600秒cadence推进，不伪造自然整10分钟调度；商品Full仅22:10自然窗口启用，避免补跑窗口前的大扫描。每轮115秒预算及共同绝对截止、失败停止和只读消费者/证据收尾沿既有方式。`D:\PRA_Runtime\f1_uia_exploration\20261025\continuous-evening-restart-r2`保存本次基线、授权及状态；窗口内正常状态静默，实际失败后收尾并删除监测。先前52分钟验收继续有效；不重验清零、接管、映射、自然日结、待机或停止重启，无商品写、真实消息、提交、推送或部署。

新窗口首个累计子任务于21:30:00.552开始，21:30:16.973 SUCCESS；随后21:40、21:50、22:00及22:10读取均SUCCESS，各有唯一合格累计事件。五份来源均依据已确认的18:00销售日口径归属10月26日、覆盖从10月25日18:00开始、完整NO_MORE且明细1扎；按各自时点保存，不相加为5扎。22:10商品Full子任务于22:10:05开始、22:10:25成功，14行商品观察、归档及三个VERIFIED SKU的本轮消费者资格通过。实际累计开始间隔604.578～616.575秒，包含读取及同周期大扫描占用；没有再次打开URI或传递凭据。

第六个累计子任务22:20:37开始，22:22:34以UIA_READER_TIME_BUDGET_EXCEEDED失败；安全堆栈指向明日备货表稳定读取，现有日志未保留最后一次解析拒绝原因，无法据此区分页面加载、数据变化或解析问题。父SUCCESS只说明派发，失败子任务没有累计导入，最后合格查询仍CONFIRMED/1扎但已STALE；不能将缺失轮解释为零销量或当前新鲜事实。共七个原生worker，六次累计尝试及一次Full，没有第七次累计或失败重开；成功累计每轮2～3次点击、Full五次点击，失败累计只一次点击后等待，没有滚动/重开兜底的新增机制。

宿主22:22:34.801以READ_FAILED_STOP_NO_RETRY停止，副本全部作业禁用，22:22:36.915新进程报告完成。采集启动器、宿主、七个worker及报告进程均已退出，无强制清理；微信应用保留，监测`pra`已删除。旧Run/Event/Job、Task/operation/库存交易/发送尝试和主数据未变，原来源及直接源码哈希未变。`continuous-evidence.json` SHA-256 `de2c371a2d9cc35d756e5cbc7ca5af948f682652845e1bfc484fa9a92972ff9e`原样冻结，`cleanup-proof.json` SHA-256 `c07b7eb17213b5346ad2c04a9cc52d7f55a1ad8fc8584b5d35dc75bc6d7cf77b`绑定失败、时序、旧事实保护和收尾；`source-qualification-proof.json`补充五份完整累计和三个SKU的本轮来源资格。21:20登录失败及10月14日通过证据均保留，不被本次局部失败改写。

当前直接缺口是晚间表在持续运行末轮未能于预算内取得可接受稳定来源，需沿现有读取器和允许字段诊断定位；本轮不再次操作微信制造复现、不延长预算或自动启动新窗口。商品Light未在本轮启用，完整晚间Light、待机恢复、自然日结及全天长期可用亦未宣称通过。

## 26.27 按影刀既有流程补齐只读异常处理与安全诊断（2026-10-25）

负责人追问与影刀端的错误处理差异后要求“进行补全”。本次只改读适配器及既有测试，按原`_raise_classified_ui_error`、`_recover_login_if_needed`、URI启动等待和已验证导航职责迁移，不新建调度器、业务表、身份绑定或恢复服务。第26.26节原失败证据保持，既有采集/停止进程不重启；代码实现、离线证明和实机结果分别报告。

URI仍只允许一次初始打开，按影刀原20秒期限等待窗口就绪，替代原1秒后即失败；缺失、歧义窗口、启动超时及截止分别失败，等待中仍受本轮/宿主截止约束。活动页及目标窗口外层可见提示按已知内容区分登录失效、网络/加载、白屏、凭据拒绝、验证码及频控/风险限制；隐藏提示和旧文档残留不作为当前事实，避免网页外层弹窗漏停或旧警告误停。普通加载、首屏结构/行暂缺经有界观察后最多一次局部重新进入原只读页；中途登录失效复用既有员工登录入口，不引入新凭据渠道。恢复不打开URI、不重启微信、不重跑整个Light/Full或完整订单旅程；已滚动累计的部分列表禁止回到首屏拼接新来源，恢复后仍须通过原完整性、日期、数量/金额、尾标和前后累计一致性校验。

验证码、频控/风险提示和凭据拒绝在任何新输入或凭据读取前停止，并阻止同一Native Reader宿主继续生成工作进程；不会尝试验证码或反复登录。局部恢复自身受原读预算、源阶段、claim heartbeat、前台焦点及绝对截止约束；没有延长总预算，无法合格仍失败，不把错误变成零销量或推断成功。原风险提示没有留存于第26.26节，不能用本版分类倒推那次超时已经属于微信风控。

稳定读取保留最后拒绝原因、读取阶段、观察次数及恢复原因/次数。Native worker仅传递固定代码、阶段和有界数字，兼容原二元错误协议，并校验新诊断字段；原始树、页面文字、URI和凭据不进入错误消息。诊断从工作进程到既有Automation Run.error_message持久保存，重开仓库可回读；底层预算终止不会覆盖之前有意义的解析原因，预算/claim/限制错误也不会被残留网络错误替换。父进程强制结束无响应SDK时，仍可能只有原有WINDOWS_UIA_TIMEOUT，不能捏造未收到的子进程诊断。

扩展三个既有测试文件，覆盖慢启动、一次重入、登录中途恢复、暂缺行、白屏/网络、限制停止、无额外凭据访问、焦点/预算/claim、部分滚动禁止重置、总量变化拒绝、原生协议隐私，以及恢复后Importer/同窗口不重复和失败诊断落库的两条最小链。初轮收口65项后，补上外层提示/隐藏提示/旧文档三项边界及九项直接回归，最终有68项不同定向用例通过证据，三文件累计pytest 54.69秒；五个Python文件Ruff和UTF-8/AST通过。首次新增原生夹具漏掉截图观察耗时，修正一次后通过；两个旧用例原先断言通用错误，与本版安全的具体中止代码不同，更新断言时误落相邻用例，定位后纠正并仅复核受影响三项通过。各轮失败及原因保留，没有碰绿、全量回归或CI。

Git外`D:\PRA_Runtime\f1_uia_exploration\20261025\error-handling-migration\migration-evidence-final.json`，SHA-256 `797c8cf74a4ae9e698248db22786d89900b19f8d213ce08307e54054210efc69`，绑定影刀原函数/源文件、本版五文件哈希、各轮验证及第26.26节原失败证据，并承接初版`migration-evidence.json`（SHA-256 `46a73a48dd699ced70f429cc189188267f42428597e23d9566d1aa9d8cb0d75a`），保留外层提示补充前的记录。**本轮三项异常处理缺口的离线实现及直接验证已完成；新版实际页面恢复仍未实机验证、未部署，原第六轮失败不改写为修复成功。** 本轮没有微信输入、真实采集、修改生产/Runtime/映射、发送消息、提交、推送或部署，也未创建或恢复自动唤醒。后续真实断网揭示此前测试未覆盖的公告误判和网络错误后空来源误接纳，见第26.28节，不用本节离线结果抵消该实机失败。

## 26.28 手动断网实机暴露空来源误接纳与直接修复（2026-10-26）

负责人要求“需要手动进行一次断网验证”。本轮只使用10月25日已停止的隔离Runtime副本，启用既有当前销量只读链的一轮领取，原生读取65秒、绝对截止80秒；不启用URI、凭据、持续调度、商品操作或真实sender。两次准备失败没有断网：首次从商品页返回首页时入口不唯一；手动返回首页后，首页公告“欢迎使用蚂蚁花团供应商端”被新分类误判为登录页，有界一次恢复后超时。两份失败原样保留；首页公告判断已复用既有今日供应/明日备货就绪条件修正，真实密码表单和限制提示仍优先，不声称修复了首次页脚歧义。

实际发生两次短时WLAN断开，均已恢复。第一次网络确认脚本等待DNS/TCP过久，工作进程在真正点击备货前超时退出，标记INVALID，不作为原生断网证据。去掉断网后的DNS等待后，第二次于23:27:03.407断开，23:27:03.485确认无线链路离线，23:27:04.118开始点击明日备货，23:27:05.502观察到网络错误，23:27:05.852观察到Windows自动重连。没有再次断开来维持故障，也没有重开小程序或重试登录；本次不构成持续断网停止证明。

**本次业务验收FAILED，不能把Run SUCCESS写成断网恢复通过。** 该轮没有触发局部重入，网络提示消失后接受了10月27日TRUSTED_EMPTY、0行来源，23:27:11结束来源、23:27:15导入并标记Run SUCCESS。虽然完成/导入均晚于自动重连，仍不能证明空来源来自一次成功的新请求；“导航等待吞掉网络错误→提示消失后空列表合格”的缺口已由离线夹具复现。副本中的SUCCESS及空事件保留，不删除、不改写为历史FAILED，也不将它作为可靠销量或库存依据；未影响生产库。临时网络恢复进程在23:27:21确认原连接及外网TCP可达并退出，采集宿主/worker/网络进程全部退出、副本作业禁用；源候选、输入/运行源码哈希及旧Run/Event、Task、operation、库存、发送、主数据未变。

直接整改复用已有一次局部恢复：冻结入口观察到网络/登录错误立即交回Reader，不继续等待错误提示消失；稳定观察中的网络错误也必须立即执行尚可用的局部重入。恢复再次报网络错误、恢复额度已用或已开始滚动不允许重入时立即失败，不能后来接纳空页。没有新增表、网络轮询服务、缓存、授权旁路或扩大读取预算；没有再次实机断网验证修复版。

本轮三个既有测试文件中30项不同定向用例有最终通过证据，含真实公告、错误提示消失后空页、重入后仍失败及既有Run诊断/Importer重开两条链；累计pytest 15.02秒。两项新增原生回归先在旧实现中失败复现，修复后通过；共享观察整改首轮漏处理恢复返回False，保留该失败，修正后仅两项受影响用例通过。四个改动Python文件Ruff、UTF-8/AST通过，未做全量回归或CI。**实现和离线直接验证完成；修复后实际恢复及持续断网停止仍未实证，开发Agent仅在对应后续实机任务授权下推进，不自动重启。**

Git外主证据`D:\PRA_Runtime\f1_uia_exploration\20261026\manual-network-loss-2315-r4\post-fix-evidence.json`，SHA-256 `fb88d748abd3a599410dfdea515a3cf5f48f0c5f6d9a7e5807b7deb343d15220`，绑定冻结实机失败/进程收尾、运行版本与修复后五文件哈希、各轮测试及两个前置失败/一次无效实验目录。原10月25日超时根因仍未知，旧52分钟、清零/接管/映射证据不重验。没有生产切换、提交、推送、部署、真实消息或恢复自动唤醒。

## 26.29 19点前启动的跨日实机窗口（2026-10-27）

负责人要求19:00前开始跨日实机，并明确确认“今天18:55—明天00:10”，对应Asia/Shanghai 10月27日至28日。**实际18:58:24启动，晚于原定18:55但在19:00之前；19:10 Full在ONLINE入口导航失败，19:10:18自动停止，本次窗口FAILED，没有到达午夜，不能称跨日通过。** 初选10月25日停止副本因一条旧UIA子任务SCHEDULED被准备门禁拒绝，没有微信读取；失败目录保留。有效新副本改从无活动读取任务的candidate-17复制，八项原启用旧作业仅在副本禁用，原库/主数据及三项VERIFIED、原九项禁用和新增五项DISABLED无SKU关系不变。

现有stock `scripts.run_automation_service`联合宿主按600秒晚间累计、原小时10分Full和DailyClosing自然tick运行；晚间商品Light禁用，原定午夜启用，但本次未到达该阶段，不是完整晚间Light或午夜验收。19:10前Full保持禁用，未补读18:10；19:10:01自然领取Full，19:10:05点击商品管理、19:10:06点击上架中，之后`WINDOWS_UIA_NAVIGATION_NOT_CONFIRMED`，诊断`stage=ONLINE/last_reason=UIA_READER_PORT_FAILED/observations=0/recoveries=0`。没有重试、URI重开、额外登录或失败后新输入。父调度SUCCESS仅代表派发，读取子Run为FAILED；失败Full没有新价格/库存来源，不能解释为零。未观察到限制页面，不能把导航未确认直接断言微信风控；下一步由开发Agent利用本次证据定位ONLINE导航，不能自动延长或重启本窗口。

首轮累计于18:58:42完成，第二轮19:08:41完成，两次实际读取启动相隔603.33958秒，各为10月28日完整TRUSTED_EMPTY，唯一保存。新进程消费者选择第二份来源哈希，当前CONFIRMED/0扎，回读时FRESH；零量不能独立证明非零累计不相加，继续沿用既有非零证据。**19:00:02.536由现有tick自然创建目标2026-10-27的AUTO attempt1，19:00:10.847完成现有Importer导入及唯一日结锁定；收尾新进程的qualified_batch、历史锁定与订单snapshot消费者均合格。** 完整来源/顶部经原校验，消费者两项合计3扎、21.40元与唯一锁定一致，来源哈希吻合；无手动请求、第二/第三次AUTO或替代旧失败。旧10月12日两次失败和复核保留，不能与本次新日结或10月28日当前累计混用。

driver于19:10:18写失败停止、宿主STOPPED，禁用全部副本作业；19:10:20以新进程冻结唯一报告。宿主、四个读取worker、driver及报告进程均已退出，没有强制杀进程，微信保留。实际2 current/1 Full/0 Light/1 orders；对应点击7/2/0/1次，失败后输入0，不凑满原护栏上限或重复验收。来源/输入/源码哈希未变，Task/operation/库存/发送/主数据不变；旧Run/Event按baseline旧ID对原候选精确比较一致，旧Job按已授权副本禁用后的baseline一致。报告宽哈希包含新增非UI Run的差异保留，用精确检查补充，未改写冻结报告。自动唤醒`pra-10-27`已删除；没有测试、源码修改、重跑报告、提交、推送、部署、商品操作或真实消息，生产未切换。

有效Git外目录`D:\PRA_Runtime\f1_uia_exploration\20261027\crossday-1855-r2`：`baseline.json`绑定候选/输入/源码/driver哈希，`authorization.json`保存窗口，`startup-and-natural-closing.json`保留启动阶段事实；`crossday-evidence.json`冻结原始FAILED窗口，`consumer-proof.json`补充新进程日结/累计回读，`cleanup-proof.json`绑定数据库/来源/报告/进程与全部保护检查，SHA-256 `2c8087184e6d14dbf92591043c0ac6aedee29b24d7d444e07972a7f6733f6964`。全部收尾检查通过不等于跨日验收通过；19:00自然链本次已有完整证据，午夜、完整晚间Light、长期可用、待机及修复后主动/持续断网仍未因此证明。旧52分钟、清零/接管/映射证据不重开。

## 26.30 商品空态遗漏的影刀流程迁移修复（2026-10-27）

负责人要求继续修复19:10商品大扫描导航失败、参考影刀原流程、不重复已通过部分。本轮仅对停止后仍停留的供应商商品页做一次Sky可访问性只读观察，没有激活、点击、切页、滚动或恢复采集。当前页具备商品搜索/上架中/待上架/筛选/等级，空态为“暂无商品”；这不是补存的19:10原始UI树。原影刀`PRODUCT_LIST_EMPTY_LABEL = "暂无商品"`，`_require_product_list_ready`明确以结构容器或该空标记判就绪。两份影刀源码身份一致，SHA-256 `df0b2be3592793c6f5cece91beabef67fa7d213d275b371cdfd6b474a3ecffc1`；迁移Native等待/准备和解析只识别暂无信息/暂无数据，遗漏该原有分支。按观察结构扩展既有夹具后，上架空、待上架空及两边空三项在旧代码均失败，完成了对应缺口的离线复现，不把事后页面当完整历史抓取。

修复只将商品原生空态词汇集中复用于标签就绪等待、空页跳过END/HOME和商品解析；原有另外两种空态保留，不扩展今日供应、明日备货或订单空态合同。正常情况下仍一次进入商品管理、上架/待上架各一次切标签，空侧不点商品名、不按END/HOME、不滚轮，另一侧继续正常读取；不通过额外完整巡页掩盖失败，不新增调度/Service/表。页面来源绑定、新鲜度、空搜索、表头、完整行和失败门禁保留；新标记缺失或来源不合格仍拒绝，商品空态不产生销量或库存清零。

同入口补测发现：通用导航等待也可能吞掉明确网络错误，再接纳提示消失后的空页。现明确网络错误在导航等待中即交回既有一次局部恢复，不能被后续空标记掩盖；单纯“加载中”继续原等待，不重入、不增点击。可见限制、过滤搜索和持续网络失败仍停止，额度用尽不再恢复；复用第26.28节既有恢复机制，没有延长预算或加网络探测。瞬态网络错误的新增夹具先复现失败、正常加载对照通过，修正后网络错误必须重入而加载不重入，两项均通过。

两个既有测试文件中16项不同定向用例有最终通过证据，累计pytest 11.95秒，含三种真实空态路径、六项来源拒绝、错误/过滤保护、瞬态错误与加载区分，以及上架空→待上架非空的现有Importer/商品消费者/新进程重开。扩展既有Full旅程参数，仅运行新增online空分支，未重跑原waiting空分支，更未重验日结、累计、清零、映射或跨日。四个改动Python文件Ruff、UTF-8/AST通过，无全量回归或CI。**本节交付时为代码及离线直接验证完成，19:10 FAILED及其收尾证据保持；后续另行授权的有限Full实机已在第26.31节完成，不恢复旧窗口或监测。**

Git外证据`D:\PRA_Runtime\f1_uia_exploration\20261027\full-empty-marker-fix\repair-evidence.json`，SHA-256 `3d51218a85b96808adb02af1b85c40110b65a639de94bcbc4c1b20eae63f1cc6`，绑定原影刀函数AST、后续只读观察范围、旧失败证据、本轮四文件哈希和各轮定向验证。旧版复现的三项空态失败与一项瞬态网络失败均保留，修复后定向通过，不是重试碰绿。没有修改Runtime/映射、平台操作、真实消息、提交、推送或部署；生产未切换。

## 26.31 修复版商品大扫描单轮实机通过（2026-10-27）

负责人明确要求“对修复后的商品大扫描做一次实机验证”。本轮只从candidate-17创建新隔离副本，按第26.30节修复哈希启动既有Automation Full派发/子任务及Importer；八项旧启用作业仅副本禁用，Light、累计与Closing均不启用。当前供应商窗口已有登录，无URI重开，Native上限90秒、绝对截止110秒；只允许一次Full读取，失败/限制就停止，不循环补跑。没有业务源码修改或再跑pytest/全量回归。

**23:05:56～23:06:14单轮Full及业务导入PASS。** 子Run实际读取成功：上架中0条、`TRUSTED_EMPTY`，直接覆盖“暂无商品”遗漏修复；继续待上架14条、`NO_MORE`，完整价格/库存观察保存。新增一份listing snapshot、一批14项product observations（3 VERIFIED、11 DISABLED）及一份v5 receipt，归档ACK为WRITTEN。新进程三个已有SKU的消费者均合格且archive healthy，`source_run_id`明确指向本轮新子Run，非借旧来源通过；观察数量/价格按原始来源保留，不生成销量或库存清零。

实际Native读取1次、worker 1个，约18秒完成，无整轮重试。共5次点击（首页/商品管理/两个标签/待上架首商品名），只进入商品管理1次；上架空页不焦点/翻页，待上架沿原流程END/HOME各1次，滚轮0。采集宿主及worker退出后才启动一次独立报告进程；报告进程已退出，全部副本作业禁用，无新自动监测。源候选/输入/源码哈希、精确旧Run/Event、其余旧Job和Task/operation/库存/发送/主数据不变；新增当前销量/日结事件为0，订单来源/明细新增为0。没有重验日结、累计、清零、接管、映射或整个跨日窗口。

Git外`D:\PRA_Runtime\f1_uia_exploration\20261027\full-empty-marker-live-2303`，`full-live-evidence.json`冻结读取/导入/动作，`consumer-proof.json`记录本轮消费者来源及增量，`cleanup-proof.json`绑定数据库/文件/进程与全部检查，SHA-256 `e096fe8ce76df699c05e00dd15df21cfbcccfe5df98476885f1c32a1f69c492d`，全部检查通过。**第26.30节修复版有限Full实机项完成；原19:10及中断跨日窗口仍为FAILED，不用单轮通过改写历史，也不声称全天长期、网络故障恢复或待机已通过。** 生产、平台商品、真实消息未改，没有提交/推送/部署。

## 26.32 原频率无人值守午夜续跑通过（2026-10-28）

负责人要求“继续无人值守跨日实机验证，按原流程控制操作频率”。本轮从第26.31节已冻结PASS的Full副本另建Runtime，复用23:05商品来源，不安装Closing或重复19点日结；首轮对齐27日23:50，延续已确认的28日00:10截止，避免午夜前后高频重复读取。**实际23:50:00启动，23:50:18首轮成功；00:00:03原Light自然触发、00:00:27成功；00:10:03正常STOPPED，00:10:04新进程报告冻结。本次20分钟有界续跑PASS。** 目录2340和脚本START只是最早准备窗口，不是实际启动；原18:55整窗仍FAILED，不用本次较短窗口覆盖。

实际只读1次明日备货累计、1次午夜Light，启动相隔600.74907秒；Full/Closing/订单读取均0，未追加明日清零、映射或停止重启。Light自然领取的scheduled_for为28日00:00，按原流程读今日供应及上架中；可见今日供应选中28日，覆盖起点27日18:00，空态/表头/范围合格。午夜前后两份完整来源都归28日、同一覆盖起点，各0扎、各自唯一持久保存，日期证据及来源哈希分别保留。新进程消费者选中午夜后最新来源；截止时CONFIRMED/FRESH、0扎，清理回读时已随时间变STALE，仍保留同一来源，不伪造持续新鲜度。零量不能独立证明非零算术连续，旧14日1扎证据复用；没有重开这些已通过项。

两次采集记录点击3次和8次，无整轮重试；原生每读90秒、宿主00:10硬截止，护栏不凑满。截止后没有新输入，driver禁用全部副本作业，无强制终止；宿主、两个worker、driver及报告进程均退出，微信/其他服务保留，监测`pra-10-27`已删除。来源/输入/源码哈希未变，精确旧Run/Event、原观察/订单来源行、Task/operation/库存/发送/主数据不变。旧Job业务字段及最终禁用状态不变；原UI作业仅同值准备upsert和授权Light启停的updated_at变化，差异原样保留，不误称字节完全相同。没有新测试、代码整改、提交/推送/部署或生产切换。

Light沿既有`UiaListingHandlers.light`直接保存一批ACCEPTED、scope/end合格的商品观察及当前销量来源，批次中的原始scan与持久UIA capture吻合、Run output hash与批次hash一致；本次在线空页没有商品item，未产生库存清零。Light不生成Full专用listing snapshot/v5 receipt；23:05 Full归档及旧数据保留不等于价格/库存全程FRESH，没有因30分钟时效临时加Full。首份收尾脚本误按Full要求Light新增snapshot/receipt，故检查项为false；该检查错误和原文件保留。根据启动时已绑定、未变更的Light合同补充验证后全部有效检查通过，没有改业务源码、运行数据或重新执行report来改结果。

Git外`D:\PRA_Runtime\f1_uia_exploration\20261027\continuous-midnight-2340`：`baseline.json`/`authorization.json`绑定范围与来源，`aligned-startup-proof.json`保存实际起点，唯一`crossday-evidence.json`冻结原运行，`consumer-proof.json`记录源阶段/唯一性/消费者时效；原`cleanup-proof.json`保留检查口径错误，最终`cleanup-reconciliation.json`按既有Light合同收口PASS，SHA-256 `92677d847461f860e72ca57445872dd05b841e1b96cde470b9e1d5743fa5b1b3`，绑定原检查、原始数据/源码、进程与口径更正依据。本次窗口及新版午夜接管已证明，不再列为待结果；不扩成全天长期稳定、主动断网或待机恢复证明，原19:10失败及23:05 Full通过各自保留。
