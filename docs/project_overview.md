# PRA 产品定位与路线图

角色：Canonical / Project Charter and Roadmap。阶段状态只在[当前状态](project_current_status.md)维护。

## 产品目标

PRA 为鲜切花预测性销售提供持续观察、人工经营决策、可靠执行和恢复闭环。产品成功意味着管理者能够理解经营事实的时间、来源、粒度和不确定性，提出明确决定，并知道操作结果、异常责任和下一步。

当前 Controller 是通过 Operations Web 工作的人类。未来销售 Agent 替换决策来源，继续经过相同业务校验、授权和执行基础设施。自动销售 Agent 缺席不构成当前缺陷；不提前建设复杂策略系统。

业务定义集中在[业务合同](business_contract.md)；[当前实现](rebaseline/task13_6_current_implementation_map.md)与[目标职责](rebaseline/task13_6_target_responsibility_and_gap_matrix.md)分别维护，不能把目标图当成当前部署图。

## 路线与出口

| 阶段 | 交付能力与出口 |
|---|---|
| Task 13.5 | STOPPED / SUPERSEDED；保留成熟执行资产及历史证据，不继续 7G |
| Task 13.6 | G1 业务基线、G2 架构交接、13.6-3 正式入口与 AGENTS、独立 cold-start、负责人最终确认；Overall PASS 后才进入 13.7 |
| Task 13.7 | 人工销售控制闭环。先做 1 SKU 一次 UPDATE_PRICE 的正常/恢复旅程，再按证据扩展；细化范围见目标职责，不以此表批准新 Schema |
| Task 14-A | Integrated Acceptance & Freeze：多品种多动作、授权、阻塞/重启、UNKNOWN/RECONCILE、Provider rollover、发布与版本冻结 |
| Task 14-B | Agent Intervention / Ops Agent：先诊断、状态解释和受控风险中性工具；不做自动销售 Controller，不承担确定性恢复 owner |

14-A/14-B 可在接口稳定后并行，真实接入仍需相应验收和授权。第二平台接入前完成组合层设计与隔离验收；当前不实现复杂 Exposure Allocator，不因多平台自动引入分布式架构。

## 当前项目要求与交付清单

