# PRA 当前业务合同

角色：Canonical / Accepted Business Baseline。承接 PR #43 G1 与 PR #45 G2；本文定义目标业务，不宣称功能已实现。
当前实现见[实现责任图](rebaseline/task13_6_current_implementation_map.md)，当前阶段与验收见[状态页](project_current_status.md)。
来源：[G1 评审](reports/task13_6_1_g1_business_baseline_review_20260906.md)、[Owner Closure](rebaseline/task13_6_business_decision_closure.md)及 Task 13.6-3 用户明确交接；旧候选版本保留在固定 Git SHA。

## 1. PRA 当前产品定位

PRA 是面向鲜切花预测性销售的经营观察与受控执行系统。

它服务的不是传统“全部生产并入库后再销售”的普通现货电商，而是：

1. 在实际采收和包装完全确定前，根据预测与结转事实开始销售；
2. 在交易过程中持续观察平台成交、价格、Exposure 与上下架状态；
3. 当前由人类管理者根据供给、成交、时间、市场和风险作出经营判断；
4. PRA 将明确的人工作业意图送入确定性校验、授权和受控执行链；
5. 执行结果、异常、人工平台修改和重新观察回到经营状态；
6. 保存足够的历史观察、人工决定和执行结果，为未来 Agent 决策与研究提供可信材料。

当前 Sales Controller 是 **人类管理者**。未来 Agent 优先替换或辅助“决策来源”，不能绕过确定性业务校验、授权、执行、回读与恢复基础设施。

## 2. 当前经营主闭环

```text
Supply / Carryover + Platform Observations
                    ↓
       Current Operating State
                    ↓
             Operations Web
                    ↓
          Human Sales Controller
     Price / Exposure / Listing Decision
                    ↓
        scoped one-shot Intent / Task
                    ↓
 deterministic validation / authorization
                    ↓
         controlled execution chain
                    ↓
     result / readback / reconcile / review
                    ↓
          updated operating state
```

本合同只冻结职责和业务语义，不要求 Intent、Task、Attempt 分别对应独立数据库表或独立状态机。

## 3. 唯一销售日界与日期语义

### 3.1 Platform Trade Date

销售业务以 `platform_trade_date` 为核心日界。当前蚂蚁花团平台按本地经营时区（Asia/Shanghai）在 **18:00** 切换到新的平台交易日。

18:00 是当前平台已确认的 capability / 业务规则，不是所有未来平台的全球固定 cutoff。未来平台必须通过各自 capability/profile 定义自己的交易日界。

### 3.2 20:00 不再是第二个销售日界

旧实现中的 20:00 `seller_operation_date` 换日语义已被 owner 取消。

20:00 左右只保留为 **planning checkpoint**：录入上一周期结余、当前交易日对应生产日的预测供给，并据此制定或修订当前 active trade day 的正式销售策略。

旧 `seller_operation_date` 字段、20:00 Settlement 调度和兼容影响已在 G2 登记为 13.7 的实现差距，不再拥有现行业务权威。

### 3.3 Production Date

`production_date` 表示 Daily Supply 所针对的生产日。Forecast、Harvest Estimate、Packaged Actual 必须绑定相同生产日后才构成同一条覆盖链。

### 3.4 Order Page Visible Trade Date

`order_page_visible_trade_date` 仅表示订单页面当前实际显示的交易日，是平台 UI 观察事实。

在当前蚂蚁平台 18:00 跨日后的冻结期，可以同时成立：

```text
platform_trade_date              = 新交易日
CurrentTradeDaySalesObservation  = 新交易日实时销售
order_page_visible_trade_date    = 刚结束并冻结的上一交易日
```

这不是日期冲突。`order_page_visible_trade_date` 主要服务订单页能力选择、Closing 目标日期验证和 rollover 检测，不应重新演变为第二套业务日历。

## 4. Supply：生产供给逐步收敛

同一 `production_date` 的 Daily Supply 有三个阶段：

```text
PRODUCTION_FORECAST
        ↓ superseded by
HARVEST_ESTIMATE
        ↓ superseded by
PACKAGED_ACTUAL
```

- `PRODUCTION_FORECAST`：采收前对目标生产日可产数量的预测；
- `HARVEST_ESTIMATE`：采收进行或完成后得到的更接近实况的数量估计；
- `PACKAGED_ACTUAL`：包装完成后得到的该生产日新包装生产总量事实。

规则：

- 三者是同一生产日、同一供给轴；
- 是覆盖/收敛关系，不相加；
- 当前有效值优先级为 `PACKAGED_ACTUAL > HARVEST_ESTIMATE > PRODUCTION_FORECAST`；
- 更晚写入的低阶段数据不能覆盖已存在的高阶段事实；
- 同一阶段的修订历史可以保留，但当前经营值只使用最新有效版本。

## 5. Carryover：上一周期未被旧承诺占用的剩余

`CARRYOVER_CONFIRMED` 定义为：

> 进入新平台交易日后，经人工或可信事实确认，**未被上一周期销售承诺占用**、仍可继续用于销售/履约的上一周期剩余量。

规则：

- Carryover 与当日 Daily Supply 是不同轴；
- `PACKAGED_ACTUAL(D)` 不会自动成为 `CARRYOVER_CONFIRMED(D+1)`；
- 销售、交付、损耗、人工处置等会改变下一周期可确认结余；
- 新周期 Carryover 必须是新的剩余事实。

## 6. Current Sales Commitment：盘中当前销售承诺

`Current Sales Commitment` 回答：

