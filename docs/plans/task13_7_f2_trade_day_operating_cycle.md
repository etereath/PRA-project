# Task 13.7-F2 — 完整交易日经营周期

Issue：#63；上游 F1 #62 / PR #65；强制收尾 F3 #64。
规划基线：`main@aaa93497ea2862fc80d303be2aeafc65227d943b`。状态：PARTIAL IMPLEMENTATION / SUPPLY TARGETED PASS；Closing 与整包验收未完成。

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

- 真实入口：启用与 F1 相同的明确 cadence 后，`/management` 链接至 `/management/supply`。GET 展示日期、品种等级单位、当前各阶段、历史、F1 来源/as-of/质量及参考量；POST `/management/supply/revisions` 复用 Session、MANAGE_BUSINESS、CSRF，持久化后 PRG。默认未启用模式为 404。页面不会提交平台操作。
- 同阶段事务内 CAS，主体＋提交编号幂等；同编号不同内容拒绝。提交已落库但响应丢失时返回“不确定”，原表单相同编号可恢复回执。供应修订不可 UPDATE/DELETE；数量 null 是有原因的显式撤销，零是有效数量；结余复核和日期校验在服务端执行。
- 隔离 WSGI 旅程通过实际订单 Adapter/Importer 和 F1 查询，验证 Carryover40 / Forecast120 / Harvest115 / Packaged113 与销量20组合为140→135→133；晚到 Forecast999 不覆盖 Packaged；后续独立订单批次确认销量35后参考为118。重启不重复累计，库存 authority/ledger 各表保持不变。
- `purchase_sequence` 从可选页面字段到正式 Importer、SQLite 和既有 OrderSnapshot 回读贯通。重复订单 occurrence=1/2 可以同时 purchase_sequence=7；缺失仍为空。使用固定 F1 源码计算的旧批次 hash 金值验证历史兼容，修改新字段拒绝精确重放。没有扩展买家 PII 或影刀采集。
- v20 使用原迁移事务；失败回滚、重复迁移、唯一提交索引与不可变触发器检查已验证。旧 v14 provisional 门禁只在已记录 v20 迁移时认可新字段，避免把有业务数据的 v20 误判为旧临时表；没有放开旧 provisional 证据自动改写。

新增测试对应此前未覆盖的真实风险：阶段相加/覆盖错误、两名管理者并发丢失更新、响应丢失重复修订、错误日期或单位造数，以及新复购字段破坏旧证据 hash。复用现有订单采集/导入、Web 登录/WSGI、商品工作簿 fixture，没有新增测试框架。四文件范围为 `test_daily_supply.py`、`test_runtime_schema_v20.py`、`test_order_purchase_sequence.py` 和直接依赖 `test_order_observation.py`（不重跑纯 identity 函数测试）。首轮 Supply 五项因 fixture 未配置 mapping 工作簿失败，补齐真实配置并统一名称归一化后各复跑一次通过；字段扩展后追加批次18 passed / 2 failed，修复旧 Schema 禁用字段检查和 snapshot 无序集合断言后两项各复跑一次通过。当前20个不同定向用例有通过证据；累计 pytest 约33秒，未跑完整回归、全仓检查或 CI。

边界：此批完成供给链与订单字段离线通路，**不是 F2 整包完成**。19:00 Closing 的成功锁定、一次重试、S2 Review、管理员历史维护及其实际后台接线尚待实现，不能拿既有 Settlement 代替；已定位旧 `build_order_read_only_handlers()` 会调用 Settlement/InventorySales，后续新 Closing 必须排除该回调。完整跨日合成旅程、真实 UIA 页面字段/日期范围、浏览器视觉验收及 F3 authority cutover 仍未验证或未实施。完整验收所需扩大验证遵循 AGENTS 授权门禁；本批定向结果不替代完整 Gate。没有部署、生产迁移、通知发送、实机或平台写。
