# Task 13.7-F2 — 完整交易日经营周期

Issue：#63；上游 F1 #62 / PR #65；强制收尾 F3 #64。
规划基线：`main@aaa93497ea2862fc80d303be2aeafc65227d943b`。状态：主运行链已实现，午夜后目标日订单实读与修正组件回放通过；精确临界时刻与整包验收未完成，最新增量见第20节。

## 1. 交付原则

本任务按可使用的完整经营功能交付，不把 Closing、订单字段、Supply、Carryover、页面各自做完即停。代替未实施的 3D/3E 技术阶段；普通内部步骤由 Codex 连续完成，整包功能旅程通过后一次送审、集中整改。
最新 Owner 裁决：**F3 Authority Cutover & S3 Retirement 必须完成，13.7 才算完成。** 不能把旧复杂度长期保留给后续开发。

## 2. 管理者能完成的完整功能

一个交易日结束后，上一日形成独立历史日结；新日结余和新供给可录入、修订并与实时销售承诺组合，用于人工经营决定：

`18:00 平台换日 → 新日销售继续观察 → 19:00 Closing(上一日) → 20:00 planning checkpoint → Supply 收敛 → 当前经营参考 → Human 决定`

时刻采用平台 TimePolicy（当前蚂蚁 Asia/Shanghai），不是运行机器本地时区。20:00 不第二次换日。

## 3. Closing 与订单证据

- 复用既有 Order READ_ONLY，先确认真实页面日期、完整范围、尾部/可信空页和订单字段。purchase_sequence 是页面可见“第 N 次购买”，不是 occurrence_no；不得从订单号、买家身份或历史猜测。
- 只补确有需要的字段/解析/最小持久化，并给出缺失值和类型语义。没有真实字段证据不得声称该采集能力完成；不添加财务净额、退款、买家 PII 等新范围。
- 19:00 采集被冻结的上一交易日；成功按平台/日期锁定正常自动重扫。既有事件/结果足够表达时不新建另一 Closing 状态机。
- 首次失败报告+一次自动重试；第二次失败至既有 Closing S2 Review，停止自动重试。普通 Closing 故障不自动升级 S3/S4；如实时 Provider 同时失效，F1 Health 独立评估。
- 需要历史维护时使用有权限的显式入口，记录 actor/reason/新来源，不让普通 late-data 重开成功日结，不把旧多版本 Settlement 当新 Closing。
- Closing 结果只影响历史日结查询；不直接修改新日 Commitment、Supply 或实物库存，也不自动生成销售任务。

## 4. Supply、Carryover 与真实管理入口

- 同一 production_date/商品范围/单位：PRODUCTION_FORECAST → HARVEST_ESTIMATE → PACKAGED_ACTUAL 是覆盖，不相加。高阶段优先，同阶段使用最新有效修订；晚到的低阶段不能覆盖高阶段。
- CARRYOVER_CONFIRMED 是进入新平台交易日后确认的、未被上一周期销售承诺占用的剩余。它与新生产供给分轴，昨日 Packaged 不自动成为今日 Carryover。
- 复用现有 HarvestForecast/输入资产，完成有权限的录入、修订、回读、历史与现有 Web 页面，不能只交一张表或离线 selector。
- 日期/范围/单位/粒度兼容时：经营参考量 = 已确认 Carryover + 当前有效 Daily Supply - F1 Current Sales Commitment。缺失保持 unknown/incomplete，不补零；不同粒度不得擅自分配到 SKU。
- 这些是经营参考而非 physical inventory balance，既不覆盖实物台账，也不据此重新引入 Exposure<=实物 的硬限制。Human 保留定价/上下架/Exposure 决定权。

## 5. F1/F2 组合从开发时开始

F1 是 current sales query/selection/health 单一 owner。F2 直接调用其真实服务，并保留 source/as-of/quality/scope；不得复制一个自己的 Commitment 算法或把 mock 当正式依赖。
F2 可先并行完成 Closing 和供给输入，但送审前必须在同一隔离 Runtime 集成真实 F1 固定提交，跑过完整跨日旅程。必要时在本分支整合 F1 进展；最终合并前同步已审查 main，清楚区分依赖提交与本功能增量。

同一主 Codex 负责接口、Schema migration 顺序、共享 Order capture、Automation composition 和 Web 查询的整合。首次可用 F1 接口就与 F2 连接；不等 F3 第一次联调。涉及共享文件由主负责人串行接入，不让两个分支各造一份不兼容模型。
F3 负责跨功能 authority/记账退役，不替 F2 补做缺失的功能接线。

## 6. Authority 与会计边界