> 当前平台交易日截至现在，目标业务粒度已经形成多少销售承诺？当前值来自什么直接平台观察或辅助估算？证据有多新鲜？

它是动态盘中状态，不等于平台 Exposure，也不等于历史 `Daily Sales Closing`。

### 6.1 当前蚂蚁平台的直接 observation provider

**订单冻结期：**

`CurrentTradeDaySalesObservation` 是平台跨日后的当前交易日实时销售直接观察。它天然属于当前平台交易日，不在对象内部处理 D / D+1 映射。

当前已确认其业务粒度至少包括：

- 品种；
- 等级；
- 当前交易日累计销售数量。

它不需要伪造成订单明细，也不得制造不存在的订单 ID、金额或下单时间。

**订单页已经 rollover 到当前交易日后：**

Full Scan 中的 current-trade-day Order Observation 成为直接销售 observation provider。

### 6.2 Light Scan 与 QUICK-derived

Light Scan 全时段持续服务：

- 当前价格；
- Exposure；
- 上下架状态；
- 商品状态变化；
- 必要时的 QUICK-derived 辅助估算。

Current Sales Commitment 不通过把多个来源相加得到。当前 qualifying direct provider 接管当前 Commitment 值；QUICK-derived 只作辅助/fallback，旧来源保留为 evidence，不重复累计。

接管须核对平台、交易日、单位、覆盖范围与截至时点。不同观察时点的累计 22 → 25 可以是正常成交增长，不能仅因差 3 就认定来源冲突或自动要求人工核对；也不能未经覆盖条件证明，把这 3 当作精确的区间销量。

### 6.3 粒度与可信度分离

一个直接平台观察可以很可信，但如果它只证明“品种 + 等级”，就不能声称它直接证明每个 SKU 的销量。

同一“品种 + 等级”若唯一映射到一个内部 SKU，可以安全投影；若 1:N 映射到多个 SKU，不得按比例、平均或任意规则拆分。

这里的“唯一”必须对该观察所覆盖的完整时间范围和业务范围成立，不只是读取当时的商品在线状态或当前映射配置。页面的当日累计包含此前成交：后来下架其中一个商品，不会撤销其下架前已经形成的承诺；合并内部 SKU 也不自动恢复原 SKU 各自的成交归属。不得为了得到可分配数而要求合并或下架商品。

例如，同日 20:00 聚合累计 30，实际包含 A 14、B 16；20:05 下架 B；20:10 A 又成交 2，页面累计 32。即使此后只剩 A 在线，32 仍含 B 的 16，不能全部投影给 A。这里的 A/B 分量是解释反例的已知条件；只有聚合页面时，系统不能自行推知这些分量。下架后的新观察仍可能覆盖下架前的成交，“采集时间更晚”不等于“累计覆盖范围已重置”。

管理者把聚合 30 分配为 A 18、B 12，是经营判断，不是 SKU 成交证据；管理员确认也不能使它成为 CONFIRMED 的 SKU Commitment。可验证的人工观察或材料可以作为证据输入，但必须说明实际证明的范围，不能与单纯分配决定混为一谈。本合同未批准新增“人工拆销量”入口、估算 Provider 或持久结构。

合格聚合事实仍可在品种+等级层展示并参与相同粒度的经营判断；SKU 归属缺失不使聚合事实自动失效，也不等于执行结果 UNKNOWN。不得仅因 1:N 就套用 `NEEDS_RECONCILIATION`、执行锁或唯一 RECONCILE；只有相关写操作确实结果未知时，才按执行链既有规则收口。

若与累计30覆盖范围和截至时点一致的合格订单证据及真实映射证明 A 14、B 16，就能确定该时点的 SKU 事实，合计仍是30，不与旧聚合30再相加。若已有更新时点的累计32，这份只覆盖此前30的订单证据不能让当前总量回退为30，也不能自行解释后来2的SKU归属；当前投影须继续核对实际证据的覆盖与时点。原观察与人工决定保留各自来源；保留不可变原证据不禁止依据新合格证据修正派生解释。

## 7. Platform Exposure：销售暴露，不是实物 reservation

平台“目标库存/可购数量”在 PRA 中解释为 **Sales Exposure**：PRA 愿意向该平台市场暴露的可购买额度。

它不是：

- 实物库存余额；
- 订单 reservation；
- 平台硬分仓库存；
- 已经形成的销售承诺。

因此：

- 单个平台 Exposure 可以高于当前实物供给；
- 多个平台 Exposure 之和也可以高于实物供给；
- Exposure 总和大于供给不能单独证明已经超卖；
- Exposure 增减不能创造供给或撤销已经发生的成交承诺。

短缺风险应结合 Supply、Current Sales Commitment、成交速度、时间、安全缓冲和人工判断，而不是用 `target_inventory <= real_inventory` 一类硬规则替代经营判断。

## 8. PRA 自身 Exposure 调整必须成为 evidence

仅靠平台可购数量变化推导销量存在一个关键风险：PRA 自己也会改变 Exposure。

因此成功的 PRA Exposure 调整必须可审计。以下量均在同一平台/账号、商品范围、单位与观察区间内计算；先确认扫描覆盖、调整归属、非销售变化和平台数量语义满足有效 observation contract。这里定义计算口径，不新增字段或账本。