2026-10-09 整理。目标是交付管理者能日常使用的整个 PRA。当前F1/F2负责用UIA替代原影刀业务采集方案，并补齐原方案缺失的18:00～00:00销量观察，再接入现有经营与跨日流程。以下清单索引既有要求，不新建一套业务合同；实现进度与缺口只在[当前状态](project_current_status.md#本会话总目标与施工位置)维护。

使用要求时，先看负责人本会话的最新明确裁决，再看[产品边界](owner_product_boundary.md)和[业务合同](business_contract.md)。历史计划、测试参数、已存在的代码和一次局部验收不能覆盖当前要求。开发者负责主动查清这些材料、处理普通接线选择并推进；已明确的要求不再逐项向负责人提问。

| 必须交付的业务能力 | 接入现有项目的方式 | 完成时需要说明的结果 |
| --- | --- | --- |
| 管理者能看经营情况并完成操作 | 正式入口为微信小程序与 PRA 后端 API；过渡 Web 继续保持可用及适用权限保护，替代完成后再退役 | 能看数据、录供给与结余、决定价格/可售量/上下架、授权、查看结果和历史；异常时能知道下一步。见[产品边界第1、3节](owner_product_boundary.md) |
| 当前销售日真实销量 | F1通过UIA替代原影刀采集：18:00～00:00补明日备货累计，午夜后读目标日今日供应；进入同一Importer、当前事实选择与经营页面。订单管理只用于跨日结算 | 明确请求与实际选中日期、范围、单位、完整性及观察时间；来源替换不相加。聚合可信不等于SKU归属可信，失败不补零；正式后台持续采集与消费者接线须验证。见[业务合同第6、10节](business_contract.md#6-current-sales-commitment盘中当前销售承诺) |
| 日内持续观察与失效处理 | Light Scan通过UIA交叉批量读取今日供应销售数量和上架中直接价格/可售量/状态，不逐商品扫描、不靠金额计算验价；两种Reader与累计读取、Full Scan复用 | 小扫描默认10分钟、完整扫描每小时 `HH:10`；两页按商品身份关联，分别验证范围和时间，变化时稳定回读，缺失不补值。Full Scan保留上架中/待上架完整范围，旧小时订单职责归入Closing。见[双列表读取规则](business_contract.md#62-light-scan-与-quick-derived)、[UIA替代范围](plans/task13_7_f1_current_operating_sales_state.md#264-原影刀职责的uia替代范围)和[健康规则](business_contract.md#13-observation-health) |
| 供给、结余与经营参考 | F2 消费同一份 F1 当前销量；复用 Supply/Carryover 服务和录入入口 | 预测、采收估计、包装实数按最高有效阶段覆盖；确认结余独立。经营参考为结余加有效供给减当前承诺，不重复扣上一日销量、不改实物库存。见[业务合同第4、5、9节](business_contract.md#4-supply生产供给逐步收敛) |
| 人工经营决定与授权 | 复用 Manual preview/create、Task/history 与 Execution Authorization；后台只推进已有持久最终授权 | 支持改价、可售量与上下架；新有效决定先保存，旧决定按副作用边界替代或等待收口。可售量是销售暴露，可高于实物供给；员工直接改平台是正常场景。见[业务合同第7、14、16节](business_contract.md#7-platform-exposure销售暴露不是实物-reservation) |
| 可靠执行、回读和恢复 | 复用持久交接、Coordinator、Queue、Worker、Importer、Watchdog 和既有唯一 RECONCILE | 授权后页面关闭或重启不丢责任、不重复写；写前读与旧值比较、执行、写后回读。结果未知不猜测重写；自动恢复不足时沿既有人工兜底。每个未结束动作都有负责人、触发和收尾方式。见[业务合同第15、23节](business_contract.md#15-runtime-task-与执行过程) |
| 跨日与历史日结 | 销售日18:00至次日18:00；19:00由 Closing 独立读已结束销售日订单；20:00只更新经营计划 | 午夜不换销售日。日结保留数量、金额、下单时间、复购序号及完整范围证据；失败只自动重试一次，两次失败交人工，成功后锁定自动重扫，历史维护须显式发起。见[业务合同第10至12节](business_contract.md#10-180019002000-的跨日经营流程) |
| 唯一事实来源与统一运行 | 复用 Runtime 主数据、映射、实物库存账本；F3 同步切换正式消费者并完成 S3 旧链退役 | 当前经营页面、授权/恢复及供给参考使用一致的新事实；旧 Summary 不再同时扣减、生成计划或充当当前销量。保留历史和回滚证据，不能用切页面掩盖双重记账。见[目标职责的切换规则](rebaseline/task13_6_target_responsibility_and_gap_matrix.md#5-authority-cutover-与回滚) |
| 整体使用验收与可维护交付 | 按14-A验证组合旅程、异常恢复、版本冻结与运维门禁；14-B按既有接口提供诊断和受控工具 | 分开报告代码、隔离回放、实机、后台运行与部署证据；局部测试不能代替项目完成。自动销售 Agent 不作为当前完成条件；运维助手不接管确定性恢复。见[业务合同第18节](business_contract.md#18-agent-与-task-14) |

原13.5计划中的每小时订单扫描、20:00日结和 Settlement 后置业务链不因此恢复。最新合同已将订单限定为历史 Closing、18:00限定为唯一销售日界；旧材料只按仍有效的具体能力复用。

## 开发策略

以完整业务旅程决定组件职责，用同一经营案例贯穿文档与验收。先复用既有能力，未证明必要不新增持久结构。历史方案可依新事实修订，已撤回意见不再作为缺陷输入；按[工作指令](../AGENTS.md)显式报告边界冲突。

Farm Assistant、农资库存、IoT 和员工任务管理是外部协作背景；不把其状态机、Schema 或自然语言主界面直接移植为 PRA 当前需求。