在隔离 Runtime 中实际运行 F1/F2 新模式和 Web 查询，生产仍保持既有 authority，直到 F3 获得授权后执行统一切换。
既有 `build_order_read_only_handlers()` 中 order-import→Settlement/InventorySalesApplication 副作用不可照搬到新 Closing。复用适用的 Reader/Importer/Queue，隔离旧 post-import accounting。
F2 不裁决唯一 physical/accounting event，不把 Closing、累计销量、Supply 修订当作自动扣库存事件。发现 IG-05 决策缺口交 F3 主负责人集中裁决，其余授权内功能继续。

## 7. 功能级验收

| ID | 端到端场景和关键结果 |
|---|---|
| F2-AC01 | D 结束、新日 D+1 实时销售继续；19:00 Closing 只写 D，20:00 不换日，不污染 D+1 Commitment |
| F2-AC02 | 成功 Closing 重启/重复触发不重扫；失败报告后只重试一次，第二次进入 S2 人工；当前销售观察/安全恢复不被历史故障连坐 |
| F2-AC03 | 真实 purchase_sequence 采集、类型/缺失/允许字段边界、精确重放及历史证据保留；occurrence_no 不替代复购序号 |
| F2-AC04 | 从真实管理入口录入 Carryover40、Forecast120、Harvest115、Packaged113，F1 Commitment20：参考140→135→133；Commitment35时为118；迟到Forecast不能覆盖Packaged |
| F2-AC05 | 重启、重复导入/提交和同阶段修订不重复累计；无确认 Carryover、缺失供给或1:N SKU归属时不造数，页面与服务一致 |
| F2-AC06 | 在真实 F1 服务+正式 F2 接线上跑完周期，Closing/Supply/Exposure 不改实物余额与交易台账，不调用旧计划/扣减链；历史证据保留 |

上述数值是隔离验收样例，不是实际农场生产数据或默认阈值。F1 接口证据、真实新采集 READ_ONLY 和测试结果分别列出，不能相互替代。

## 8. 复用、减法与禁止扩张

复用 Automation/TimePolicy、Order evidence、Review/Token/Outbox、现有库存台账与输入资产。必要新字段/表说明现有模型不能表达的具体事实，不固定新表集合，也不为每个 stage 建子系统。
不建设第二 scheduler、daemon、Queue、通用 Provider/审批框架、Exposure allocator、多账号/session/page identity、第二平台或 Agent Controller。
本功能替代的旧正常接线记入 F3 退役范围；功能内已经无消费者的代码随替代删除，不能用“等待 S3”永久保留双实现。

## 9. 连续施工、验证和权限

开发按完整功能推进：探索→实现→真实接口接线→有授权的只读验证→端到端旅程→集中送审。普通修补不逐次停工；只在真实事实冲突、未裁决记账、超出授权或误写/数据破坏风险时升级。
遵守 AGENTS 验证预算。需要扩大测试或真实 READ_ONLY 时一次汇总本功能需求，不把每张表每个 helper 变成审批。没有现场权限可继续其他实现；不能以 fixture 代替 IG-07 实机证明。

送审提供固定 SHA、F1 真实依赖 SHA、功能场景/源码/断言、实际入口、重复/重启/故障结果、新旧路径差异及未核验项。实现通过不等于生产切换通过。
保持 Draft；当前不授权 merge、部署、生产迁移、真实平台写或 cutover。完成 F2 后仍必须执行 F3/S3，不能跳过强制退役。

## 10. 开工与首条完整链（2026-10-04）

负责人已明确开始 F2，今日无实机数据。F1 本地开发快照固定为 `9b95ea1ca8d187d86e0207b21a18b052a58af5cf`，已整合到本 F2 分支；该快照仅保留既有定向证据，不宣称 F1 实机/整包验收完成。首条链为管理页有权限录入/修订 Supply 与 Carryover → 持久回读/历史 → 调用真实 F1 查询得到当前经营参考；Closing 和真实订单新字段继续属于 F2 后续范围。

新增持久结构的具体理由：现有 HarvestForecast 工作簿只表达品种等级预测，没有供给阶段、明确单位、结余轴、操作者、幂等键或并发修订历史。直接覆盖文件会让包装实数被晚到预测覆盖、重复提交相加或两位管理者互相覆盖；库存 ledger、Task/operation/attempt/Review 分别承担实物和执行责任，不能挪作这些经营输入。复用现有品种等级分组和 master-data 产品选项，新增一张 append-only 修订表，同时表达同生产日三阶段与独立交易日 Carryover；不复制成平台库存，不新建审批、后台进程或状态机。