| 符号 | 含义与符号方向 |
|---|---|
| E0、E1 | 区间起点、终点实际观察到的 Exposure |
| A | 区间内已证明实际生效的 PRA 调整净量；增加为正、减少为负，不用 Intent 的目标量替代 |
| O | 区间内其他已证明的非销售变化净量；同样增加为正、减少为负。只有排除其他变化的条件成立才可取 0 |
| R | 扣除已知非销售调整后的 Exposure 净变化：`R = (E1 - E0) - A - O` |
| Q | 条件合格时的候选销量：`Q = -R = E0 + A + O - E1` |

负的 R 表示调整后的 Exposure 减少，不是负销量。例：90 → 127、已证明 PRA 实际增加 45，且 O=0 的条件成立，则 R=-8、候选 Q=8。净变化为负不能成为拒绝这项合格辅助估算的理由；该估算仍是 QUICK-derived 辅助/fallback，不能冒充 CONFIRMED 直接平台成交事实，也不与直接累计 Provider 相加。

若调整结果 UNKNOWN、只能证明目标 +45、存在无法解释的人工修改或覆盖不完整，就不能套用 A=45/O=0 推算 8。保留未知/待校准，并按实际缺失的证据或未知执行分别处理，不为连续曲线猜测销量。若算出 Q<0，不能直接声称负销量，也不能截为 0 掩盖差异，应检查数量语义和未解释变化。平台能力与具体 observation contract 的验证仍属于 13.7。

## 9. Current Sales Commitment 与 Supply 的经营关系

基础经营压力可以用下式理解：

```text
CARRYOVER_CONFIRMED
+ current effective Daily Supply
- current platform-trade-day Current Sales Commitment
```

这里：

- Carryover 已经排除了上一周期销售承诺占用；
- Daily Supply 是目标生产日当前最高有效阶段；
- Commitment 表示当前平台交易日累计已形成的销售承诺；
- 安全缓冲、损耗和具体履约风险不偷偷混入这些基础事实，可在经营视图中作为独立风险输入。

该表达是经营语义，不预先决定数据库账本或物理库存实现方式。

## 10. 18:00、19:00、20:00 的跨日经营流程

### 10.1 18:00 — 唯一销售日换日

当前蚂蚁平台切换到新的 `platform_trade_date`，新交易日 Current Sales Commitment 开始建立。

未来 Sales Controller / Agent 需要支持一轮初步跨日商品调整，例如前一交易日为了清库存大幅降价后，在新交易日重新评估价格、Exposure 与上下架状态。

这一项称为 `ROLLOVER_INITIAL_ADJUSTMENT`，目前只写入运营策略要求，不由当前 13.6/13.7 自动销售决策实现。

### 10.2 19:00 — 上一交易日 Daily Sales Closing

19:00 对已经冻结的上一交易日订单页执行一轮独立 Closing Order Scan。

它只负责历史日结，不参与当前交易日 Current Sales Commitment。

### 10.3 20:00 左右 — 当前交易日 planning checkpoint

录入或确认：

- 上一周期 `CARRYOVER_CONFIRMED`；
- 当前交易日对应生产日的 `PRODUCTION_FORECAST`；
- 截至此时的 Current Sales Commitment；

并据此制定/修订当前 active trade day 的正式销售策略。

20:00 是经营计划更新时间，不是业务换日。

<a id="104-当前销量来源与1200接管负责人确认2026-10-07"></a>

### 10.4 当前销量来源与实际接管

2026-10-07负责人确认“明日备货”的累计数据属于本销售日，覆盖前一自然日18:00至本交易日18:00，并曾确认12:00订单接管。2026-10-08凌晨恢复登录后的实机读取发现：目标交易日完整订单已经可读，同时间明日备货却为完整空态；将12:00之前固定判作备货期会误报当前零销量。原12:00裁决保留为历史，不继续用于限制已经合格的目标日订单。午夜前证据不足，此次不能证明平台恰在00:00接管，也不修改18:00 TimePolicy。

当前读取策略：18:00至自然日午夜使用合格的明日备货累计观察；从午夜至18:00尝试目标交易日订单。午夜是开始尝试读取的时点，实际接管必须显式选择任务目标日并稳定回读日期、汇总、完整明细与原生尾标，或满足订单可信空页资格。目标日未开放、加载失败或不完整时保留未知并沿既有恢复处理，不退回备货空态补零。接管采用同销售日、范围、单位及截至时点兼容的新累计值，不将两份累计相加。明日备货读取仍必须核对稳定首页汇总、有效文档明细与原生尾标；合格空态与前后稳定零汇总仅在适用的备货读取窗口内允许可信零。跨读取窗口的批次拒绝；午夜不另开销售日。

## 11. Daily Sales Closing：独立历史日结

`Daily Sales Closing` 回答：

> 刚结束的平台交易日，冻结后的订单历史事实是什么？

它与 Current Sales Commitment 完全分离，不共享一个 Summary 生命周期，也不被普通盘中观察持续改写。

### 11.1 Closing 业务事实

成功 Closing 至少保留：

- 品种；
- 等级；
- `order_qty`；
- `order_transaction_amount`；
- 下单时间 `order_created_at`；
- 页面“第 N 次购买”对应的复购序号 `purchase_sequence`。

必要审计元数据包括：

- 平台；
- 目标 `platform_trade_date`；
- observation batch；
- `observed_at`；
- 日期选择验证；
- 范围完整性；
- 尾部/空页验证；
- 内容 hash。

不要求采集买家 PII 或平台订单 ID。

### 11.2 页面售价不新增第二套事实

当前订单读取链已经使用页面展示单价与 `order_qty` 通过 `Decimal` 精确计算：

```text
order_transaction_amount = page_unit_price × order_qty
```

