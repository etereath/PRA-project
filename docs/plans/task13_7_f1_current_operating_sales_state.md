# Task 13.7-F1 — 当前销售经营态完整功能

Issue：#62。规划基线：`main@aaa93497ea2862fc80d303be2aeafc65227d943b`（#61 已合并）。
交付状态：主运行链已实现；保存凭据重登、午夜后目标日订单实读与修正Reader回放通过，备货多屏按负责人确认实现；精确零点边界与整包验收未完成，最新证据见第25节。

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

- 冻结期：`CurrentTradeDaySalesObservation` 读取当前交易日的品种、等级、累计数量；先在真实页面确认入口、数量含义、单位、reset、零值、完整性和适用窗口。不存在的订单 ID、金额、下单时间不得伪造。
- rollover 后：复用 current-trade-day Order Observation。接管须兼容 platform/trade-date/scope/unit/as-of，不把两个累计值相加。
- 不同时间的 22→25 可以是正常增长，不因此机械报冲突；较旧订单证据不能把较新的累计值压回去。未证明覆盖时，不把差值自动标成精确区间销量。
- Light Scan 保留价格/Exposure/状态及符合现行条件的 QUICK-derived 辅助；辅助不是 CONFIRMED 直接事实。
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
| F1-AC02 | 累计22→25、随后订单来源接管：兼容来源接替而非相加；更旧证据不使较新 current 回退 |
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