表内保存服务器序号/时间、主体、理由、幂等摘要和同范围同阶段上一版本；修订以事务内 expected previous 比较防止丢失更新。同阶段显式撤销以 quantity=null 的新记录表达，保留历史并使该阶段退出当前选择，零值仍是明确有效输入。三阶段按最高未撤销阶段覆盖，Carryover 单独取最新有效确认；不能自动把昨日包装量复制过来。Carryover 不允许提前确认未来交易日。新的 Runtime v20 仅在隔离数据库验证，不升级生产 Runtime。

经营参考保持品种＋等级＋单位粒度，并只组合所选生产日与当前 F1 交易日相同的记录。直接消费 F1 `read_all()` 的同名同等级聚合及其来源、质量和时间；没有对应聚合、单位不兼容、过期/冲突或缺少任一输入则参考量缺失，不从“没有对应行”猜销量为零，也不投影为 SKU。明确可信的平台空页可证明当前销量为零。不同名称映射和更细粒度仍要求另外的对应证据，不靠字面相似或比例分摊。

订单字段缺口：现有 occurrence_no 仅保存同指纹重复行的顺序，若拿它填复购序号，会把第一次购买误报为复购。补充 purchase_sequence 可空正整数：未读取或页面未提供时为 null，明确“第 N 次购买”才解析为 N，拒绝布尔、零、负数、小数和其他文案。沿现有 Adapter → Importer → immutable order evidence 持久化，不另建买家、订单身份或采集框架。缺失字段不改变既有内容 hash；字段存在时纳入 raw / batch hash，防止新增字段被修改而仍视为同一证据。旧历史不回填、不重写。这里完成的是离线字段通路，真实 UIA 抓取及页面语义仍待实机核验。

## 11. 首批实现与定向证据（2026-10-04）

后续施工说明：Closing 不能直接调用旧 order runtime 的 Settlement/InventorySales 回调，否则会由历史采集改写实物库存；也不能仅以页面内存记住“成功”，否则重启会再次重扫。新增一个职责有限的日结协调服务，复用现有 FULL_MARKET_SCAN 父 Run / ORDER_SCAN 子 Run、lease/UI gate、Importer、不可变来源、Run 事件和 Review/Outbox。两个明确日结 Job 与 F1 共用唯一 Automation 宿主/进程锁，不增加表、Schema、daemon 或 Queue。成功来源指针、采集开始标记和维护 actor/reason 均保存在既有事件中；正常失败至多两个持久 attempt，通知由这些终态 Run 重建。历史维护通过有 SYSTEM_ADMIN 权限的管理入口持久交接新的只读采集，绑定旧来源版本；复核只能在合格新证据落地后收口，普通“通过”不能把缺失历史伪装成成功。

- 真实入口：启用与 F1 相同的明确 cadence 后，`/management` 链接至 `/management/supply`。GET 展示日期、品种等级单位、当前各阶段、历史、F1 来源/as-of/质量及参考量；POST `/management/supply/revisions` 复用 Session、MANAGE_BUSINESS、CSRF，持久化后 PRG。默认未启用模式为 404。页面不会提交平台操作。
- 同阶段事务内 CAS，主体＋提交编号幂等；同编号不同内容拒绝。提交已落库但响应丢失时返回“不确定”，原表单相同编号可恢复回执。供应修订不可 UPDATE/DELETE；数量 null 是有原因的显式撤销，零是有效数量；结余复核和日期校验在服务端执行。
- 隔离 WSGI 旅程通过实际订单 Adapter/Importer 和 F1 查询，验证 Carryover40 / Forecast120 / Harvest115 / Packaged113 与销量20组合为140→135→133；晚到 Forecast999 不覆盖 Packaged；后续独立订单批次确认销量35后参考为118。重启不重复累计，库存 authority/ledger 各表保持不变。
- `purchase_sequence` 从可选页面字段到正式 Importer、SQLite 和既有 OrderSnapshot 回读贯通。重复订单 occurrence=1/2 可以同时 purchase_sequence=7；缺失仍为空。使用固定 F1 源码计算的旧批次 hash 金值验证历史兼容，修改新字段拒绝精确重放。没有扩展买家 PII 或影刀采集。
- v20 使用原迁移事务；失败回滚、重复迁移、唯一提交索引与不可变触发器检查已验证。旧 v14 provisional 门禁只在已记录 v20 迁移时认可新字段，避免把有业务数据的 v20 误判为旧临时表；没有放开旧 provisional 证据自动改写。