因此 Closing 展示或研究所需页面售价通过现有事实稳定派生：

```text
page_unit_price = order_transaction_amount / order_qty
```

`order_qty` 为正整数时，该派生值就是当前采集链使用的页面单价。不得再新增独立售价采集/持久化字段制造双来源漂移。

如果未来平台金额语义改变，例如引入无法由页面单价和数量解释的订单级折扣，再重新验证此派生关系。

### 11.3 `purchase_sequence` 是当前明确实现缺口

`order_created_at` 已在现有 Adapter、Importer 和订单事实中持久化。

平台页面可见“第 N 次购买”，但当前 Worker、Importer 和正式订单事实没有持久化 `purchase_sequence`。

现有 `occurrence_no` 只是同一 observation batch 内相同订单指纹真实重复行的多重集合序号，不是买家的第 N 次购买，不能替代 `purchase_sequence` 或推导复购率。

## 12. Closing 失败、重试与维护边界

Closing 是低风险历史采集，失败链固定为：

```text
19:00 Closing attempt #1
    ├─ SUCCESS → write Closing → lock automatic collection for that platform/date
    └─ FAILED  → fault report + one automatic retry

Closing attempt #2
    ├─ SUCCESS → write Closing → lock automatic collection
    └─ FAILED  → Closing S2 + human review → stop automatic retry
```

规则：

- 单纯 Closing 故障最高只到 `S2`，不继续自动升级 S3/S4；
- 第二次失败后停止自动重试并交人工；
- Closing 一旦成功并通过日期、范围、尾部等完整性验证，项目自动链不得再为同一平台/交易日发起 Closing 重扫；
- 后续历史问题或数据修正必须由管理员从维护入口显式发起，并留下原因、操作者和维护记录；
- 管理员维护入口的具体实现由 13.7 最小设计；G2 未规定只能使用重新扫描 generation。

如果同一底层故障同时破坏 Current Sales Commitment 的实时 observation provider，则实时 Observation Health 仍按自己的 S0–S4 规则独立评级；不能因为 Closing 风险低而压低实时风险。

## 13. Observation Health

Observation Health 关注当前经营判断所依赖的实时观察链是否足够新鲜、完整、可校准。

- **S0**：当前 calibration provider 正常；
- **S1**：首次超出 provider expected cadence，进入 stale warning；
- **S2**：主校准连续缺失，但仍存在可信 fallback；风险增加操作需要额外确认；
- **S3**：已无足够可信实时校准，立即请求 Recovery Calibration；已排队或因合法 UI 占用等待时保持 `S3/RECOVERING`；
- **S4**：主动 Recovery Calibration 已确认平台级/链路级失败后立即进入，不额外靠时间等待升级。

关键规则：

- freshness 优先使用 provider expected cadence + capability，不冻结所有平台统一分钟常数；
- 单 SKU 故障不自动升级为平台 S4；
- 排队、人工暂停 Automation、合法 UI lease 占用不等于已确认平台失败；
- S4 表示实时观察链故障，不自动等价于全平台自动下架授权；
- 风险降低动作仍可保留人工执行入口。

风险行为：S2 风险增加动作需额外人工确认；S3 普通风险增加默认阻止，管理员可在正式授权入口显式覆盖；S4 风险增加阻止，风险降低操作仍可由人工经既有链执行。健康级别不授予平台写权限，不豁免写前读取、旧值比较与写后确认。

负责人于 2026-10-04 明确：涨价降低风险，降价增加风险；上架属于风险增加，下架属于风险降低。同一批次包含降价时按风险增加处理。这里按任务绑定的预期旧价格与目标价格判断方向，不用销量推测替代写前旧值比较；目标已被合格当前观察满足的零写结束，仍沿既有收口流程。

## 14. 当前人工 Sales Control Intent

当前人工阶段的 Sales Control Intent 是：

> 有范围、有有效期、有完成条件的 **one-shot business intent**，不是永久 standing policy。

规则：

- 新 Intent 只 supersede 明确涉及的业务维度；
- 新有效 Intent 必须先记录；已有开放 Task 仅影响调度，不能拒绝新的经营决定；产生 correction Task 不等于已经获得执行授权；
- 尚未跨越副作用边界的旧动作可以安全 supersede；
- 已经进入 Queue / RUNNING / RESULT_PENDING / UNKNOWN / RECONCILE 等可能产生副作用的旧动作不得删除或假装取消；必须先完成、回读或 reconcile；
- 外部人工直接修改平台属于正常经营场景；旧 Intent 默认不得自动把平台改回，应失效或进入重新确认；
- 未来 Agent 若需要持续维持某个目标，应使用独立、版本化策略，而不是把人工 Intent 变成无限纠正循环。

Intent 是否需要独立表，由 13.7 先审计现有结构再决定。

## 15. Runtime Task 与执行过程

需要区分至少三种责任：

1. **Business Intent**：当前希望发生什么经营改变；
2. **Runtime Task**：为实现该目标需要执行什么业务动作；
3. **Execution progression**：这次动作已经执行到哪里、是否产生副作用、为什么停住、下一步是什么。

已有 v4/v5、Queue、Worker、Importer、write lock、operation/attempt 和 UNKNOWN → 唯一 RECONCILE 等执行资产仍是重要复用候选。

但组件存在不等于端到端业务动作一定会推进到终态。每个非终态业务动作都必须能回答：当前 owner、当前阶段、阻塞原因、下一步、重启后如何恢复、如何终止。目标 owner 已由 G2 明确，见[目标职责](rebaseline/task13_6_target_responsibility_and_gap_matrix.md)；物理结构由 13.7 先评估复用。

## 16. 人工外部平台修改是一等场景

员工或负责人可能直接在平台 App / 小程序修改：

- 价格；
- Exposure；
- 上下架状态。

PRA 不能假设自己是唯一写入者。

因此：

- 当前平台事实以重新观察为准；
- PRA 历史意图和执行记录保留为审计事实；
- 外部人工修改后，不允许过时 Intent 无条件自动覆盖；
- 真实写继续坚持写前读取、预期旧状态比较、执行、写后回读。

人工 `UPDATE_PRICE` 的创建与授权只要求 Task 和平台投影中存在可比较的原价格，不以价格
观察距今时长作为硬门禁。投影价格即使较旧，也只能用于形成 `expected_old_price`；执行端必须
在写入前重新读取真实页面并比较该原价格，不一致即停止且不写，写入后仍须回读确认。原价格
缺失时不得创建或授权改价。上下架状态、映射、未决写入、权限和其他既有门禁不因此放宽。

## 17. 多平台方向

- Supply 是农场/商品层共享经营事实，不复制成“每个平台各自一份真实库存”；
- Current Sales Commitment 按平台观察，再在日期、范围、单位和去重条件明确时用于全局经营判断；
- Exposure 是平台特定经营状态，不能把平台 Exposure 直接相加当成销量；
- cutoff、订单页 rollover、CurrentTradeDaySalesObservation 等 provider、写动作能力都属于 Platform Capability；
- 当前不建设复杂 Exposure Allocator、跨平台原子事务或分布式消息系统；
- 第二平台正式接入前需要独立跨平台架构 gate。

## 18. Agent 与 Task 14

Task 14 采用两条并行工作线：

### 14-A Integrated Acceptance & Freeze

负责：

- 多品种、多动作；
- 阻塞恢复；
- UNKNOWN / RECONCILE；
- provider rollover；
- 正式授权；
- 版本冻结与运维门禁。

### 14-B Agent Intervention / Ops Agent

首版负责：

- 诊断；
- 运行状态解释；
- Incident / Observation Health 辅助；
- 受控工具调用。

首版不直接成为自动销售 Controller。

两条线可以并行实现，但真实接入前必须经过共同 integration gate。Agent 不得绕过确定性校验、授权、执行、回读和恢复基础设施；确定性 recovery 不能依赖 Agent 在线。

旧 `AgentIntent / Agent Task Adapter` 为历史设计。G2 已给出 Task 14-B 受控只读/风险中性 facade 边界，见[目标职责](rebaseline/task13_6_target_responsibility_and_gap_matrix.md)。

## 19. 与旧 Settlement / Summary 的关系

现有业务语义中的以下内容已被 supersede：

- 20:00 `seller_operation_date` 作为第二销售日界；
- 20:00 `PLATFORM_TRADE_DAY_SETTLEMENT` 作为正常跨日主流程；
- `PROVISIONAL → OBSERVED → RECONCILED → FINAL` 作为正常每日经营日结生命周期；
- successful Closing 后由普通 late-data 自动重开历史日结。

G2 已确认按职责复用以下底层能力，实施时仍须核对当前代码，例如：

- 订单页 READ_ONLY 扫描；
- 日期、范围、尾部和空页验证；
- immutable observation / hash / evidence；
- sales baseline 或其他已有库存扣减设施；
- 管理报告投影；
- 历史维护审计。

不得因为旧代码已经存在，就让新的 Daily Sales Closing 再次承担 Current Sales Commitment 或第二销售日界职责。

## 20. 当前明确不冻结的实现结构

本合同不预先指定：

- Supply 需要几张表；
- Current Sales Commitment 是否持久化还是可重建；
- Sales Control Intent 是否必须新表；
- Dispatch Attempt 是否复用既有 attempt；
- Coordinator 的类名、模块名或表结构；
- Observation Health 是否落表；
- Closing 管理员维护入口的具体 UI/Schema；
- Event bus / message queue；
- 第二平台 Exposure 分配算法。

G1/G2 已通过；这些物理选择由 13.7 依据代码和具体切片做最小复用设计。

## 21. 固定业务情景

### Scenario A：Supply 收敛且不重复扣减

当前新交易日开始后确认上一周期可继续销售剩余 40；当前生产日：

```text
20:00  Forecast = 120
11:00  Harvest Estimate = 115
17:00  Packaged Actual = 113
```

Daily Supply 当前值依次为 120 → 115 → 113，不相加。

若当前交易日 Commitment 为 20，则基础经营压力依次为：

```text
40 + 120 - 20 = 140
40 + 115 - 20 = 135
40 + 113 - 20 = 133
```

上一周期承诺不会再次扣除，因为 `CARRYOVER_CONFIRMED=40` 已经定义为未被旧承诺占用的可继续销售剩余。

### Scenario B：18:00 跨日后订单页仍冻结在旧日

18:30：

```text
platform_trade_date              = D+1
CurrentTradeDaySalesObservation  = D+1 current sales
order_page_visible_trade_date    = D frozen page
```

正确理解：CurrentTradeDaySalesObservation 直接校准 D+1 Current Sales Commitment；冻结订单页 D 等待 19:00 Closing。二者不互相污染。

### Scenario C：19:00 Closing 成功

19:00 Closing Order Scan(D) 完成日期、范围和尾部验证并写入 Closing。