新增测试对应此前未覆盖的真实风险：阶段相加/覆盖错误、两名管理者并发丢失更新、响应丢失重复修订、错误日期或单位造数，以及新复购字段破坏旧证据 hash。复用现有订单采集/导入、Web 登录/WSGI、商品工作簿 fixture，没有新增测试框架。四文件范围为 `test_daily_supply.py`、`test_runtime_schema_v20.py`、`test_order_purchase_sequence.py` 和直接依赖 `test_order_observation.py`（不重跑纯 identity 函数测试）。首轮 Supply 五项因 fixture 未配置 mapping 工作簿失败，补齐真实配置并统一名称归一化后各复跑一次通过；字段扩展后追加批次18 passed / 2 failed，修复旧 Schema 禁用字段检查和 snapshot 无序集合断言后两项各复跑一次通过。当前20个不同定向用例有通过证据；累计 pytest 约33秒，未跑完整回归、全仓检查或 CI。

边界：此批完成供给链与订单字段离线通路，**不是 F2 整包完成**。19:00 Closing 的成功锁定、一次重试、S2 Review、管理员历史维护及其实际后台接线尚待实现，不能拿既有 Settlement 代替；已定位旧 `build_order_read_only_handlers()` 会调用 Settlement/InventorySales，后续新 Closing 必须排除该回调。完整跨日合成旅程、真实 UIA 页面字段/日期范围、浏览器视觉验收及 F3 authority cutover 仍未验证或未实施。完整验收所需扩大验证遵循 AGENTS 授权门禁；本批定向结果不替代完整 Gate。没有部署、生产迁移、通知发送、实机或平台写。

## 12. 独立 Closing 与同 Runtime 跨日链（2026-10-04）

本节为供给首批本地提交 `f0c2604` 后的最新增量，第11节“尚待实现”保留其当时的证据边界。已完成日结协调、后台接线、受保护管理入口及与真实 F1/Supply 的隔离跨日组合；仍不是实机或完整 Gate 结论。

### 实际入口与责任

- `DailyClosingService` 复用现有父子 Run、UI gate、lease、Order Adapter/Importer 和 Run 事件。19:00 使用平台 TimePolicy 时区确定目标 D，Run 属于 D+1，采集绑定冻结 D；20:00 不换日。成功事件记录 batch/hash/观测时间/数量/金额/复购序号缺失数，并锁定正常自动重扫。
- 两次自动 attempt 使用确定的持久请求键。首败留下可重建的报告并交一次重试；第二次失败创建 Closing S2 Review＋Outbox，停止自动重试，不升级实时 Health。普通日结失败不影响 F1 新日观察，暂停共用 F1 只读宿主则保留全部待办并在日结页说明恢复入口。
- 读取前的 STARTED 事件在 live claim 事务中落地。重启有已导入批次则校验并复用；只有 STARTED、没有结果时该 attempt 以中断失败结束，不偷偷重读。导入成功但本地日结发布失败时，第二 attempt 复用第一批合格来源而不再次采集。成功指针与 Review 收口同事务，未发送的复核催办沿既有 Outbox helper 撤销；已进入不确定投递的历史不被猜测改写。
- `/management` → `/management/closing` 提供历史状态、冻结订单明细和修订来源；POST `/management/closing/maintenance` 要求 SYSTEM_ADMIN、Session/CSRF、理由、提交编号、目标日期和预期旧来源。HTTP 仅持久交接，后台单次只读采集；维护失败不自动循环，成功保留旧来源并以新来源收口复核。采集前和发布时核验旧来源，幂等并发提交恢复同一 Run。普通 Review 批准或单击 token 不能替代历史证据；通知引导登录维护页。
- 原 `run_automation_service`、进程锁和 heartbeat 承载 F1/F2。隔离配置 `PRA_ENABLE_DAILY_CLOSING=1` 是显式安装两个日结 Job 的入口，需要同时配置 F1 cadence 和注入合格本地 Reader；两个新 Job 在同一事务安装，不覆盖既有启停状态。之后调度以持久 Job 配置为准，移除安装变量不撤销已交接责任。旧 Settlement composition 拒绝加载已配置 F1/F2 的 Runtime；新模式也拒绝混入旧 Job。没有新 daemon/Queue/Schema，也没有影刀 transport、旧 Settlement、InventorySales 或销售计划回调。

### 定向验证

新增测试覆盖此前没有证据的生产风险：历史成功后重复采集、崩溃/ACK 丢失导致重读、历史失败污染实时健康、第二次失败后无人接管，以及管理员维护重复交接和错误覆盖旧来源。沿用原订单 fixture、Importer、Automation、Web 登录/WSGI 和工作簿 fixture，实际调用 F1 查询，不复制 Commitment 算法。