之后普通自动任务不得再次对 `(platform, D)` 发起 Closing 扫描。若管理员以后发现历史问题，只能从维护入口显式处理并留下审计记录。

### Scenario D：19:00 Closing 连续失败

第一次失败 → 故障报告 + 一次自动重试；第二次失败 → Closing S2 + 人工复核，并停止自动重试。

如果同时实时 provider 也失效，Current Sales Commitment 的 Observation Health 独立进入 S3/S4 判断。

### Scenario E：Exposure 调整与成交交错

PRA 将 Exposure 100 → 150，随后平台显示 142。

若同区间的 +50 实际生效、其他非销售变化已排除且 observation contract 合格，则调整后净变化为 `(142-100)-50=-8`，候选销量为 8。否则不能机械把差额当成销量。正负号、证据条件及 UNKNOWN 分支统一按 §8；合格估算仍不升级为直接成交事实。

### Scenario F：新 Intent 替代旧执行

旧目标价格 9.5，新人工决定 10.5。

- 旧动作尚未跨越副作用边界：可以 supersede；
- 旧动作已 QUEUED / RUNNING / UNKNOWN：不能删除，先收口实际结果，再根据最新有效 Intent 判断是否需要纠正。

### Scenario G：S3 Recovery

当前实时 provider 进入 S3：

- Recovery 成功：恢复或重新评级；
- Recovery 已排队或因合法 UI 占用：保持 `S3/RECOVERING`；
- 平台级 Recovery 实际确认失败：立即 S4；
- 不因为普通等待时间直接宣称平台失败。


## 22. 贯穿情景：同一品种等级、两个相邻交易日

以下为解释口径的场景输入，不是已部署功能：D 于 18:00 结束，D+1 开始。18:30 当前实时页面累计 8，订单页仍显示 D；19:00 的成功 Closing 只记录 D。20:00 人工确认未被 D 旧承诺占用的 Carryover=40，D+1 对应生产日 Forecast=120，此时 D+1 Commitment=20，经营参考为 140。随后该生产日 Harvest=115、Packaged=113，若 Commitment 仍为 20，则分别为 135、133；若 Commitment 变为 35，则最后为 118。20:00 不再次换日。

上述数值不自动更新实物库存，也不把历史 Closing 再扣一遍。若实时 Provider 在同一范围内由聚合累计 20 接管为订单累计 23，当前值为 23，不是 43；若粒度不兼容，应保留不可分配/缺失状态。真实库存何时扣减须由唯一 physical/accounting 事件契约负责，见架构 IG-05。

## 23. Operational Authority 与经营连续性

本节冻结经营对象的权威、身份和 blocker 边界。它是后续实现合同，不因文档合入而切换真实 Runtime authority。

### 23.1 Authority Matrix

| 对象 | 本轮合同接受时的 current authority | 目标 authority / 允许写入口 | 运行期读取、版本与历史边界 | 默认最大 blocker 作用域 |
|---|---|---|---|---|
| Product Master / internal SKU | `products.xlsx`；库存字段不再具有实物库存权威 | 13.7-2B 经显式 cutover 后为 Runtime DB；只允许版本化的管理 Service、受控 bootstrap/import 写入 | 全部正式 Runtime consumers 在 cutover gate 后统一读同一 DB snapshot/version；工作簿退为受控离线例外，不作隐式 fallback | 单 SKU 全动作；只有已证明的 Runtime 根本故障才可按 GQB-3 扩大 |
| Platform Product Mapping | `platform_mappings.xlsx` 的编译结果 | 13.7-2B 经显式 cutover 后为 Runtime DB；只允许版本化管理 Service 或受控 import 写入 | 绑定 `platform_name + account_id + platform_product_identity + internal_sku`、status、半开有效期与 mapping snapshot digest；旧工作簿和 ShadowBot JSON 不作 fallback | 对应 platform/account 的具体 identity、候选 SKU 与 action；不得默认传播至整个平台或其他账号 |
| Price Rules | `price_rules.xlsx` | 本阶段继续由既有 Web/受控文件入口写工作簿；不随 Product/Mapping 迁库 | 每次评估/生成 Task 绑定规范化规则集 digest、加载时间与来源；既有 Task 保留当时 digest，不被后改规则静默重解释 | 依赖该规则的 Task/SKU/action；单条规则损坏不是 Global Queue Blocker |
| Listing Rules | `listing_rules.xlsx` | 本阶段继续由既有 Web/受控文件入口写工作簿；不随 Product/Mapping 迁库 | 与 Price Rules 相同；未来若迁 DB，必须另做 shadow compare 与 explicit cutover | 依赖该规则的 Task/SKU/action；不机械阻断人工风险降低动作 |
| Physical Inventory | 既有 Runtime DB inventory ledger | 仅既有 Inventory Application / ledger 事务入口 | Product Master 不保存或复制 current balance；新增 SKU 的缺失余额表示 `NOT_INITIALIZED`，初始化和入库是独立、有 actor/source/idempotency 的库存事实 | 只阻断实际依赖实物库存的动作；不得无关阻断 UPDATE_PRICE |
| Platform Observation | Runtime 中 immutable evidence；current projection 只是其派生当前视图 | READ_ONLY Adapter → Importer 写 immutable evidence；selector/qualification 只能派生，不改写原证据 | 每项 current fact 必须保留 provider、时间、scope、identity、mapping/capability version 与 source refs/digests；更新事实替换 current，不删除历史 | 缺失只阻断受影响 identity/action；platform/account 级 blindness 满足 GQB-2 时才可扩大 |
| Human one-shot Decision | 最新有效、具 scope/TTL/完成条件的 Intent/Task 决定记录 | Human / Operations Web 先记录决定；final platform authorization 是后续独立动作 | 决定不是平台事实；外部变化或合格新观察可使旧决定 completed/stale/terminal，历史仍保留 | Task 或 SKU+action；已跨副作用边界时只保留收口所需最小锁 |
| ShadowBot identity mapping JSON | 当前 Executor 的本地定位配置 | Product/Mapping cutover 后必须由 Runtime authority generation 生成/同步为 derived execution locator；部署流程只可补充 UI-only 定位字段 | artifact 必须绑定 authority/mapping generation、identity 与自身 digest；不得独立维护业务映射、成为 Product/Mapping authority 或提供 fallback | 单目标 identity；只有系统性无法确认账号/目标或防止重复副作用时才可按 GQB-4 扩大 |

Product/Mapping cutover 顺序固定为：`backup → additive schema → import → shadow compare → 枚举全部正式 Runtime consumers → explicit authority switch → 全部正式 consumers 同 gate 切读 → old source 退为受控例外`。正式 consumers 指任何参与正常经营的 Product/Mapping 读取路径；当前已知类别包括 Web/Manual Task、Authorization、Automation/Product Observation、Order mapping、Task generation，以及 Queue/Executor/Importer、Emergency、Workflow、business-rule evaluation 中实际依赖这些事实的部分。2B 开工必须逐项把 direct reader 标为 `CUTOVER`，或标为不参与正常运行的 `OFFLINE/IMPORT/EXPORT/DIAGNOSTIC EXCEPTION`；切换后正式路径不得依赖 `PRA_PRODUCTS_WORKBOOK`、`PRA_PLATFORM_MAPPINGS_WORKBOOK` 或其它旧工作簿入口，也不得隐式 fallback。

回滚只能把全部正式 consumers 恢复到一个已验证 authority；旧工作簿仅可用于显式 import/export、离线诊断、历史归档或 rollback 工具。cutover 后一旦发生新的 authoritative master-data mutation，或出现依赖新 mapping generation 的平台副作用，就跨过静默回退边界：不得把旧工作簿重新宣告为 current authority；必须采用 forward correction，或由负责人从显式维护/re-cutover 流程处理。历史 observation、Task、Review、continuation、UNKNOWN、receipt 和 inventory ledger 不删除。

新增 Product Master 行不自动创建 `0` 库存。`0` 只能来自明确完成的库存初始化事实；尚无该事实时读模型显示 `NOT_INITIALIZED`，不能把缺行解释成 0，也不能由 Product 管理 Service 代写库存账本。停售只改变商品可销售状态，不抹除库存、mapping 或历史执行证据。

Price/Listing Rules 在 13.7-2B/2C/2D 期间继续保持工作簿 authority。规范化规则集 digest 必须覆盖会影响结果的有效行、优先级和字段；source path 只作定位，不能代替 digest。若未来迁入 DB，另行执行版本化导入、shadow compare、显式切换与整体读入口切换，不与 Product/Mapping cutover 隐式捆绑。

### 23.2 Account 与平台商品身份

`configured/target account_id` 是经营目标账号的稳定、非机密、显式标识，由负责人/受控部署配置在 Product/Mapping cutover 前赋值；不得从 `platform_name`、窗口标题、`execution_profile`、登录显示文本或 applet URI 推断。当前单账号实现尚无该字段，不得用 platform 名伪造，也不得把“当前只有一个账号”当作实际会话证明。

`active session/account binding evidence` 是 Adapter/Executor/受控部署登录链对当前平台会话属于哪个账号的可验证证明，与 target account 配置是两个对象。真实写发布前两者必须匹配；authorization/execution identity evidence 必须绑定 `platform_name + target account_id + internal_sku + platform_product_identity + authority/mapping generation + locator artifact digest + session binding ref/digest`。公共 evidence 只保留非敏感 ref/digest 与判定，不记录凭据、完整登录材料或敏感账号数据。无法证明 session binding 或发现 mismatch 时，按 GQB-4 阻止受影响 platform/account 的全部新写（包括可能写错目标的 SET_OFFLINE），但保留安全的 READ_ONLY identity calibration/diagnostics，且不得冻结无关账号。

Mapping 的当前唯一性按 `(platform_name, account_id, platform_product_identity_digest, effective interval)` 判断；同一时点一个平台商品 identity 最多 VERIFIED 到一个 `internal_sku`，一个 SKU 可以对应多个不同平台商品。有效期采用 `[effective_from, effective_to)`；`VERIFIED` 指向唯一 SKU，`UNMAPPED` 不指向 SKU，`AMBIGUOUS` 只保存候选集合且不得授权写，`DISABLED` 不参与当前解析。

`platform_product_identity` 是 adapter 定义、版本化并规范化的 canonical JSON，至少含 `schema_version`、`identity_type` 与 `components`；有稳定平台商品 ID 时优先使用，当前蚂蚁页面无稳定 ID 时允许使用规范化商品名+等级。页面 `online/waiting` 是位置/状态，不进入商品身份；selector、坐标、窗口标题、applet URI 和凭据不得进入公共 identity。canonical JSON 的 SHA-256 是 `platform_product_identity_digest`，原始显示文本可作为 evidence 保存但不参与隐式 fallback。

### 23.3 Qualified Observation 公共合同

Qualification 只回答“这份当前观察在什么范围和时点是否足以作为经营事实”，不直接决定 blocker。同一结构化结果必须分开表达两组维度：