本轮四文件内20个不同用例有通过证据：`test_daily_closing.py` 12项；F1 Recovery 两项；F1 Host 一项；Supply 五项。日结首轮8项在 fixture setup 阶段因 Job schedule_expression 为空报错，改为既有 MANUAL_ONLY/CHILD_ONLY 合同的 `-` 后，8项各复跑一次通过。后续新增宿主/暂停、跨日 Supply、并发交接与相应整改的直接验证通过；累计 pytest 约119秒，未超过四文件或两分钟预算，未跑完整回归/全仓检查/CI。

明确断言包括：18:30 只有新日观察，19:00 锁定旧日，20:00 新日不变；重启只采一次；两败后 S2、F1仍S0；不完整历史不成为零；ACK/本地发布中断复用来源；通知存储故障后可从 Run 补投；有权限登录表单→持久维护→后台新来源→Review收口/未发送催办撤销；同一 Runtime 内 Carryover40、Forecast120、Harvest115、Packaged113 与新日 Commitment20 得140→135→133，20:00 Commitment35 得118，旧日来源和库存表均不变。

### 仍未取得的证据

没有实际 UIA Reader/冻结页面/purchase_sequence/date-reset 的新现场证据，没有浏览器视觉验收，也未运行完整跨日故障矩阵或完整回归；完整 Gate 仍待相应授权和证据。stock CLI 缺少合格 Reader 时仍在打开 Runtime 前拒绝，不以 fixture 宣称真实采集可用。F3 统一 authority cutover 与 S3 强制退役继续必做；当前没有 push、部署、生产迁移、真实通知或平台写。

## 13. 实读订单与隔离 Closing 回放（2026-10-04）