**Operating fact qualification** 至少包含：

- contract/provider/capability version，`operating_fact_qualified` 与结构化 fact quality reason codes；
- `platform_name`、`account_id`、覆盖 scope/pages/end marker，以及逐项 platform identity digest、mapping status/internal SKU；
- observed/completed/evaluated time、expected cadence 或 max age、`fresh_until`，明确 future/stale 判定；
- automation run/attempt、observation batch、source snapshot、manifest/result/immutable evidence、mapping snapshot 的 refs/digests；
- 内容完整性、scope、identity、freshness 与 source-integrity 各维度结果。负面结果同样保留具体失败维度，不压成一个自由文本原因。

**Evidence delivery / archive health** 单独包含 ACK、archive、通知或后续证据保管状态及结构化 health codes。Importer 已接受的 immutable observation 若在 identity、scope、completeness、time、content/source digest 上仍可验证，后续 ACK/archive 局部失败不得仅凭自身把 `operating_fact_qualified` 改为 false，也不得单独触发 GQB-2；它可以形成局部 incident/health degradation。只有交付/归档故障实际使 observation identity、内容摘要、来源绑定或不可变证据本身无法验证时，Operating fact 才 fail closed。

同一 job/run/经营范围可以存在历史 FAILED、SUPERSEDED、retry 或 Recovery batch。Selector 必须依据正式 run/attempt、scope、terminal completion、时间和 identity 选出唯一 current qualified candidate；首次失败后合法 retry 成功可以成为 current fact。只有多份候选同时满足 current 资格且无法唯一选择时才以 ambiguous/unqualified fail closed；不得把多个 batch 相加、拼接或静默合并成一个事实。

Qualification 不修改 immutable observation，也不把成功 READ_ONLY 解释为历史写入结果。Authorization 对新写、Coordinator 对 continuation/UNKNOWN、Observation Health 对 provider/account health，分别消费同一 qualification 输出并按动作风险决定最小 blocker；Review 继续使用既有 action-scoped 语义，不新增平行状态机或全局 blocker 服务。

### 23.4 UNKNOWN 的当前经营责任

UNKNOWN 必须先走既有唯一 RECONCILE。若仍无法证明历史副作用，在同时满足以下条件时，Coordinator 可自动结束旧 one-shot business responsibility：原 execution 已有可证明 stopped boundary；无 `STARTING/RUNNING` attempt、submit 或其他活动写责任；合格观察严格晚于 stopped boundary；platform/account/SKU/platform identity 唯一匹配；来源、完整性、freshness 与 mapping contract 均合格。

自动收口只改变旧 one-shot 的当前责任/写入资格，不改写 historical side-effect：

```text
Historical execution side-effect = UNKNOWN
Old one-shot business responsibility = CLOSED
Current platform fact = latest qualified observation
Current write eligibility = RELEASED
```

`current != old target` 时旧决定以 `STALE` 终止，不重试旧写；`current == old target` 时可以记为当前目标已满足，但不得反推历史 click 因果。后续写必须根据当前事实创建新决定并正常授权。只有 RECONCILE 和后续 qualified READ_ONLY 都不能提供可信当前事实时，才保留人工复核 fallback。

### 23.5 最小 blocker 与 Global Queue Blocker 白名单

任何 blocker 必须从 `Task → SKU+Action → SKU All Writes → Platform/Account Write Queue → Cross-platform System` 逐级证明；能够用较小范围避免事故时不得升级。单 SKU UNKNOWN/Review/mapping 问题、历史 pending、`OLD_PRICE_CHANGED`、submit 前失败、单次 READ_ONLY/continuation/Worker request 失败或历史审计未收口，默认不构成 Global Queue Blocker。

只有以下白名单可暂停受影响 platform/account 的整个销售写队列：

- **GQB-1 Platform-level Critical Business Risk**：已证明存在无法缩小到具体 SKU 的账号级严重经营风险；
- **GQB-2 Observation Blindness**：账号级关键当前事实无法由主 Provider 或可信 fallback 获得，继续风险增加写会失去可靠事实基础；
- **GQB-3 Critical Control Plane Failure**：Runtime、Authorization、Coordinator、Queue/Importer 无法可靠持久化、恢复或确认执行责任；
- **GQB-4 Side-effect / Identity Integrity Failure**：无法确认 target account 与 active session、正确商品、authority/mapping generation、locator artifact、授权/manifest/request/checksum 身份或唯一副作用边界。

Global blocker 默认只阻止新的风险增加型写，不得机械关闭 READ_ONLY Observation、Recovery Calibration、唯一 RECONCILE、Health/diagnostics、必要人工核验或已证明安全的恢复操作。GQB-2 下，身份和目标范围仍可证明的人工风险降低写可以经额外确认沿既有授权链执行；GQB-4 的账号/商品 identity 无法证明时，任何可能写错目标的平台写（包括 SET_OFFLINE）都必须停止，仅保留不增加副作用风险的 identity calibration/diagnostics。一个 platform/account 的 blocker 默认不得传播到其他平台；只有共享的 GQB-3/GQB-4 且无法隔离时才可升级 cross-platform。

运行期 blocker 必须保存 category、evidence refs、精确受影响范围、被阻止与仍允许的 operations、owner、自动释放条件和人工恢复路径。新增 GQB-5 或扩大到无共享风险的 SKU/action/READ_ONLY 前，开发者必须停止实现并按开发流程提交 Global Queue Blocker Proposal，未经 Owner/Reviewer 明确接受不得施工。