用户授权实机验收后，基于 `bf93d38` 通过微信小程序 UIA 读取两个历史交易日。其中一日需跨屏滚动，两日均核对实际日期、明细数量/金额和“没有更多了”；复购序号可读。现场边界及冻结页发现统一记在 [F1 计划第 15 节](task13_7_f1_current_operating_sales_state.md#15-冻结期-uia-实读增量2026-10-04)。未改变真实平台数据。

为验证新证据可进入既有链，复用当前 `_runtime`、库存快照和正式 Adapter/Importer/Closing，在 Git 外创建独立 SQLite，用只读本地 capture 回放，不把回放类宣称为实时 Reader。执行一次约 10 秒通过，无失败复跑：自动 Closing 锁定目标旧日 → 重建服务不再读取该日 → 管理员 Service 入口维护更早历史日 → 合格来源锁定，复购序号完整保留，库存快照不变。没有提供虚假主数据映射；订单品种等级事实保留，SKU 归属仍未证实。现有 Web 登录/CSRF 证据继续复用，本轮未重做浏览器或 HTTP 验收。

新交易日没有实读订单 capture，回放 Reader 明确拒绝该请求；正式查询保持新日未知/S3，未被旧日成功 Closing 污染。这证明历史链隔离有效，同时是当前销售端到端尚未成功的明确结果，不能计为 F1/F2 跨日完整旅程通过。实际采集发生于 20:00 后，19:00 定时触发、18:00 reset、订单 rollover 接管仍仅有既有离线证据或待现场证据。

本地目录 `D:\PRA_Runtime\f1_uia_exploration\20261004` 的 UTF-8 采集文件已逐字回读；原始经营数值和隔离 Runtime 均不进入 Git。内容 SHA-256：

| 文件 | SHA-256 |
| --- | --- |
| orders-20261004.json | a4e07890c682d51f6ddfbe2b8194aa763b40b30219690eb5ed30a24ab67c3ea2 |
| orders-20261003.json | d3a2da6fdc31e1378c95788f0897b1e39d5b7551b7b49a732e2854d27f3460af |
| replay_acceptance.py | ae02460a5aabadda465b3abb6478f396171c942f304fbfaf6895e80124d3ec00 |
| replay-result.json | e1b23d6a53e71c58f90414765b7a115ec49273ea5b4c8976ccee2bde8a831118 |

状态增量为 **REAL UIA EVIDENCE / ISOLATED CLOSING REPLAY PASS，整包未通过**。剩余直接依赖是合格自动 Reader、冻结期持久输入和实际跨日接管；没有生产迁移、部署、通知发送、平台写、完整回归或 CI。下一施工责任仍在本会话，不启动无人值守等待任务。

## 14. 隔离浏览器业务旅程（2026-10-04）

累计持久输入已补齐，最新 UIA 解析和日期资格边界见 [F1 第17节](task13_7_f1_current_operating_sales_state.md#17-uia-解析与同源页面增量2026-10-04)。本轮使用 Codex 内置浏览器访问仅监听回环地址的临时 Web，独立 Runtime、合成账号/商品/订单；没有连接真实 Runtime，浏览器数值不作为实机经营证据。

完成实际登录与表单操作：预测120＋确认结余40－当前承诺20得到经营参考140；包装实数113覆盖预测后为133；带原因撤销包装后回到140，历史仍保留。另一个隔离 Runtime 使用正式累计输入7和历史订单5，今日/质量/供给均显示累计来源；库存仍为原合成值72。

管理员在历史日结表单填写原因并提交，HTTP 返回持久交接后台采集；随后运行既有恢复宿主处理隔离待办，重新加载页面得到新合格来源，复购序号缺失由3行降为0行。原自动日结来源和新管理员来源同时保留，当前新日销量仍为7。这里证明浏览器表单→持久待办→后台处理→历史回读的完整交接，不是把内联表单响应当作采集完成。页面已做桌面视觉检查，未做完整移动端或跨浏览器矩阵。

界面同源误标及今日动态标题挤压已修复。测试结果统一计入 F1 第17节的四文件28项，不重复算作另一组验收。浏览器截图保存在 Git 外 `D:\PRA_Runtime\f1_uia_exploration\20261004`：

| 文件 | SHA-256 |
| --- | --- |
| supply-browser-acceptance.png | 00139748534d92b565124d8413a1f807dfcda47f3b63389bbc1eebecb8d3f19d |
| closing-browser-acceptance.png | 11208ac38f644ae138ea5f4dad6ca2413b3de0b1e91baecc55103b4978861ca5 |
| current-sales-browser-acceptance.png | 96c268161d55014e818c65daee0c32c990334cac960bf2811e5d968d51ec854c |

F2 更新为 **ISOLATED BROWSER JOURNEY PASS，整包未通过**。真实日期重置/接管、自动 Reader 接线、完整验收矩阵与 F3 authority 切换仍未完成；真实新日链缺合格事实的失败结论不变。临时服务只用于本轮隔离验收，收尾停止；没有生产迁移、部署、通知发送、平台写、推送或全量验证。

## 15. 历史维护的并发交接（2026-10-05）

继续不依赖换日实测的工作时，隔离复现确认两个不同维护表单会同时通过事务外的“没有活动采集”检查，产生两个 Run。已有历史锁定时的 expected source 比较仍能防止旧来源覆盖，但不能避免重复接管、无效采集或页面责任误示。相同表单的既有幂等键不能排除不同表单，因此补齐创建时的事务范围校验，不新增锁表、状态机或 Queue。

复用 `AutomationRepository.ensure_run` 的 `BEGIN IMMEDIATE`，在新请求插入前允许调用只读校验；既有调用默认不变，精确重放不重复执行创建条件。Closing 在该事务内重新检查宿主/日结开关、当前历史来源和同平台同目标日的活动父请求或子采集。其他维护已交接、提交期间暂停或来源已更新均拒绝，未生成 Run/Event；原业务权限、日期、原因、幂等及采集后来源比较保留。原并发相同表单仍恢复同一个请求。

新增用例复用现有 Closing Runtime、Web 和 Reader fixture，针对不同表单并发、两个开关的提交竞态及后台发布与表单提交竞态；此前相同幂等键测试无法覆盖这些风险。修复前不同表单用例确定失败一次（2.57秒，实际生成2个请求）；修复后一次复跑及直接回归7项通过（23.29秒），再验证既有 Automation 幂等子请求/单一 lease owner、Closing 跨日成功锁定/ACK丢失恢复4项通过（12.27秒）。共两文件11个不同用例通过，累计约38.13秒；目标 Ruff、UTF-8/AST 与 diff 检查通过，未运行全量回归或 CI。只关闭此并发交接缺口，不改变第14节的实机/生产验收边界。

## 16. 实读新旧日的同 Runtime 隔离组合（2026-10-06）

新 Reader 控制及初次当前可信零证据见 [F1 第19节](task13_7_f1_current_operating_sales_state.md#19-有界订单-reader-与实读零销量链2026-10-06)。继续通过 `@oai/sky` 选择10月5日，5次只读滚动取得相邻重叠、稳定汇总/完整明细和原生“没有更多了”；选择10月6日后实际回读日期、完整空态和零汇总。每个范围保存两次稳定读取，历史采集实际跨度 **276.9秒**，回放使用 Reader 显式300秒上限，不能称默认90秒采集已通过。仅 `document_text` 有尾标而活动原生树尚无尾标的中间视图没有被当作完整范围。

保存实读脱敏样本后，在一个新隔离 Runtime 顺序执行历史 Closing 的正式 Automation handlers → 当前 Reader/恢复组合 → 重启 → 认证后的今日/质量/日结/供给页面。历史非零来源锁定且复购序号保留，新日保持 **CONFIRMED 零销量 / S0**，重启两份来源都复用，历史不被新日覆盖。供给表单使用明确合成的结余40、包装实数113，真实新日零承诺得到参考153；不是对真实供给或商品执行修改，库存快照始终不变。历史阶段只运行 Closing handlers；当前阶段运行 F1/F2 组合。该顺序回放不等于生产宿主同时驱动两个真实页面，也不证明19:00触发或零点换日时刻。

第一次回放走通历史/当前/重启后，供给页面因隔离配置缺映射工作簿失败；保留失败 Runtime，仅补齐测试工作簿配置后一次复跑通过（约9秒）。它是夹具配置失败，不写成生产业务失败，也不掩盖未完成的无人值守驱动。没有新增测试文件或新持久机制；本批定向测试范围统一见 F1 第19节。

Git 外目录 `D:\PRA_Runtime\f1_uia_exploration\20261006`：`combined-order-reader-snapshots.json` SHA-256 `726d38d50145daa219ba52305d9037077d0380899fc3d720e7a78a65cef8e1fc`；回放脚本 `combined-reader-cycle-acceptance.py` SHA-256 `6b9e2acaf03d477641ed9bb828cdab0857c23fc5679572da89f96d5929ac9245`；结果 `combined-reader-cycle-result.json` SHA-256 `f44d52da61625141a280cbb4e099892183ce41d964914d7060229a4723f35dfd`。失败和通过的独立 Runtime 都保留，不含生产 Runtime；原始订单号、买家资料和完整 URI 不保存，业务字段不提交 Git。

当前为 **SAVED REAL UIA COMBINED RUNTIME REPLAY PASS，F1/F2整包实机验收仍未完成**。还需真实后台 UIA port、冻结期日期/覆盖资格和实际累计→订单接管；完整故障矩阵/回归待相应授权，F3未实施。用户已取消日期边界定时核验，本会话不会继续等待或重建它。没有生产迁移、部署、通知发送、平台写或推送。

## 17. 真实独立 UIA 宿主的同 Runtime 旅程（2026-10-06）

独立驱动及测试边界见 [F1 第20节](task13_7_f1_current_operating_sales_state.md#20-独立-windows-uia-驱动与实际宿主2026-10-06)。本次通过 stock `main()` 的 `--windows-uia-read-only` 固定入口，显式指定新建的隔离 Runtime/工作簿/heartbeat，配置900秒 F1 cadence 和 Closing；没有注入保存快照 port，没有使用影刀或启动生产宿主。真实 UIA 驱动在同一周期依次处理当前日和历史日，共4个既有父/子 Run 成功。

当前日正式订单来源为可信零/S0；历史非零来源锁定、复购序号保留。再次运行宿主没有新增观察批次、没有重扫桌面，两份来源均复用。认证后的今日/质量/历史日结 HTTP 回读一致；供给继续使用明确合成的结余/预测/包装输入和真实 F1 当前来源生成参考。库存前后相同，没有 Task、执行 operation 或真实通知发送。整个最终旅程以实际时钟进行，耗时约28秒；不声称跨18:00/19:00/20:00或午夜连续验收，也不证明首次可选目标日期的时刻。

搜索资格初版误把 UIA wrapper 的 Value 当作实际输入，实机拒绝当前和历史读源；当次没有形成合格新日零，失败 Runtime 保留为 `windows-uia-search-qualified-host-runtime`。只读诊断证实内层叶控件才是实际输入，外层包含 provider 元数据。修改驱动和既有 fixture 后，在另一个新 Runtime `windows-uia-search-qualified-host-runtime-r2` 单次复跑上述完整旅程通过。前一版尚未加入搜索资格的通过 Runtime 也保留，不用它代替最终实现验收；最初独立采集还遇到导航失效 COM 元素及验收脚本漏传 Adapter 的 `operational_time`，均修正后才取得通过结果。

Git 外目录 `D:\PRA_Runtime\f1_uia_exploration\20261006`：最终脚本 `windows-uia-host-search-acceptance-r2.py` SHA-256 `5326449eb6f4968946be8db69277560776f589ecbadd04223fae40a4106eb576`；通过结果 `windows-uia-search-qualified-host-result-r2.json` SHA-256 `77666aa18ed1d82717faff1bbf527c51b2fbb52882443bbe9326e1d6e0db0a0f`；前次失败摘要 `windows-uia-search-qualified-host-result.json` SHA-256 `ec91aebb890e16a59bebcef430bd26cb373e5ed1b3f3285d418b8923a7fab287`。Runtime、真实业务 Capture 和依赖目录仅在 Git 外保留，Git 中只记录实现及脱敏结论。

最新状态为 **LIVE WINDOWS UIA ISOLATED STOCK HOST PASS，F1/F2整包实机验收仍未完成**。关闭了真实后台订单 port 与组合入口的缺口，仍未证明冻结期日期/覆盖及累计→订单接管；实际多屏滚动、URI 冷启动和未观察布局不由这条旅程代替。没有扩大到全量回归/完整矩阵、生产部署、真实数据迁移、通知发送、商品写、推送或 F3。日期边界定时任务保持取消，不继续等待。

## 18. 冻结来源接线与同销售日接管（2026-10-07）

负责人确认明日备货覆盖18:00至次日18:00本销售日、订单页12:00接管。主要业务定义见[业务合同第10.4节](../business_contract.md#104-当前销量来源与1200接管负责人确认2026-10-07)，实现、测试与Git外证据见[F1第23节](task13_7_f1_current_operating_sales_state.md#23-负责人日期口径与冻结期运行链2026-10-07)。复用现有F1/F2共同宿主和累计输入入口，补齐冻结期Reader与12:00订单路径，不新增Closing状态机或持久机制；19:00历史采集仍只调用订单方法，20:00不换日。

正式组合定向验证经UIA解析取得冻结累计、单独历史Closing、重启复用两份事实，再于同销售日12:00取得新订单累计。当前值选用新订单累计，历史来源不变，两份累计不相加，库存不变。新真实Sky允许字段样本在新隔离Runtime回放正式冻结导入、重启及现有F2供给Service：结余/包装输入明确为合成，经营参考与F1同源，不操作真实供给或商品。105个不同用例的定向证据范围统一记录于F1第23节，不重复扩大测试。

当前为 **MAIN RUNNING CHAIN IMPLEMENTED / TARGETED & SAVED REAL FROZEN INPUT PASS**。原日期/覆盖与接管口径依赖由负责人确认关闭，主链实现已补齐；本轮未实机运行独立Windows冻结驱动、未跨18:00/12:00连续观察，尚无未观察布局及整包矩阵证据，不宣告F1/F2整包验收完成。已有订单stock宿主实读证据保留；无生产迁移、通知发送、平台写、部署、推送或F3切换，定时任务保持取消。

## 19. 多商品历史订单与备货分页（2026-10-07）

负责人打开的多商品订单已通过受支持Sky UIA核对，订单解析器按商品拆行并核对整笔数量/金额，保留共用下单时间与复购序号，相邻重复订单不重复计入。所选2026-03-13真实允许字段在新隔离Runtime走通正式历史维护→Closing父子Automation→订单Importer→日结锁定→重启和同请求幂等恢复，历史来源保留且库存不变。映射为明确合成，保存样本的实际时间用于显式300秒Reader回放；此证据不等于生产后台独立驱动多商品页面，详情、失败夹具及文件摘要见[F1第24节](task13_7_f1_current_operating_sales_state.md#24-多商品订单核对与备货多屏2026-10-07)。

明日备货多屏按负责人确认的订单式分页实现，复用有界滚动、重叠去重、尾标和前后汇总校验，未取得真实多屏备货样本。四个既有文件的定向用例与正式组件回放通过；已有冻结→12:00订单累计替换、历史来源隔离及供给参考证据继续有效，不相加两份累计。主链和此次布局支持已实现，整包实机验收与F3仍未完成；不新增定时等待，不推送、部署、修改生产Runtime、操作商品或发送真实消息。

## 20. 重登后新日订单与当前来源修正（2026-10-08）

定时任务此前不必要地遇登录页就停止；本会话现已使用保存凭据、受支持Sky UIA完成员工重登，取得显式选择2026-10-08后的完整非零订单，复购序号和尾标可读。同时间备货汇总与完整空态为零，旧F1的12:00之前固定备货路径已复现误报当前零，因此改为午夜起尝试合格目标日订单，保持18:00销售日、完整性门禁、未知/恢复和接管不相加。午夜是读取尝试起点，不冒称已经实测平台精确切换时刻；旧12:00条目保留为历史。

真实允许字段以修正stock当前Reader在新隔离Runtime走通正式F1导入/查询，CONFIRMED/S0、重启保留、库存不变；同销售日接管与Closing独立性通过两文件定向验证。实际登录、采集和组件回放范围及Git外证据见[F1第25节](task13_7_f1_current_operating_sales_state.md#25-保存凭据重登与午夜后接管修正2026-10-08)。没有把回放改称独立后台实机验收，没有真实供给修改或商品写；原一次任务修正为先重登后保持暂停，不新增等待、推送、部署或F3切换。
