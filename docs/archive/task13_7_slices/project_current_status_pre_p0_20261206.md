# PRA 当前阶段与验证状态

角色：Current Status；项目进度与验证状态的唯一维护页。更新于 2026-11-25。

## 11 月 25 日正式运行状态

05:14 完成 F3 正式库切换。库存、任务及历史记录已逐项核对。当前销量、供给、历史日结和质量页面使用同一套运行数据。发布代码为 `d8ce51be7a271f34424e1fe0ccf932e8dad75898`，实施分支为 `codex/f3-cutover-20261125`。Windows 登录后启动只读采集宿主和本机管理页面。旧采集、旧结算和旧计划作业已退出，原复核超时维护继续运行。

负责人确定按销售日的合格详细订单扣实物库存。11 月 26 日为首个纳入账本的销售日，北京时间当天 19:00 到达日结时间。正式切换和网页已实际回读，真实跨日来源的合并回放、订单修订和受控执行回读见 [F3 实施及验收记录](plans/task13_7_f3_authority_cutover_retirement.md#9-11-月-25-日实施及验收记录)。首次正式订单入账的现场结果须取自届时的日结与流水。

## 本会话总目标与施工位置

总目标是完成整个PRA，供家庭农场管理者查看事实、录入供给和结余、作出并授权经营决定、可靠执行和恢复、查询历史；当前F1/F2的UIA替代只是其中一段施工。正式管理入口为PRA自己的微信小程序与后端API，供应商小程序是采集来源，不能代替正式客户端。

下文保留 F2 工作区在 11 月 22 日及以前的实施记录，其中的待办反映各记录当时的状态。

### F1/F2 跨日验收记录（2026-11-22）

11月20日跨日连续实机启动失败。副本准备误关销量作业，17:54今日供应未取得有效来源，18:00明日备货加载失败。18:10重新启动才取得新日累计，随后轻扫遇到残留商品筛选而退出。人工清空后单轮Full通过，18:15按负责人要求停止。10月27日自然日结和28日午夜接管的分项结论继续有效。

现有F1/F2宿主使用 `python -m scripts.run_f1_f2_crossday` 准备验收副本，核对销量、商品和日结作业，再以原宿主执行。筛选清理、作业去重和新版员工登录有定向验证，人工验证码后同轮续采仍待实机。

11月20日晚实际使用 Windows 计划任务试跑。订单页选20日却回到18日，使用小程序菜单“重新进入”后恢复20日；修正后的后台在20:37:49自动重试成功，唯一锁定20日日结，新进程核对了订单来源哈希。试跑也实际触发过窗口失焦停止和明日备货连续两轮加载错误停止。修正普通“加载中”的等待后，最终冻结版本在21:08:20与21:18:24于同一进程接受两份21日累计，21:10商品全扫成功。晚间轻扫保留商品结果，旧日“今日供应”未被纳入新日销量。

11月21日至22日的 F1/F2 跨日实机已收尾。负责人确认 17:45 启动时桌面尚未激活，17:52 的失焦由手动点击引起。17:54 通过新的计划任务外部续启同一冻结版本，随后依次完成 18:00 换销售日、19:00 自然日结和 00:00 非零销量接管。

11月22日 00:00 至 11:50 的 72 个十分钟时点各有一份合格的今日供应累计，12 次每小时商品全扫及其子任务均成功。12:00 宿主按时停止并正常退出。停止后由独立进程回读，截止时选中 11:50 的来源，16:14 仍选中同一笔并标记为已过期；21 日日结的订单数、数量、金额及来源哈希与唯一锁定记录一致。逐轮记录保存在本机验收目录的 `noon-readback-20261122.json`。本轮通过范围为该次跨日采集、到点停止与持久化回读。

| 交付部分 | 已有实现与有效证据 | 当前实际缺口 |
| --- | --- | --- |
| 授权、执行、回读与恢复基线 | 保存记录中已有已合并基线及一次真实改价、独立回读、持久收口证据；后续局部恢复简化有本地实现 | 新采集事实接入后的直接经营衔接仍需完成；未部署的本地变更不能当生产能力，不重开无关旧验收 |
| UIA读取与数据导入 | 商品“暂无商品”空态已按影刀原流程补齐，16项定向证据保留。10月27日23:05:56～23:06:14修复版单轮Full实机PASS：上架0条合格空态、待上架14条完整来源，既有导入/归档ACK及三个VERIFIED SKU新来源消费者通过；只进商品一次、END/HOME各一次、滚轮0，见[F1第26.31节](plans/task13_7_f1_current_operating_sales_state.md#2631-修复版商品大扫描单轮实机通过2026-10-27) | 原19:10失败、26日断网误接纳事实仍保留；本次Full通过不代表跨日或长期稳定，也不替代网络恢复/持续断网停止证明。商品空态不扩成销量或库存清零，未重复日结/累计/清零/接管/映射或恢复跨日窗口 |
| 午夜接管与明日备货清零 | 清零沿用10月11日实读、非零接管沿用14日1扎证据。修复版在28日00:00:03原Light自然读取今日供应并唯一保存，与27日23:50明日备货来源同属28日、同覆盖起点；截止时消费者选中最新来源，通过，见F1第26.32节 | 清零与接管不再列为待办；本轮前后均0，不能独立证明非零算术连续，旧1扎证据保留。未追加清零或映射读取，不因历史局部失败重开这些项目 |
| 独立后台与运行生命周期 | 本次27日23:50～28日00:10有界续跑PASS：1 current+1自然Light，相隔600.74907秒；00:10:03正常STOPPED、04秒新进程报告冻结，全部进程退出/作业禁用/监测删除，见[F1第26.32节](plans/task13_7_f1_current_operating_sales_state.md#2632-原频率无人值守午夜续跑通过2026-10-28)。原52分钟、19:10失败及23:05 Full通过均保留 | 本次20分钟窗口不改写原18:55窗口FAILED，也不是全天长期、主动断网或待机恢复证明。复用Full归档不保证价格/库存全程FRESH；本次已收尾，不自动续跑或重复日结/清零/映射 |
| 历史日结 | 10月27日19:00:02现有tick自然AUTO attempt1，19:00:10完成目标27日完整读取、导入和唯一锁定；收尾新进程qualified_batch及历史订单消费者回读通过，数量/金额/来源哈希与锁定一致，见F1第26.29节。修复后的自然完整组合本次已有证据 | 本次日结通过不等于跨日窗口通过；10月12日原两次失败及复核不改写，不补第三次AUTO。当前累计归10月28日，与历史日结分开消费 |
| 正式商品与切换候选 | 三项VERIFIED、原九项禁用裁决及新增五项独立规格DISABLED/无SKU已核定；候选导入、历史保留、激活和回退演练通过 | 五项核定不再是阻碍；范围外新SKU启用不是本次前置条件。生产仍未激活候选。见F1第26.16节 |
| 供给、结余与经营参考 | 11月19日实机取得目标20日从18:00开始的合格非零累计。后续在独立回放库复用这份已验证原始哈希的销量与同一份正式商品映射，按已保存的10月12日隔离激活演练时间重建前置状态。正式 F1 导入和查询确认艾莎 B 的 SKU 归属，F2 认证页面读到同一销量来源并逐阶段算出经营参考。重复执行不重复导入，新进程回读一致，Task、operation、库存余额及交易不变 | SKU 归属和 F2 计算为内部资格，复用已合格的真实采集证据即可。11月19日实机副本的22:34晚激活拒绝记录原样保留，回放证明仅覆盖本轮有销量数据的艾莎 B 和所列 F2 路径，生产激活仍属 F3。原始实机及回放证据保存在本机Git外 |
| 统一运行、生产迁移与旧链退役 | 受控v18→v20候选准备和回退已演练，源库及旧历史保留 | 真实旧采集owner退役、新旧事实/记账统一、正式运行库迁移和启用未实施，生产操作须使用相应有效授权；候选不可直接覆盖生产 |
| PRA正式客户端与API | 此工作分支已有Operations Web及mobile Review入口；已有定向记录未定位到PRA自己的小程序实现，未核验其他分支或部署 | 明确正式客户端/API实施入口并接通查询、录入、授权、进度、恢复与历史；不能把供应商小程序登录成功当正式客户端完成 |
| 整体使用验收与交付 | 分项证据保留，整个PRA尚未交付完成 | 经营组合与异常恢复、版本冻结和可维护交付仍需完成；不因当前F1/F2局部通过宣布项目完成 |

### 当前推进顺序与停止条件

1. 继续以已实机原影刀流程为基线，只补实际业务缺口。导航、END/HOME、Light/Full单轮读取及原频率52分钟持续窗口已完成实现、离线链和相应实机，原调度、持久来源复用、Importer和失败边界继续复用；不重复开工或为凑时长追加测试。本次全部进程已收尾，剩余实机须对应实际待机恢复、自然日结等明确缺口及有效范围，遇平台限制停止输入，不循环URI重开或登录重试。操作成本与平台可用性是交付条件，授权、幂等、不造数及写前后核对保留，不恢复日内订单或旧记账链；继续第2项独立工作。
2. 同时推进不依赖微信现场的供给消费者、正式客户端/API和统一切换准备；优先复用已有服务、授权和持久交接，先找现有入口，不把未查明的代码位置当外部阻碍。
3. 剩余实机仅证明上表仍缺的组合和运行边界，复用已有清零、接管、映射、定时及历史订单证据；范围外验证按既有预算和授权规则办理。
4. 完成可审查的迁移、旧链退役与回退方案后，按有效生产授权实施切换；随后完成正式经营旅程和整体交付，不能把准备副本或局部测试当部署结果。

开发者在每个新动作前须对应上表的一项真实缺口，列明可复用证据及本动作新增的证明；仅更新发生实质变化的行。新的局部失败只影响其实际涉及的结论，已验证事实除非出现对应的新反证不重新开工。当前推进owner为本会话开发者，平台读取受限时继续上述离线工作，不把项目推进和历史证据核对退回负责人。

## 已保存的阶段记录（按记录当时状态）

**2026-10-14午夜自然接管和副本持久化通过；清零沿用10月11日已验证结论，当前采集受微信风控阻碍。** 10月13日晚新副本明日备货完整1扎，00:00自然Light于00:00:05开始、00:00:53成功，今日供应显式接管10月14日、起点仍为10月13日18:00，相同完整明细及顶部均1扎。唯一来源保存及新进程CONFIRMED/FRESH查询仍1扎、不重复相加；宿主00:05:04按截止正常STOPPED。明日备货清零已于10月11日00:00:33稳定实读，旧证据哈希复核未变，不再列为待验；本次00:05追加读取失败不撤销既有清零结论。原生窗口不可用和负责人报告微信风控是采集可用性阻碍，重复读取/切页方式须调整。采集进程均退出，不再UIA读取、URI重开或登录重试；源候选/输入/直接源码、旧历史和Task/operation/库存/发送尝试未变，生产未切换。真实待机恢复、新19:00日结及完整销售日SKU历史资格仍未完成。见[F1第26.21节](plans/task13_7_f1_current_operating_sales_state.md#2621-午夜接管实机与微信风控阻碍2026-10-14)。

**2026-10-12直接整改最新结果：退款读取/保留、明日备货入口和绝对截止保护已实现，定向及真实来源副本链通过。** 零退款保存在同一不可变、哈希绑定的来源并展示，正数量库存/订单表门禁未放宽、没有Schema迁移；晚间汇总选择与可见按钮校验仍拒绝真实歧义；--stop-at约束宿主、领取及原生父子进程。四个已有文件22个不同定向用例最终通过（pytest46.33秒），首次6项失败及辅助脚本错误保留。44.447秒只读原生采集取得新日空备货及完整旧日9条成交/2条退款，数量与冻结快照、金额与顶部一致；保存来源在新候选副本走既有导入、日结锁定、退款展示、幂等和新Repository回读通过。补齐子进程截止后的最终版本仅模拟恢复，真实待机退出和新19:00窗口未重验；旧19:00失败、原复核和停止失败未改写。生产及源候选不变，没有真实商品写/通知/部署/推送，完整销售日SKU历史资格仍未取得。见[F1第26.20节](plans/task13_7_f1_current_operating_sales_state.md#2620-退款晚间入口与截止保护直接修复2026-10-12)。

**2026-10-12今日供应快照补充：负责人确认18:00～00:00前保持刚结束日18:00快照，可用于实机验收。** 已复用保存的18:55/19:00两份原生来源：均选择10月12日，3条商品明细合计及顶部均11扎，业务字段一致、尾标合格，未新增实机读取或修改Runtime。它为10月12日冻结销量提供核对依据；10月13日仍从18:00读明日备货。旧Light拒绝把上一日今日供应导入新日的PARTIAL符合此页面事实，不能当快照读取失败。完整日结订单、退款和金额仍未通过，导航及截止保护仍需整改；没有业务源码修复或生产切换。详见[F1第26.19节](plans/task13_7_f1_current_operating_sales_state.md#2619-午夜前今日供应冻结快照确认与已有实机证据复用2026-10-12)。

**2026-10-12 19:00实机最新结果：自然触发通过，日结业务及19:10退出验证失败。** 副本18:55启动，19:00:02自然创建当日日结AUTO attempt1；两次历史订单读取均失败，没有第三次AUTO、导入来源或锁定版本，既有复核PENDING。诊断确认两张已退款卡片数量和金额均为0，现有正数量读取/持久合同拒绝；完整明细与顶部一致性尚未证明，不能判断平台算错。晚间累计另有明日备货入口导航失败。Full实机3行上架/11行待上架、14项观察ACCEPTED（3 VERIFIED/11 DISABLED）。电脑19:07进入待机，停信号19:13才发出，宿主22:21恢复后退出；留下过期RUNNING及SCHEDULED历史，真实进程均已停止、副本仅冻结证据、停止信号已清除、唤醒已PAUSED。源文件和代码、旧历史、Task/operation/库存/发送尝试均不变，生产未切换。故障定位已完成，退款事实保留、晚间入口及待机恢复截止保护仍须直接整改；本轮没有业务源码修复或新测试。证据及限制见[F1第26.18节](plans/task13_7_f1_current_operating_sales_state.md#2618-1900实机结果自然触发通过日结及定时退出失败2026-10-12)。

**2026-10-12 19:00日结验证安排：负责人已授权本日18:55～19:10约15分钟隔离实机窗口，已设置当前会话18:55一次唤醒。** 最新candidate-17副本、启动前哈希检查和19:10停止收尾已准备；仅副本禁用八项原启用旧作业，保留当前商品限制及全部旧历史。窗口外启动拒绝、UTF-8/AST、源文件和保护表检查通过；目前尚未运行窗口内实机验证，19:00自然触发及日结业务结果均未宣称通过。只读原生宿主不注册商品写或通知sender，员工登录恢复由既有授权链负责。生产切换/真实旧owner退役及完整销售日SKU历史资格仍未完成。见[F1第26.17节](plans/task13_7_f1_current_operating_sales_state.md#2617-1900自然日结隔离验证已获授权并定时安排2026-10-12)。

**2026-10-12商品核对最新增量：五项具体核对与本次切换候选范围已收口。** 三个10枝/扎商品为独立包装，两个短枝O级商品在正式档案中不存在对应项，均已在独立候选中明确DISABLED且无SKU绑定；保留原始价格数量，不套用旧SKU或进行扎数换算。原九条禁用及三条已确认关系保持，候选12商品/17 PRODUCT关系（3 VERIFIED、14 DISABLED）；实际14个观测身份为3 VERIFIED/11 DISABLED，笼统缺失/不唯一项为0。候选刷新、重放、与新增候选表的比较和51张相关表保留检查通过；新进程离线重导入真实已保存来源，14条观察及三个已有SKU的消费者资格通过。副本激活、幂等及回退通过，派生可操作locator仅三项。正式文件及生产库未修改，候选仍PRE_CUTOVER。这不是五个新商品的可执行SKU建档完成；本次只观察范围已经明确，后续启用需针对独立规格建档。19:00实机验证现已授权并定时安排，见上段；真实切换/旧owner退役及正式供给全日历史资格仍未完成。详见[F1第26.16节](plans/task13_7_f1_current_operating_sales_state.md#2616-五项独立规格核对与候选收口2026-10-12)。

**2026-10-12最新增量：独立原生后台的隔离定时、停止/重启及正式商品观察已通过，生产尚未切换。** 负责人已同意独立只读Windows UIA，并授权约15分钟定时验证。现有宿主在12:50和13:00真实窗口自动完成小扫描，实际启动相隔598.695秒；同窗口停止/重启新增采集及价格库存观察为0，读取中停止后本轮持久化并正常退出。最终完整扫描实读上架中4行/待上架10行，v5归档/ACK、价格库存导入通过；首次禁用身份转换FAILED及两轮登录失败保留。新进程当前累计CONFIRMED/FRESH、5扎、S0，三个正式已有VERIFIED商品事实资格通过。旧作业目录可保留，但须禁用；新组合精确限定调度、coverage及领取，不接管旧过期RUNNING或子任务。受控旧表准备已接入既有命令，最终新候选v20/PRE_CUTOVER，49张原有非主数据/非Schema表原字段行保持一致；生产库仍v18、主数据不变。四个既有测试文件49个不同定向用例有最终通过证据，限定静态/编码检查通过。全部本轮宿主及子进程已停止，信号已清除。桌面仍需登录且解锁；9项映射状态冲突、5个缺失/不唯一对应、19:00真实触发、生产切换/旧owner退役及正式供给完整旅程仍待完成。证据及限制见[F1第26.15节](plans/task13_7_f1_current_operating_sales_state.md#2615-独立原生后台与定时验证2026-10-12)。

负责人随后明确裁决：**保留当前9项禁用关系**，不恢复旧库VERIFIED状态。只读核对最终候选已有9项DISABLED、3项VERIFIED，正式映射工作簿哈希未变，因此无须改写候选或正式资料。9项状态差异保留为历史差异，但不再等待恢复/禁用裁决；剩余5个缺失/不唯一平台对应仍待核定。该决定仅用于切换准备，不包含生产切换授权；决定证据见F1第26.15节末尾。

下方较早验证段落保留当时事实；独立后台、商品核定、午夜接管等当前结论以上方“当前进度”表为准，不从这些历史段落提取当前待办。

2026-10-09 负责人纠正：**“我的需求是完成PRA项目”**。本会话以完成整个PRA为总目标；F1/F2、跨日核查和方案文档都是其中的施工步骤，局部通过不能作为项目完成或停止推进的依据。

**F1/F2实施目标：负责人明确当前这些业务采集由影刀负责，要求用UIA替代原影刀方案，并补齐原方案缺失的18:00～00:00销量观察。** F1覆盖明日备货、今日供应及原商品轻扫描的UIA采集，F2覆盖UIA历史订单Closing和消费F1的跨日经营。现有后端服务按职责复用；完成证据必须包括正式后台、同Runtime消费者及旧采集入口切换/退役。逐项范围与当前缺口见[F1第26.4节](plans/task13_7_f1_current_operating_sales_state.md#264-原影刀职责的uia替代范围)。

**生产Light Scan与Full Scan尚未切换；本轮已落盘共享列表Reader、UIA Light/Full正式handler和既有宿主接线。** Light默认10分钟，Full每小时HH:10并注册LISTING_STATUS_SCAN子读取；使用既有UI租约、累计事件、v5只读快照/Importer及ProductObservation，保留各页范围、逐行时间和直接价格/可售量。未知布局、缺尾标、日期或累计覆盖证据不足均失败；不能把严格读表夹具称为真实页面已适配。最新实现、验证和实机阻碍见[F1第26.5节](plans/task13_7_f1_current_operating_sales_state.md#265-uia替代源码与接线交付2026-10-10)。历史订单UIA仍仅用于Closing。

负责人取消上一轮金额反算及差额告警方案，相关四份文档改动已撤销并改为[双列表读取规则](business_contract.md#62-light-scan-与-quick-derived)。上一轮没有新增计算代码、表或通知接线，本轮保留已有源码及测试改动；双列表源码与组合接线现已补齐，实读、独立后台及生产启用仍未完成。

**当前有效取数规则：负责人重申“订单管理只在夸日结算时读取”，按跨日结算解释。日内销量及恢复只读取明日备货/今日供应，订单仅供历史日结及显式历史维护。** 日内订单回退已删除，午夜后使用TODAY_SUPPLY，仍不打开订单或补备货零。安装显式UIA组合后，当前selector不再消费早期日内订单，原不可变订单证据保留；旧Runtime的兼容路径待F3真实切换。今日供应只有显式日期、完整明细、数量/单位及前一日18:00累计覆盖全部合格时才导入；目标日标题不足以取得资格。

**2026-10-11最新确认：每日销量前一日18:00在明日备货起算，00:00由今日供应继续同一累计。** 今日供应包含前一晚成交，覆盖语义依赖已关闭，源码已接入负责人确认，不再要求页面显示统计起点；日期、完整性、总量、单位、稳定性和时间校验保留。三个既有测试文件31项定向通过（16.45秒），隔离累计7→9、重开Runtime仍为9且不重复读取，独立历史日结与库存不变；见[F1第26.9节](plans/task13_7_f1_current_operating_sales_state.md#269-负责人确认1800累计与午夜接管2026-10-11)。这轮确认仅做源码/隔离验证，后续实机增量见下段。

负责人补充00:00后明日备货清零；这项正常页面行为不表示销售日累计归零。午夜后只接收合格今日供应累计；暂缺时保留已有累计并标注时效，不读清零备货补零。现有来源切换实现已符合此规则，补充验证复用上方隔离旅程，不改变既有实机结论或部署状态。

**2026-10-11最新订单核对：完整明细与顶部总数量/金额相等。** 此前只解析到4张卡片，不能称为平台全部订单。已修正订单Tab保留滚动位置及原生底部菜单干扰尾标的问题；正式Reader从头实读9个稳定视图、12条明细，总量匹配，30次Sky请求无错误。32项相关测试通过，已返回首页，详见[F1第26.11节](plans/task13_7_f1_current_operating_sales_state.md#2611-订单完整读取核对与整改2026-10-11)。统计范围询问不再作为负责人前置条件，开发者继续推进维护/锁定与定时业务链。此次仅只读，不提交日结或导入Runtime；旧两次Closing FAILED及S2保留，不能倒推历史失败唯一根因。

**2026-10-12最新推进：员工登录已恢复，最终Light及真实历史订单的隔离维护/锁定通过。** 按负责人明确要求使用既有凭据完成员工登录；已修正供应列表返回入口，最终Light实机13次请求、0失败，当前销量CONFIRMED，新进程及同窗口重启保留结果且不重复采集。旧失败Runtime副本以合成管理员、12条真实订单走通既有认证/CSRF、持久交接、正式Importer/历史锁定、幂等和新进程重开；副本Review/Outbox收口，旧两次AUTO仍FAILED，没有第三次AUTO，原库S2未修改。既有Sky用例扩展后1项通过（2.34秒）；之前5项组合验证仍有效。客户端回到首页，所有自建子进程已停止。新实时销量分组与测试主数据不匹配，供给消费者在修订前停止；正式映射资格、独立后台、19:00准点触发和F3仍未完成。证据及边界见[F1第26.13节](plans/task13_7_f1_current_operating_sales_state.md#2613-登录恢复light与真实来源日结2026-10-12)。

**2026-10-11凌晨实机增量：今日供应当前累计及Full在新隔离Runtime正式导入成功；Light仍已验证失败。** 修复了可复现的Windows跨进程时钟误拒，时间门禁保留；00:52单轮目标日当前查询CONFIRMED，Full导入14条商品观察、1份VERIFIED快照，重开消费者保留。F2在保存来源时点使用合成组主数据/供给/结余验证同源参考、授权幂等与持久化；当前销量SKU映射历史未取得资格，不能当生产旅程。两轮Light实机汇总不一致失败，最终改为每次新列表读取同时绑定新父页汇总，定向及现场解析通过，完整宿主尚未再验证。当时收尾返回首页输入无效、客户端为供应列表，截图有菜单遮挡但因果未证实；后续订单路径返回通过不代替供应列表路径复核。详细结果、源码哈希和Git外证据见[F1第26.10节](plans/task13_7_f1_current_operating_sales_state.md#2610-时钟修正与新汇总绑定2026-10-11)。早先零点INCOMPLETE/NOT PASS保留；所有自建宿主已停止，独立后台、真实切换和F3仍未完成。

**2026-10-12切换准备增量：正式SKU与供给分组接线定向通过，候选副本已生成，当前不能切换生产。** 已处理平台/商品等级标签差异、同源去重及已确认别名汇合，历史未证实和单位错误仍拒绝；最终供给7项通过，两个既有文件8个不同用例有有效通过证据。正式配置核对14个平台品种等级：3个已确认、6个明确禁用、5个缺失/不唯一；9项状态与旧库冲突，候选保留当前配置限制。原v18库普通升级已失败；另一个受控隔离候选导入、比较、重放、新进程重开通过，14张表原有数据及完整旧主数据归档保留，新复购列为空。候选PRE_CUTOVER，账号标记仅供准备，旧作业目录仍被F1宿主拒绝；独立只读UIA运行方式等待负责人答复，F3接线及正式迁移未完成。源库、配置及运行任务未修改。证据与切换前置条件见[F1第26.14节](plans/task13_7_f1_current_operating_sales_state.md#2614-无人值守与正式商品切换准备2026-10-12)。

以下2026-10-10及较早验证记录保留当时事实，不作为当前待办，最新结论以本页顶部“当前进度”表为准。2026-10-10增量：四个既有文件内47个不同用例取得通过证据，覆盖新Light累计→同Runtime当前查询/S0、避免重复日内定期读取、Full正式导入/归档/中断后复用、旧订单authority退出及Closing直接回归。一次收集错误已修复；组合消费者用例先后因夹具查询参数错误失败，当轮最终修正后未复跑，第26.12节已补该组合验证，不追溯改写当轮结果。累计pytest53.22秒，限定文件Ruff、语法和UTF-8检查通过，没有全量回归或CI。

实机导航几何已恢复，三页原生布局及一次员工登录已适配并实读。2026-10-10使用Git外隔离Runtime和12个合成测试映射，明日备货当前累计子任务SUCCESS、查询CONFIRMED；Full完整读取上架中2项/待上架12项，导入14条价格/库存观察、1份VERIFIED快照，ACK WRITTEN、归档哈希一致，重开Runtime的12个测试SKU均通过现有资格消费者。Light显式选10月10日、4行有尾标且总量匹配，导入2条上架中价格/库存观察；因当前平台交易日为10月11日，旧日销量保持PARTIAL诊断。同时间窗重启0次桌面请求，无重复完整快照。详细证据见[F1第26.7节](plans/task13_7_f1_current_operating_sales_state.md#267-原生页面适配与隔离实机链路2026-10-10)。两次早期Full快照时间失效仍未解释，今日供应前一日18:00覆盖未确认；最终补丁有独立实读及定向证据，一个组合测试断言修正未复跑，不宣称整包全绿。Closing已验证两次FAILED：补齐选日后，4条订单明细数量/金额仍与顶部统计不一致，未导入或锁定历史日结；隔离S2人工维护已持久化，等待来源范围确认。独立Node无法解析`@oai/sky`，桥接限node_repl会话内单轮，后台周期及F3真实切换仍未完成。当前状态为**原生适配和实机隔离Importer/消费者已有证据，F1/F2完整替代未完成**；所有单轮宿主已停止，未启动生产宿主/Worker、导入生产Runtime、操作商品、发送真实消息、推送或部署。

较早四个直接相关测试文件首轮121项通过、4项旧口径夹具/预期失败；修正后这四项复跑3项通过，最后一项在“完整订单页”标签断言处失败，已改为累计标签但未再次复跑。累计pytest134.67秒，超过原预计两分钟，未继续扩大或重复测试，不宣称最终全绿。Closing历史读取、日内累计恢复及无订单回退已有定向证据；当时今日供应完整读取、后台登录恢复、统一运行/退役和整体交付仍待完成。业务合同与F1第26节/F2第21节已同步，该轮无新的实机采集或生产操作。

产品要让农场管理者完成日常经营：看清经营数据，录入供给和结余，作出销售决定，授权后可靠执行，回读结果，失败或重启后知道如何恢复，并能查询历史。正式使用入口按[负责人产品边界](owner_product_boundary.md)收敛为微信小程序与PRA后端API。[项目要求与交付清单](project_overview.md#当前项目要求与交付清单)已统一索引入口、数据、频率、供给、决定、执行、恢复、历史与整体交付；不因当前工作树正在处理F1/F2而缩小项目目标。

**频率口径纠正：**原小扫描默认10分钟、完整扫描每小时 `HH:10`，原小扫描是商品观察及辅助估算，不能冒称新累计销量 Provider 的独立频率已由负责人确认。后续累计采集接线采用10分钟作为可配置默认方案，复用现有统一 cadence；这是本次工程选择，尚未接通或启用生产。15分钟仅为此前隔离验证参数。原13.5已被替代的每小时订单扫描和20:00结算不恢复；订单仍只读历史 Closing。健康过期按实际来源周期判断，与调度默认值区分。

项目交付进度已收拢到页首“当前进度”表，删除此处落后于后续证据的重复待办汇总；具体历史实施与验收事实仍保留在本页日期记录和对应F1/F2主定义中。

本会话开发者负责推进整个交付，不能把查原要求、核实现有入口或普通接线选择逐项退回负责人。当前施工顺序以上方“当前推进顺序与停止条件”为准，不再沿用本段较早的独立后台/映射待办。能够独立推进的缺口不等待罕见页面或精确零点场景；仅真实业务冲突、不能由证据推断的经营选择或未授权外部副作用需要集中说明，不能把“还未读过资料”当作阻碍。本次进度收拢复用保存的资料和有效证据，没有全仓审计、历史验收重跑或生产部署核验。

## 锦成三种扫描（2026-11-19）

`codex/jincheng-delivery-day-sampling` 的[独立 UIA 脚本](uia_sales_recorder.md#锦成三种扫描的本地实机入口)已接通工作台往返及扫描分段计时。Light 非空销量用原生滚动终点和稳定对账通过，关联 6 个销量组。Full 读到 21 张真实卡片并确认尾标。Closing 新增锦成专用数量对账资格和已知签到提示处理。10 月 4 日实机样本 6 组、24 张、31 扎，沿既有 `ORDER_SCAN` 导入隔离库为 `ACCEPTED`，重放成功且记录不重复。11 月 19 日读到 28 张且对账通过，因仍是页面当前送货日保留为 `PARTIAL`。此方案可处理已退出当前送货范围的历史日，具体切换和同日最早冻结时刻尚未确认。自动日结宿主和生产配置未启用。

## MP-RO1 独立 UIA 销售采样（2026-10-07）

基于 `main@aaa93497ea2862fc80d303be2aeafc65227d943b`，隔离分支 `codex/mp-ro1-sales-recorder` 已实现独立 CLI、三平台只读 Reader、本地不可覆盖 JSON、可重建 UTF-8-SIG CSV、禁用状态的 Windows 任务模板、桌面串行和有界进程退出。当前为 **LOCAL IMPLEMENTED / TARGETED VERIFIED / REAL SAMPLES RECORDED**。三个直接测试文件分批验证：读取14项、记录10项、Windows进程4项通过；实际取得蚂蚁订单页、寻梦今日明确空态、锦成自营送货日汇总/6行，锦成无明确列表终点保持 PARTIAL。18:01～18:04 实际定时3轮、9份平台快照，未重叠；临时任务已移除，自有采集进程0。补齐桌面快捷方式打开、复用登录态及人工恢复说明；寻梦关闭窗口后独立重开并采集已通过。最终代码整轮再次取得三平台记录，详见[运行与接入说明](uia_sales_recorder.md)。寻梦非空行、失效登录恢复、长期无人值守和主服务共存未实机验证；不改变 F1/F2/F3/S3 的范围和结论，未接生产 Runtime、未做经营写入、未 push/merge/部署或运行全量回归。

2026-11-19 锦成双范围采样增量在 `codex/jincheng-delivery-day-sampling` 实现，基于 MP-RO1 本地 `5b48701`。首次实机两档失败，诊断到相对送货标签在凌晨仍对应旧日、次日，以及「暂无数据...」空态。按相邻实读日期与实际空态修正；复测同轮独立按日落盘通过，11月18日空态 `SUCCESS`，11月19日非空 `PARTIAL`。28项定向测试通过，采样进程已退出。非空列表无尾标，具体切换时刻、同日累计接管和正式销量/日结范围仍待验证。[运行说明](uia_sales_recorder.md#锦成送货日与午夜边界)

## 既有阶段记录

PR [#47](https://github.com/etereath/PRA-project/pull/47)、RM0 交付 PR [#49](https://github.com/etereath/PRA-project/pull/49)、收口 PR [#50](https://github.com/etereath/PRA-project/pull/50)、Authority Contract PR [#52](https://github.com/etereath/PRA-project/pull/52)、Runtime Product/Mapping Authority PR [#53](https://github.com/etereath/PRA-project/pull/53) 与开发资源治理 PR [#56](https://github.com/etereath/PRA-project/pull/56) 均已合并。2026-09-09 PR #54 已同步 current `main@0b1135787ac33c3c6c96531f874924418924bb8a` 并开始 Task 13.7-2C。Task 13.7-1 Implementation Review = **PASS**，P1-47-01、P2-47-01、P2-47-02 均 **CLOSED**。代码和 RM0 记录已进入 main；RM1-A 真实 READ_ONLY 已通过。RM1-B 首次授权在提交前以 `OLD_PRICE_PARSE_FAILED / NOT_STARTED` 失败，相关列表筛选、Web 责任表达及固定价格新鲜度门禁已经修复；2026-09-08 负责人重新授权后，`AISHA-B-60-Z` 已通过唯一一次真实提交由 `10.80` 调整为 `10.30`，写后独立回读、Importer、Archive、锁释放及持久 continuation 收口均为 **VERIFIED**。

当前 Controlled Real-Machine Acceptance 的技术链路已经完成。PR #50 首审后保留的两个 Blocking P2 已完成代码整改：Worker 风格的提交前价格漂移失败在具备完整零副作用证据时可通过正式服务终止，终止后同 SKU 可创建新决定并进入授权；Web 以 Task 当前终态和责任为准，同时保留最近失败执行记录。生产接线合成旅程和直接依赖回归共 **88 passed**，最终 Head 的 Windows / Linux Core 均通过并已合并；本轮没有执行新的真实平台写入。下一步为负责人 Stage Goal 裁决。完整现场证据见 [RM0 环境准备与 RM1 现场记录](reports/task13_7_1_rm0_controlled_real_machine_preparation_20260907.md)：Runtime v18、ShadowBot、Queue Service 和 Worker 已对齐；旧 `WEB7E-6646…` 继续保持历史 UNKNOWN，但运营责任已关闭。RM1-A 已取得 B/C/D 的完整真实 READ-BEFORE；RM1-B 重新验收使用新 Task `TASK-MANUAL-c9b09e6c5ee2cfb64accc3b4` 和批次 `WEB7E-eb1ed34bdd4db6546ca5f218fa276176`，写前读到 `10.80`，一次提交后于 20:14 回读 `10.30`。Task、operation、item、attempt 均为成功/VERIFIED，result receipt 为 WRITTEN，锁已释放，continuation 为 COMPLETE，活动 Queue 为 0。Stage Goal 不由本次实现者自行裁决，保持 **NOT YET VALIDATED / WAIT OWNER**。

Task 13.7-2A / 2B 已分别随 PR [#52](https://github.com/etereath/PRA-project/pull/52) / [#53](https://github.com/etereath/PRA-project/pull/53) 合并。2026-10-02，PR [#54](https://github.com/etereath/PRA-project/pull/54) 已从固定 Head `ec9812c2853401d25f615d8bb60b559665151c3a` 合入 main `81430482b1d3bbe2a4d901b25761875d4943aa34`，五组整改及其证据边界保持不变：source acquisition/attempt lineage、新鲜度按 SKU observed-at 计算、PREPARED 后发布前异常收口、移除 account/session/page identity 公共 qualification 语义、以当前 SKU 的相关 mapping identity/IDs 取代共享 generation 相等门禁。此前报告的两个直接测试文件及四个一级依赖用例合计 **87 passed（21.10 秒）**，固定 Head 的 Windows / Linux Core CI 成功；该结果未在 S1 开发中重新作为独立全量审计运行。

| 项目 | 状态 | 依据/下一步 |
|---|---|---|
| Task 13.5 | STOPPED / SUPERSEDED | PR #40；不继续 7G，旧 PR #39 未合并 |
| Task 13.6-0 | PASS | PR #42 已合并 |
| Task 13.6-1 / G1 | PASS | PR #43 已合并；OD-01～OD-06 已关闭 |
| Task 13.6-2 / G2 与增量吸收 | PASS | PR #45 已合并；不是待合并任务 |
| Task 13.6-3 | PASS | 负责人接受语义快照 `4d51f51`；PR #46 已合并，正式 AGENTS 与 Canonical 已进入 main |
| Task 13.6 Overall | PASS | G1/G2、入口/正式AGENTS及负责人最终验收已收口；验收记录见阶段报告追加节 |
| Task 13.7 Readiness | READY | 业务与文档交接条件通过；首条纵切计划/Goal已准备 |
| Task 13.7-2A Authority & Continuity Contract | ACCEPTED / MERGED | PR #52 已合入 current main `a2a0b65`；2B 上游门禁已解除，未因此自动切换真实 Runtime authority |
| Task 13.7-2B Runtime Product/Mapping Authority | MERGED | PR #53 已进入 main `0b11357`；真实 Runtime cutover/部署/平台写不因代码合并自动授权 |
| Task 13.7-2C Qualified Observation / Listing READ_ONLY | MERGED / REVIEW PASS | PR #54 固定 Head `ec9812c` 已通过限定复核并合入 main `8143048`；Windows / Linux Core CI 成功；不把 87 passed 当作本轮独立重跑 |
| Task 13.7-S1 UNKNOWN / Human Recovery 简化 | LOCAL IMPLEMENTED / TARGETED PASS | 基于 `main@8143048` 的隔离本地分支；停止证明只接受已导入终态结果、Executor 持久化的 `START_FAILED + published=false + 无 run/request 身份` 明确未发布边界，或在 Worker 全生命周期锁已取得、DB lease/owner 再核验后生成的 checksummed Queue fence/quarantine 证明；Worker 在 claim 前校验该 attempt-bound fence，重现请求不可再消费；拒绝 timeout/lease expiry/无 owner/未读到文件单独解锁；后端选择 stopped boundary 后最新 qualified observation，任一有 HANDLE_REVIEW 权限的管理员可零平台写终止旧 one-shot；移除认领/转交/提醒升级、证据 ID/digest 与恢复分类选择；未 push、merge、部署或关闭真实 UNKNOWN，不进入 S2/#55 |
| Task 13.7-1 开工交接 | COMPLETE | Codex 已在原分支/PR 承接，没有另建计划 PR |
| Task 13.7-1 代码实现 | 已合并 / 复核 PASS | #47 已进入 main `08f4e70`；正式人工收口及催办、目标已满足时确认结束决定、回执刷新持久状态；Schema 目标仍为 v18 |
| Task 13.7-1 隔离旅程 | P1/P2 定向回归 PASS | P1 人工收口与后续执行、P2 零写结束及实时回执已有隔离证据；测试时序修复后的 4 个失败用例定向通过，完整门禁见下节 |
| Windows CI 时序修复 | 已修复并验证 | `scan()` 保持整秒精度，必要时等待到旧执行停止后的下一整秒；`eb6e24b` 的 Windows / Linux Core CI 完整通过 |
| 开发文档治理 | MERGED | PR #56 已进入 main `08530db`；根 AGENTS 已补充用户既有完整验证授权复用及高风险验证不得降级，WHY/HOW 文档已统一完整 Gate 与同 Head 重跑授权语义 |
| Task 13.7-1 Implementation Review | PASS | 2026-09-07 用户最终裁决；冻结问题 P1-47-01、P2-47-01、P2-47-02 全部 CLOSED，无遗留冻结问题 |
| #47 合并与最终检查 | MERGED / SUCCESS | merge commit `08f4e70`；最终 Head `1011091` 的 Windows / Linux Core 均 SUCCESS |
| Task 13.7-1 RM0 / RM0.5 | PASS WITH HISTORICAL DEBT / PREFLIGHT READY | 旧 `WEB7E-6646…` 保留审计；B/C/D 三个艾莎 SKU 已由负责人确认并完成受控 VERIFIED mapping，当前无活动执行 blocker |
| Task 13.7-1 RM1-A | READ-BEFORE VERIFIED | `ATTEMPT-95a494700a2d4178`；B/C/D 当前价 `10.80 / 6.80 / 6.20`，均为 `online_only`；Importer ACK WRITTEN，活动 Queue=0，Worker STOPPED；未执行平台写 |
| Task 13.7-1 RM1-B | VERIFIED | `AISHA-B-60-Z` 写前 `10.80`，唯一一次平台提交后独立回读 `10.30`；Task / operation / item / attempt、Importer、Archive、锁和 continuation 全部收口 |
| PR #50 首审整改 | MERGED / CI SUCCESS | 零副作用 `FAILED / NOT_ATTEMPTED` 可正式终止；terminal Task 优先于历史执行投影，历史失败记录仍保留；最终 Windows / Linux Core 通过，未新增真实平台写 |
| Task 13.7-1 Stage Goal | NOT YET VALIDATED / WAIT OWNER | RM1 技术验收证据已完成；等待负责人确认阶段业务验收结论，不由实现者自行宣告 |

## 13.7-1 实现与当前 RM0 验证依据

- 当前 RM0 绑定 main `08f4e70`，核验 #47 已合并且最终 Windows / Linux Core SUCCESS。2026-09-08 已使用正式 migration 入口补齐 `execution_continuations`，schema v18、SQLite integrity 和 FK health 均通过；ShadowBot 受控源码全部 CURRENT，Queue Service 与 Worker heartbeat 新鲜且 lifecycle 一致，Queue Service heartbeat 含 Coordinator。迁移后完整账本重查发现旧 `WEB7E-6646…` set_online batch-level UNKNOWN；定向核验进一步确认 AISHA-C 的旧 `MANUAL_HANDLED` 已关闭当时恢复责任，历史副作用仍为 INDETERMINATE，且无 active attempt、lock、Review 或 continuation。RM0 因此为 PASS WITH HISTORICAL DEBT；完整范围见 [RM0 记录](reports/task13_7_1_rm0_controlled_real_machine_preparation_20260907.md)。
- 合并前按 2026-09-07 用户最终裁决同步的历史结论为：**Implementation Review = PASS**，**P1-47-01、P2-47-01、P2-47-02 全部 CLOSED**，Core CI #188 SUCCESS。该运行绑定当时 Head `366a757`；#47 最终 Head 检查已另行核验，不混用版本。
- `scan()` 原夹具的微秒观察时间与后续整秒回读不一致；`35d08ad` 单独截断微秒后，[CI](https://github.com/etereath/PRA-project/actions/runs/34109479644) 仍有 4 个用例因扫描未严格晚于旧执行停止时刻而失败。`eb6e24b` 补齐时序，四个失败用例定向 **4 passed**，其 [Core CI](https://github.com/etereath/PRA-project/actions/runs/34110475983) 的 Windows / Linux 均 SUCCESS。失败记录保留，未通过重跑碰绿收口。
- 治理文档已增加归档读取授权、CI 排查范围和有证据的同版本重跑规则，并在 `366a757` 完成 WHY / WHEN 与 HOW 拆分、索引去进度及推送前状态同步要求；对应 CI #188 已通过。
- [P2 修复与证据](reports/task13_7_1_p2_authorization_receipts_20260907.md)、[P1 修复与证据](reports/task13_7_1_p1_human_resolution_20260907.md)、[首版实现及 v18 迁移](reports/task13_7_1_human_update_price_20260907.md)保留各自绑定版本。实现审核已按用户裁决通过；受控实机证据仍未验证，绿色 CI 不替代现场验收。

## 当前能力与限制

已有正式人工 Web 创建/授权入口和 v4/v5、Queue/Worker/Importer、UNKNOWN/RECONCILE、Review/Outbox、DB 实物库存等资产。PR #47 已为一次人工改价补齐 Task 决定记录、授权后持久交接与 Queue Service owner 并合入 main；2026-09-08 的 RM0 整改已把 Runtime、Queue Service 和 ShadowBot Worker 对齐到当前 main。旧 `WEB7E-6646…` batch 作为历史审计债务保留，不再全局阻止 RM1；新任务仍按当前 SKU 的 active lock、open Review、mapping、Task 和新授权单独判断。人工改价要求原价格存在，但不再以观察距今时长作为硬门禁；执行端仍必须写前读取真实页面并比对原价格。三个选定 SKU 的 mapping、负责人测试对象确认和真实平台 READ-BEFORE 已完成；B 已在重新验收中由 `10.80` 成功改为 `10.30` 并独立回读。失败前序 Task 可通过正式入口按“批次 FAILED、item 为 FAILED 或 NOT_ATTEMPTED、未提交、NOT_STARTED、attempt 已结束、continuation 已关闭、锁已释放”的完整证据收口；终态 Task 的 Web 当前责任不会再被历史失败 continuation 覆盖，UNKNOWN 或存在活动责任的操作仍不可取消。Commitment、冻结期销售 Provider、Closing、Supply、Observation Health 及 authority cutover 仍是后续缺口。[原版本实现图](rebaseline/task13_6_current_implementation_map.md)保持其指定 SHA 身份，本次增量按[首版实现](reports/task13_7_1_human_update_price_20260907.md)、[P1 修复](reports/task13_7_1_p1_human_resolution_20260907.md)和[P2 修复](reports/task13_7_1_p2_authorization_receipts_20260907.md)各自绑定版本读取。

RM0.5 已完成三个测试 SKU 的负责人裁决、mapping 和活动责任预检，RM1-A 又完成了真实平台 READ-BEFORE；这两步都不授权 RM1-B 平台写。商品/平台映射以及价格/上下架规则从 Excel 迁移到 SQLite 的范围、旧未合并 Runtime 主数据分支可复用内容与迁移顺序，登记为本任务收口后的独立讨论项；不得在 RM1-B 中顺带扩大施工。

经营目标由[业务合同](business_contract.md)定义，13.7 的职责/复用/gates 由[目标架构](rebaseline/task13_6_target_responsibility_and_gap_matrix.md)定义；这两份目标文档不证明生产能力已经运行。

## 13.6-3 验收

- Canonical entrypoint convergence：PASS；负责人已接受测试反馈后的最终交付。
- 正式 AGENTS：YES，已审查、在验收版本实际生效并随 PR #46 合入 main；临时版原样归档。
- 实施者独立 AI 预检：历史 PASS，五组完整情景，输入提交 `a7bf4aa2919a0462c62d52046e6e3f9c6cde22c5`；原始问答保留，不代替负责人正式验收。
- 负责人提供的外部样本：输入 `0de43bf78f8c61847e6406c3b74dc1fbc7995f32`。DeepSeek 首答+定向复核的内容审查 PASS，D-1 CLOSED；GLM G-1 部分解决，累计范围/唯一映射仍未通过；Luna 首答有计算/状态语义错误，未收到复核。各环境限制与摘录见报告。
- 正式 Cold-start Validation：PASS（负责人最终验收裁决）。接受版本 `4d51f51edcafc4168149928f6ee64467cd12421a`，正式AGENTS blob `2e580b9c9169717743f265a2e20085039c38ef46`；本记录不虚构新模型运行或改写旧样本结果，证据边界见报告。
- Owner final confirmation：CONFIRMED，2026-09-06，原话“验收通过,准备下一阶段”。
- CI：已接受语义版本 `4d51f51` 的 [Core CI](https://github.com/etereath/PRA-project/actions/runs/34041256409)、PR #46 最终交接 Head `c585b0b` 的 [Windows/Linux CI](https://github.com/etereath/PRA-project/actions/runs/34044060100)，以及合并 main `f227cd2` 的 [Core CI](https://github.com/etereath/PRA-project/actions/runs/34044462783) 均已通过。13.7 分支新增提交的 CI 在对应 PR 按 Head 单独核验，不能引用这些历史结果代替。

计划：[Task 13.6-3](plans/task13_6_3_canonical_entrypoint_convergence.md)。[本次验收记录与原始问答](reports/task13_6_3_canonical_entrypoint_and_cold_start_20260906.md)。13.6 PASS 只代表认知/文档/交接通过，不代表 13.7 功能完成、现场部署或真实平台写授权。

## 当前交接：13.7-1 第一条纵向切片

先完成1 SKU、1次人工UPDATE_PRICE，从决定、Runtime Task、正式授权、持久交接，经既有v4/Queue/Worker/Importer到终态与平台回读，并验证重启或阻塞解除后的责任连续。详见[首切片计划](plans/task13_7_human_update_price_vertical_slice.md)与[开发Goal](plans/task13_7_first_slice_codex_goal.md)。

ChatGPT 对 `ceb88a0` 的[首审 FAIL 与冻结问题](https://github.com/etereath/PRA-project/pull/47#pullrequestreview-5126336815)保留历史身份。P1、两个 P2 及测试时序修复交付后，用户于 2026-09-07 明确裁决 **Implementation Review = PASS、冻结问题全部 CLOSED**；#47 随后合入 main `08f4e70`。Controlled Real-Machine Acceptance 的 RM0 技术准备为 PASS WITH HISTORICAL DEBT，RM1-A READ-BEFORE 已通过；首次 RM1-B 的 `FAILED / NOT_STARTED` 已按原事实保留，修复后新一次 RM1-B 已完成 `10.80 → 10.30` 的真实写前比对、唯一提交和写后独立回读。Stage Goal 等待负责人裁决，必要配置和证据边界见实现、修复与 [RM0 / RM1 现场记录](reports/task13_7_1_rm0_controlled_real_machine_preparation_20260907.md)。

PR #44 已关闭且未合并，仍作历史平行分析；有效增量已随 #45 吸收，未采纳设计不成为施工合同。Issue #41 与旧报告的阶段叙述按其历史范围读取，不重新打开已完成的 13.6。

历史证据：[G1](reports/task13_6_1_g1_business_baseline_review_20260906.md)、[G2](reports/task13_6_2_g2_architecture_handoff_review_20260906.md)、[增量 G2](reports/task13_6_2_g2_incremental_parallel_absorption_review_20260906.md)。旧报告中的“next 13.6-2 / merge #45”只代表当时状态。

完整旧进展时间线保存在[收口前状态页](https://github.com/etereath/PRA-project/blob/08041bfe25a7f31f032564a2abca35e5eb5f5330/docs/project_current_status.md)，不再作为当前施工方向。
# Task 13.7 S1/S2 current implementation status (2026-10-02)

This dated block supersedes the older Task 13.7-S1 table row above.

- Task 13.7-S1 UNKNOWN / Human Recovery simplification: **MERGED / CI SUCCESS**. PR #58 merged as `40ca0bad34248ec095204f3d2379bf90adf80271`; Windows/Linux Core run `37017589339` succeeded. This records the repository state only and does not authorize runtime cutover or closing a real UNKNOWN.
- Task 13.7-S2 Decision / Authorization simplification: **MERGED**. PR #59 merged as `9da3392b4a8cc65f6847a58c016f18a1db14da15` on 2026-10-03 (Asia/Shanghai). A currently qualified target observation may close the pending one-shot atomically as `ALREADY_APPLIED` without creating or publishing a batch; ordinary execution authorization binds business decision identity while current execution facts are revalidated at execution time. The merge does not authorize deployment, runtime cutover, or real platform action.
- S2 validation is intentionally targeted under the repository verification budget. The exact commands, counts, fixed local commit, and review bundle are recorded in the S2 handoff manifest after the local commit is created.

## Task 13.7-2D 审查整改（2026-10-03）

PR #55 已同步 `main@9da3392`，实现 2D-01 / 2D-02：三种人工销售决定复用 Task/history/predecessor，在同一事务中先保存新决定。新改价只替代旧改价，不默示撤回旧上下架决定；人工下架可安全替代未发布的普通 AUTOMATION 改价。已发布责任保留且阻止相关后继授权，SYSTEM_EMERGENCY / Incident 优先级不改。现有到期服务在事务内检查执行责任，Current Queue 读取正式收口可安全过期的 PENDING，并关闭未发布授权交接。没有新增持久字段、状态、表或 Service。

当前为 **MERGED**。PR #55 已于 2026-10-03（Asia/Shanghai）合入 main `23190a1eb76cc59f2f7942e1b2f32d872fcfe721`，不再是待合并任务。历史首版 `aa4c463c261076d521914bce1fc9eed0fa83e7c3` 的 [Core CI #37058739581](https://github.com/etereath/PRA-project/actions/runs/37058739581) Windows / Linux 均 SUCCESS，但[限定首审](https://github.com/etereath/PRA-project/pull/55#issuecomment-5960916192)曾判定 Implementation Review FAIL，冻结 P1-55-01（替代业务维度/来源策略）及 P2-55-01（状态页过时）。整改提交 `617c94eb66750cd465d964ab600929e4aa11e790` 已完成对应实现、错误测试预期和状态记录修正并随 #55 合并；本段记录合并事实，不代替负责人 Stage Goal 裁决。

本轮仅运行四个文件内的 AC-01～07 直接回归：**24 passed / 5 failed（33.60 秒）**；五项均因新增夹具试图修改不可变 Task 来源被拒绝，改为创建时携带正确来源后，五项各复跑一次，**5 passed（4.47 秒）**。29 个定向用例已有通过证据，目标文件 Ruff、严格 UTF-8 和 diff 检查通过。没有本地全量回归或主动 CI 重跑，未部署或操作真实平台。旧 Head CI 不替代整改 Head 的自动 CI，推送后的即时 Head/CI 以 [PR #55](https://github.com/etereath/PRA-project/pull/55) 为准。范围、AC 路径及历史验证记录见[2D 计划](plans/task13_7_2d_queue_operational_continuity.md#15-实现与验证交接2026-10-03)。

## Task 13.7-3A Exposure 语义解耦（2026-10-03）

[Issue #60](https://github.com/etereath/PRA-project/issues/60) / Draft [PR #61](https://github.com/etereath/PRA-project/pull/61)：**IMPLEMENTED / TARGETED PASS / WAIT REVIEW & CI**。基于包含 #55 的 `main@23190a1`，移除 Manual preview 和 Execution Authorization 中的 physical inventory authority/balance 必需条件及 Exposure 上限；实物库存继续作为可选参考，其变化不再使销售决定预览摘要失效。平台目标可售量由 Human 决定，映射、当前状态、新鲜度、成本底线、Review、predecessor、锁、有效期和既有 v5 写安全链保留。

已在临时 Runtime 完成“实物 20、Exposure 50”从 preview/create、正式授权及 v5 发布到结果导入的隔离旅程，并覆盖 balance 缺失和 authority 维护。请求目标、operation/attempt、写前 20、写后/回读 50 及回读时刻保留；实物库存 balance、transactions、authority 前后完全相同。另覆盖维护且无 balance 时的 SET_OFFLINE，以及原有门禁和 UNKNOWN/唯一 RECONCILE。四个测试文件内定向验证 **59 passed（24.00 秒）**；早期最小旅程曾为 1 passed / 1 failed（2.24 秒），失败是维护夹具未清除 PRE_CUTOVER 所要求的 bootstrap 字段，已修正并在上述回归中通过。目标文件 Ruff、严格 UTF-8 和 diff 检查通过。

没有新增持久字段、状态、表或 Service，没有修改 v5/Worker/Queue 协议、Schema 或实物库存账本实现。未执行全量回归、部署、Runtime cutover 或真实平台/Exposure 写；新实现 CI 必须绑定实际提交，不引用 #55 的 CI 作为证明。EXP-01～07 对应路径及验证边界见[3A 计划](plans/task13_7_3a_exposure_semantics.md#11-实现与定向验证交接2026-10-03)；即时 Head/CI 以 PR 为准。

P2-61-01：首版 `27f243e11e7e7ab062b56a508ce9530be7580a84` 已推送，[Core CI #37098257178](https://github.com/etereath/PRA-project/actions/runs/37098257178) Windows SUCCESS、Linux FAILURE。Linux 的三个 Exposure 参数错误导入依赖 `msvcrt` 的 Windows Worker，不能记为 Exposure 业务失败或“尚待验证”。本轮改用公共 `validate_listing_action_request()`，并将两个被复用夹具模块的 Worker 导入移入其专项测试，消除直接及间接依赖；生产代码、Worker 和协议不变。Windows 上显式禁止 Worker 导入的三个参数 **3 passed（4.01 秒）**，两个 Worker 专项测试 **2 passed（1.59 秒）**；目标文件 Ruff、UTF-8 与 diff 检查通过。当前为整改完成、待复核及新 Head Linux CI，不将本地模拟导入边界等同于真实 Linux 通过，也未主动重跑旧 Head CI。

## Task 13.7-F1 无影刀 UIA 探索（2026-10-03）

F1 [PR #65](https://github.com/etereath/PRA-project/pull/65) 在本会话开始，基线 `99d8ed7` 包含已合并 #61 的 `main@aaa9349`；上节 #61 待复核叙述为此前交接状态。后续按 F1 当前销售经营态、F2 完整交易日周期、F3 统一切换及强制 S3 退役推进，普通技术构件不单独设停工验收点。

当前为 **PARTIAL IMPLEMENTATION / HOST & INCIDENT TARGETED PASS**。用户授权本次不用影刀，改用 URI 启动、已保存凭据登录及 UIA 只读探索；这些交互已走通。用户确认冻结期来源为“首页 → 明日备货”。18:00 前已读到该页标题/字段和空态，以及今日供应、商品汇总、订单的允许业务字段；不能据此宣告冻结期 Provider、可信零或 IG-07 完成。

本会话实施者在 18:00 后冻结窗口继续核验日期归属、非空行/单位、完整性、重置与订单接管；该现场依赖保留，没有创建后台等待任务。原始经营观察仅保存在 Git 外本地取证文件，范围及 SHA-256 见 [F1 计划第 8 节](plans/task13_7_f1_current_operating_sales_state.md#8-首次无影刀-uia-探索2026-10-03asiashanghai)。

用户随后要求继续开发其他部分。本地新增只读 `CurrentSalesQueryService`，复用订单 Importer/不可变表/摘要/TimePolicy，已打通临时 Runtime 正式导入→品种等级当前查询→OperationsQueryService 消费→重启/重放；来源接管不累加、1:N 保留聚合、失败不补零也不续鲜。不新增表或 Schema，不调用旧 Settlement/库存扣减。分批定向验证累计 **16 个用例有通过证据**，首轮/追加夹具失败及每项一次复跑记录见 [F1 计划第 9 节](plans/task13_7_f1_current_operating_sales_state.md#9-首批独立开发订单事实到当前查询2026-10-03)。目标文件 Ruff、UTF-8 与 diff 检查通过；未跑完整回归或 CI。

后续补齐订单导入→单一快照平台总量/品种等级→现有“今日”与质量页→HTTP/HTML。两个页面通过同一显式 cadence 注入启用新查询，默认启动入口仍为旧读源；其他消费者和完整 authority cutover 不在本批。缺失不补零、过期不续鲜、冲突不推算，总量相同但明细冲突也不显示合格总量。首轮 **15 passed / 7 failed**，修正 renderer 旧说明和夹具后七项各复跑一次 **7 passed**；最后默认页面三个直接回归 **3 passed**。本批 22 个不同定向用例有通过证据，未做全量回归/CI；数据库摘要不变、未创建 Queue，详情见 [F1 计划第 10 节](plans/task13_7_f1_current_operating_sales_state.md#10-订单来源到-web-的隔离接线2026-10-03)。

最新增量为订单 Provider 健康与只读恢复的隔离链：复用 Automation Job/Run/link/event/lease，从 S3 持久交接到正式订单 Adapter/Importer 与同源 Web；暂停、UI 占用、重启、并发去重、ACK 后失败及跨日排队已有定向证据。仅明确平台级恢复失败才 S4；普通超时与 SKU 故障不升级 S4。人工重试绑定上一恢复 Run，不自动循环重试。该 composition 拒绝其他 Job 混用，没有新表/状态机、影刀 transport、旧结算/库存回调或平台写。四文件内共 24 个不同定向用例有通过证据；一次 HTTP 失败暴露质量页隐藏处理说明，修复后仅复跑一次。接口、批次结果和边界见 [F1 计划第 11 节](plans/task13_7_f1_current_operating_sales_state.md#11-订单-provider-健康与只读恢复2026-10-03)。

随后完成现有管理页的恢复/重试表单和受保护 POST，沿用登录、管理权限、CSRF/PRG，绑定页面交易日/前序并记录请求主体；HTTP 只持久交接，不执行采集。真实 WSGI 隔离旅程已走通失败→人工重试→后台成功→三页 S0。SKU 投影支持可证明的稳定映射子集：DB 权威须在累计时段开始前生效，此后无相关变更，完整有效期范围唯一对应同一 SKU 且单位一致；日内变化、1:N、缺口或证明不足时保留聚合和缺失归属。复用现有权威、摘要和不可变事件，没有新历史表。四文件内 47 个定向用例通过，Ruff、UTF-8/AST 与 diff 检查通过；接口与证据见 [F1 计划第 12 节](plans/task13_7_f1_current_operating_sales_state.md#12-恢复管理入口与有证据的-sku-投影2026-10-03)。

2026-10-04 按用户“除实机外继续推进”完成隔离启用下的写授权健康门禁，并按负责人裁决将涨价归为风险降低、降价归为风险增加。正式预览/提交及 Coordinator 首次投递前均重新检查；S2 额外确认、S3 管理员覆盖、S4 风险增加阻止，涨价/下架保留既有额外确认入口，零写收口与已发布链的追踪/唯一对账继续。健康证据与确认方式复用摘要、不可变 envelope 和 Task 审计，未新增表或状态机。四个测试文件内 29 个不同定向用例通过，默认路径直接回归、目标 Ruff、UTF-8/AST/diff 检查通过；详细边界见 [F1 计划第 13 节](plans/task13_7_f1_current_operating_sales_state.md#13-写授权的观察健康门禁2026-10-04)。

随后连续完成统一显式 cadence 环境配置、Queue/Web/Automation 宿主接线、正常观察到期采集，以及 Incident/Outbox 的持久交接与中断补投。复用现有两个读取/恢复 Job、Run/事件、进程锁、heartbeat 和通知服务；普通采集与主动 Recovery 分开判定，通知故障不阻断校准。初次四个失败揭示状态转换事件的通知解包遗漏，修正后各复跑一次通过；三文件内 31 个不同定向用例有通过证据，目标编码、AST、Ruff 和 diff 检查通过，详情及批次记录见 [F1 计划第 14 节](plans/task13_7_f1_current_operating_sales_state.md#14-连续离线施工宿主正常采集与-incidentoutbox2026-10-04)。没有发出真实通知或运行生产宿主。

stock CLI 的 F1 模式仍因缺少已合格 UIA Reader 而在打开 Runtime 前拒绝；真实 Reader/冻结期输入资格与导入、涉及历史变化的 SKU 归属、实际 fallback 仍有实机或输入证据依赖。宿主/通知代码及隔离链完成不等于生产部署或整包业务验收。未启动实际 Web 服务或做浏览器视觉验收。当前未提交推送、部署、改生产 Runtime、切换业务 authority 或写平台；F1 整包验收未完成，下一实现责任仍在本会话。

## Task 13.7-F2 开工与首条供给链（2026-10-04）

用户明确开始 F2，今日无实机数据。F1 上述本地工作已固定为 `9b95ea1ca8d187d86e0207b21a18b052a58af5cf`，整合至独立 F2 worktree / `codex/task13-7-f2-trade-day-operating-cycle`；没有推送或生产切换。供给首批本地提交为 `f0c2604`；随后继续完成下述 Closing 增量。F2 当前为 **OFFLINE CHAIN IMPLEMENTED / TARGETED PASS**。

已实现原 Operations Web 内有权限/CSRF 保护的 Supply 与 Carryover 录入、修订、撤销和历史，直接消费真实 F1 查询；v20 增加不可变供给修订表与可空正整数 purchase_sequence，沿用原迁移事务和订单证据链，旧 hash 不回填重写。隔离实际订单导入→登录表单→持久修订→经营参考140→135→133→118、重启/重复/并发/不确定回执恢复及库存表不变已有证据。四个测试文件内20个不同定向用例通过，失败与一次复跑记录、代码边界见 [F2 计划第11节](plans/task13_7_f2_trade_day_operating_cycle.md#11-首批实现与定向证据2026-10-04)。没有完整回归或 CI。

随后已完成独立 Closing 后台链：19:00 历史采集、成功锁定、首败报告/一次重试、两败 S2 Review，以及有 SYSTEM_ADMIN/CSRF 保护的管理员历史维护入口。复用同一 Automation 宿主/进程锁、父子 Run/lease/UI gate、Importer、事件与 Review/Outbox；读取前持久标记，中断先复用已导入证据，不重新挂旧 Settlement/InventorySales。新旧 composition 相互拒绝混用。维护新来源、历史指针和复核收口有事务/预期旧版本保护，未发送催办随收口撤销，不能用普通批准替代证据。

Closing 本轮四文件内20个不同定向用例通过，含同 Runtime 的 18:30 新日观察→19:00 历史锁定→供给实际表单→20:00 新日销量更新→参考118，历史和库存不变；setup 失败修复与一次复跑、119秒预算及未验证项见 [F2 计划第12节](plans/task13_7_f2_trade_day_operating_cycle.md#12-独立-closing-与同-runtime-跨日链2026-10-04)。此结果不是完整 Gate。真实 purchase_sequence/UIA 冻结期/日期重置、合格 Reader、浏览器视觉验收、完整矩阵和强制 F3/S3 退役仍待后续证据/施工。没有启用生产 Web/Automation、迁移真实 Runtime、发送真实通知、推送或执行平台写，不能视为 F2 整包实机验收通过。

用户随后授权实机验收。2026-10-04 20:03–20:11 通过 UIA 读到“明日备货”非空字段/规格/尾标，以及两个订单交易日、跨屏完整性和真实复购序号；未使用影刀。日期滚轮选择次日回到当日，选择历史日成功，不能据此推定解除限制的时刻。实读 capture 在独立 Runtime 回放正式 Adapter/Importer/Closing，一次约10秒通过历史锁定、重启不重扫、管理员 Service 历史维护、复购保留和库存不变。新日缺少正式来源，明确保持未知/S3，当前销售闭环未通过；不是跨 18:00/19:00/20:00 的现场连续验收。最新状态为 **REAL UIA EVIDENCE / ISOLATED CLOSING REPLAY PASS，整包未通过**。证据与缺口见 [F1 第15节](plans/task13_7_f1_current_operating_sales_state.md#15-冻结期-uia-实读增量2026-10-04)和 [F2 第13节](plans/task13_7_f2_trade_day_operating_cycle.md#13-实读订单与隔离-closing-回放2026-10-04)。合格自动 Reader、冻结期持久输入、cutoff reset/rollover 接管仍由本会话继续承担；无生产变更、真实通知、推送或完整回归。

继续施工已补齐累计观察的正式持久输入、同快照查询和隔离宿主入口，状态为 **CUMULATIVE INPUT IMPLEMENTED / TARGETED PASS**。复用 Automation 事件保存完整累计事实及摘要，受 live claim、固定 Job/目标日/TimePolicy、完整性、单位与日期证据基准约束；同 Run 精确重放，重复冲突/损坏拒绝。查询统一选择订单或累计来源，不相加、不跨日复用，Closing 仍只读历史订单。四文件36个不同定向用例通过（42.60秒），含并发、ACK丢失、损坏、跨日、订单接管和新日累计/旧日 Closing 共存。详见 [F1 第16节](plans/task13_7_f1_current_operating_sales_state.md#16-累计观察的正式持久输入与同源接管2026-10-04)。已采实机数据因日期资格不足继续不导入；真实 UIA Reader、reset/rollover 及实际页面闭环仍未完成，无生产变更或整包通过结论。

最新增量已完成 UIA 纯解析/跨屏聚合，现场订单快照进入正式 Adapter 通过，冻结页字段可读但日期资格仍被拒绝；没有把解析器宣称为自动导航 Reader。隔离浏览器走通供给录入/撤销、管理员历史维护持久交接→后台处理→新旧来源回读，并修复今日/质量/供给来源误标与今日动态标题挤压。本轮四文件28个不同定向用例通过，约9.15秒；没有完整回归/CI。证据见 [F1 第17节](plans/task13_7_f1_current_operating_sales_state.md#17-uia-解析与同源页面增量2026-10-04)及 [F2 第14节](plans/task13_7_f2_trade_day_operating_cycle.md#14-隔离浏览器业务旅程2026-10-04)。当前为 **UIA PARSER / ISOLATED BROWSER JOURNEY PASS，实机当前销售闭环未通过**；下一实际依赖是边界时段 reset/rollover 证据及合格 Reader 接线，stock CLI 尚未启用。没有生产迁移、平台写、通知发送、推送或 F3 切换。

2026-10-05 用户提出实际重置/接管可能在 00:00 或 04:00，明确要求定时确认。本会话已启用定时只读核验，每天 Asia/Shanghai 23:55、03:55 开始，分别保留边界前后至约00:05、04:05的 UIA 对照；分别判断冻结页重置与订单可选日期接管，不预设二者相同，也不据此改写既有18:00经营 TimePolicy。真实记录留在 Git 外，成功或连续两轮不能确认后暂停复核。此项是未来采集安排，尚无新的边界结论；实际运行依赖电脑和应用可用、微信会话及 UIA 可读，生产接线仍未开启。

同日继续关闭历史维护的并发交接缺口：不同表单同时提交曾可产生两个 Run，已隔离复现并修复。创建 Run 的现有事务内重新核验启停、expected source 和同目标日活动责任；重复同一请求仍保持幂等。两个测试文件11个定向用例通过，失败复现与一次复跑、直接 Automation 回归见 [F2 第15节](plans/task13_7_f2_trade_day_operating_cycle.md#15-历史维护的并发交接2026-10-05)。没有新表、生产修改或全量回归；定时实测及自动 Reader 的剩余边界不变。

2026-10-06 负责人已人工确认**首页“今日供应”在北京时间00:00重置**，此事实已接受，不再列为未知。其适用对象不扩展为“明日备货”或订单页接管，也不改变18:00经营 TimePolicy。零点前自动核验受小程序登录阻断；恢复后的读取只有边界后证据。随后用户明确取消定时核验，`automation` 已删除，不能继续等待或自行重建。事实来源及适用范围见 [F1 第18节](plans/task13_7_f1_current_operating_sales_state.md#18-今日供应的人工确认2026-10-06)。

同日继续补齐订单 Reader 控制：可信本地 port 的导航/新抓取/滚动接缝，有界稳定读屏、请求范围、heartbeat、严格空态资格、重入保护和敏感异常过滤均已实现，实际宿主 main 注入链通过。三个文件50个不同定向用例有通过证据，pytest约14秒，未运行完整回归/CI。UIA 实读明确10月6日的完整空订单，保存快照进入正式 Reader/Adapter/Importer/隔离 Automation，当前为可信零/S0，重启复用，今日/质量页一致；进一步将10月5日跨屏非零 Closing 与新日来源放入同一 Runtime，历史锁定/复购保留、新日零、重启、合成供给表单参考和库存不变均通过。夹具缺映射工作簿导致供给阶段一次失败，补齐后一次复跑通过；证据与真实采集耗时见 [F1 第19节](plans/task13_7_f1_current_operating_sales_state.md#19-有界订单-reader-与实读零销量链2026-10-06)、[F2 第16节](plans/task13_7_f2_trade_day_operating_cycle.md#16-实读新旧日的同-runtime-隔离组合2026-10-06)。

最新状态为 **ORDER READER CONTROL / SAVED REAL UIA COMBINED RUNTIME REPLAY PASS，F1/F2整包实机验收未完成**。此增量关闭了所选新日没有合格来源的隔离链缺口，未把快照回放冒称无人值守。`@oai/sky` 目前仅在本会话交互工具可用，独立 Node 无法解析包，后台尚无真实 UIA port；stock CLI继续缺Reader时拒绝打开Runtime。冻结页日期/累计覆盖与实际来源接管仍缺证据，多商品订单/多屏冻结页未支持，完整 Gate 待相应验证授权，F3未实施。下一步依赖受支持的后台UIA接入或合格冻结页日期证据；不新增定时等待，没有生产变更、推送、通知发送或真实平台写。

同日继续实现独立公开 Windows UIA 驱动，关闭上一段后台 port 缺口；新增固定 stock CLI opt-in，复用既有 Reader/Adapter/Importer、单实例锁和 live claim，不依赖 Codex 内部 helper 协议。真实导航、日期选择与回读、未筛选搜索资格、桌面/前台检查、过期 COM 树有界重抓取、可终止的自有读取进程和宿主 heartbeat 已接线。两个测试文件40个不同定向用例有通过证据，累计 pytest约28秒；目标 Ruff、UTF-8/AST/TOML/diff 检查通过，未跑全量回归/主动CI。SDK只安装在 Git 外隔离目录，URI缺窗启动有模拟验证，失效登录直接失败。

最终真实 UIA stock 宿主在新隔离 Runtime 完成当前可信零/S0与历史非零 Closing锁定/复购保留；重启复用两份来源，今日/质量/日结/合成供给表单回读一致，库存不变。搜索 wrapper Value 误判曾使新来源资格失败，保留失败 Runtime 后改读真实输入叶控件，另建 Runtime 单次完整复跑约28秒通过；不能改写此前失败或把未加搜索门禁的结果当成最终验收。本机 UIA 返回完整已加载文档，实际未用滚动。证据与完整限制见 [F1 第20节](plans/task13_7_f1_current_operating_sales_state.md#20-独立-windows-uia-驱动与实际宿主2026-10-06)、[F2 第17节](plans/task13_7_f2_trade_day_operating_cycle.md#17-真实独立-uia-宿主的同-runtime-旅程2026-10-06)。

最新状态为 **LIVE WINDOWS UIA ORDER READER / ISOLATED STOCK HOST PASS，F1/F2整包仍未完成**。后台订单驱动已经具备，实际剩余依赖为“明日备货”的交易日/累计覆盖资格和累计→订单接管；多屏冻结页、多商品订单、实机多屏滚动与URI冷启动等尚无对应完整证据，完整 Gate 待范围授权，F3未实施。今日供应00:00人工确认继续有效，不能扩展为上述日期资格。定时任务维持取消，没有生产宿主、Runtime修改、真实通知、商品写、部署或推送。

2026-10-07 负责人新增确认：重置后“今日供应”仍显示上一日交易信息，须手动切换日期到最新。保留00:00重置的人工确认，同时明确**重置不等于页面自动选中新日**；旧选中日期下的历史事实不能用于当前销量，必须选择任务目标日并在同一活动文档回读日期与数据。现有订单 Reader 已实行显式选日和稳定回读，首页仅作导航，不消费今日供应数量，其限定日期验收保持有效。本轮没有新增实机观察或修改运行代码；该控件是否影响“明日备货”以及累计覆盖仍未证明，不能据此补齐冻结来源资格。细节见 [F1 第21节](plans/task13_7_f1_current_operating_sales_state.md#21-今日供应保留旧选中日期2026-10-07)。仅更新合同/状态并检查 UTF-8、引用和局部 diff；定时任务维持取消，没有测试扩围、推送、部署或生产修改。

2026-10-07 随后完成受支持 `@oai/sky` UIA只读实机确认：“今日供应”首次进入仍选中10月6日，确认选择10月7日并等待稳定后，日期、销售汇总与接单状态一同更新；退出再进入又回到10月6日，证明**每次进入均需重新选目标日并稳定回读**。标题先变而正文仍旧的过渡观察已排除，结束时页面恢复到10月7日。切日前后“明日备货”均为完整有效空态文档，日期联动、可信零及累计覆盖仍未证实，F1/F2整包状态不变。Git外允许字段证据与限制见 [F1 第22节](plans/task13_7_f1_current_operating_sales_state.md#22-今日供应逐次选日实机确认2026-10-07)。此次并非跨午夜观察；未修改运行代码或生产Runtime，未操作商品、发送消息、推送或部署，定时任务维持取消。

2026-10-07 负责人进一步确认明日备货属于18:00至次日18:00本销售日、订单页12:00接管，主要定义已写入[业务合同第10.4节](business_contract.md#104-当前销量来源与1200接管负责人确认2026-10-07)。据此补齐stock累计Reader、首页/备货/首页稳定核对、合格空态、12:00订单路径及现有持久化接线，没有新增表/Service/Queue。四个既有测试文件内105个不同定向用例最终通过，累计约62秒；正式组合验证冻结累计、历史Closing、重启及同销售日接管不相加、库存不变。六份新真实UIA允许字段样本进入正式组件的隔离回放后成为合格冻结来源，重启与F2合成供给参考回读通过。当前为 **MAIN RUNNING CHAIN IMPLEMENTED / TARGETED & SAVED REAL FROZEN INPUT PASS**；独立Windows冻结驱动实读、未观察布局和整包实机验收仍待完成，不能把快照回放冒称无人值守。限制与证据见 [F1 第23节](plans/task13_7_f1_current_operating_sales_state.md#23-负责人日期口径与冻结期运行链2026-10-07)和 [F2 第18节](plans/task13_7_f2_trade_day_operating_cycle.md#18-冻结来源接线与同销售日接管2026-10-07)。未运行全量回归/主动CI，未推送、部署、修改生产Runtime、操作商品、发送真实消息或执行F3切换；定时任务维持取消。

2026-10-07 新增多商品订单实机核对：受支持Sky UIA与截图确认每条商品的等级/品种/规格/数量/单价和订单共用时间/总数量/合计/复购序号，完成相邻跨屏与尾标回读。订单解析支持一单多商品，按可见单价乘数量核对整笔金额，重叠订单去重且相同商品行仍分别保留。保存的真实允许字段在新隔离Runtime通过正式历史Closing导入、锁定、重启与幂等恢复，库存不变；映射明确为合成，真实经营数据未进入Git。负责人确认罕见的明日备货多屏按订单页方式处理，现已实现有界滚动/重叠去重/尾标及汇总门禁，只有模拟证据，未冒称真实多屏已观察。四个既有文件131个不同定向用例最终通过，pytest实际累计约125秒；无全量回归或主动CI。最新状态：**主运行链已实现，多商品订单实机核对与正式组件回放通过；整包实机验收未完成**。独立Windows冻结驱动、URI冷启动/失效登录等仍待实机证据，F3未实施；限制与Git外证据见[F1第24节](plans/task13_7_f1_current_operating_sales_state.md#24-多商品订单核对与备货多屏2026-10-07)和[F2第19节](plans/task13_7_f2_trade_day_operating_cycle.md#19-多商品历史订单与备货分页2026-10-07)。未推送、部署、修改生产Runtime、操作商品或发送真实消息，定时任务维持取消。

2026-10-08 恢复登录及午夜后接管整改：原23:55单次任务的登录失效终止条件由Agent错误设置，停止于23:57，缺合格临界前证据。负责人指出后，本会话复用保存的单条Windows凭据并通过受支持Sky UIA完成员工重登，00:40至00:42确认备货空态与2026-10-08完整非零订单同时存在，显式选日、复购序号和尾标均回读通过。旧Reader在12:00之前把备货空态提升为当前零的失败已定向复现并修正：午夜起尝试目标日完整订单，失败保持未知，不回退备货零；18:00销售日及接管不相加不变。两文件81项通过约27秒；修正stock当前Reader以真实允许字段在新隔离Runtime正式导入后为CONFIRMED/S0，重启保留、库存不变，映射为合成。当前为**保存凭据重登、午夜后目标日订单实读及修正组件回放通过；精确临界时刻与整包验收未完成**。独立Windows后台Reader尚未内置凭据登录，本会话登录证据不替代该实现。定时任务已修正为先有限重登，仍保持暂停，不新增日期或重复等待。详见[F1第25节](plans/task13_7_f1_current_operating_sales_state.md#25-保存凭据重登与午夜后接管修正2026-10-08)与[F2第20节](plans/task13_7_f2_trade_day_operating_cycle.md#20-重登后新日订单与当前来源修正2026-10-08)；无全量回归、主动CI、推送、部署、生产修改、商品操作或真实消息。

2026-10-09 汇总核查与跨日方案增量：今日供应显式选择10月9日后，本日非零销售总量、单位和正文稳定可读；订单页两次请求10月9日仍实际显示10月8日，原因未查明。备货空表不能当作本日零销量，旧日订单不能填补本日数据。今日供应完整商品列表及前一日18:00以来的统计范围尚未核实，本日完整订单也未取得。原窗口缺边界前证据，后续读取不补作窗口内验收，完整零点接管仍未证实。

当前状态：**本日总量能读；本日每种花的完整销量尚未读到；跨日方案已写清，新读取路线未实现。** 方案保持18:00至次日18:00销售日，过零点不换日；先补今日供应完整明细和统计范围核查，再接入现有程序，目标日更新的完整订单可读后替代累计统计，两份累计不相加。只读到总量时，不能猜SKU销量，也不能记零。业务步骤和开发定位见[F1第26节](plans/task13_7_f1_current_operating_sales_state.md#26-跨日证据汇总与处理方案2026-10-09)，供给与历史日结边界见[F2第21节](plans/task13_7_f2_trade_day_operating_cycle.md#21-页面不同步时的跨日处理2026-10-09)。

历史两日保存字段在新测试运行目录中通过日结、重启、重复请求、历史保留和测试库存不变；日期不符的输入被拒绝，本日正式查询为数据不可用。此验证不是后台独立实读，也不证明生产库存。真实数据和证据索引在Git外，一次订单截图误输出偏差保留。定时任务已暂停，是沿用原窗口任务暂停要求的收尾判断；不恢复03:55或每日重复。本轮仅完善方案、同步状态并检查文档编码、引用和差异，未改运行代码、业务合同或时间配置。F1/F2整包验收与F3未完成，没有全量回归、推送、部署或生产经营操作。

## F1/F2 本会话零点只读实机验收（2026-10-11）

本次单次验收 **INCOMPLETE / NOT PASS**。零点前23:59:48取得首页汇总，准备耗时及导航几何失败使完整备货明细未在零点前取得。零点后备货为空；今日供应仍保留10月10日，显式选10月11日后取得完整商品列表、尾标、两次稳定读数及一致父页汇总。不能用总量相同证明逐行连续或完整18:00累计覆盖；现有资格检查得到`UIA_TODAY_SUPPLY_COVERAGE_UNPROVEN`，没有合格capture、Runtime导入或F2持久接管验收。准确时间、字段回放限制及Git外证据见[F1第26.8节](plans/task13_7_f1_current_operating_sales_state.md#268-本会话零点只读验收2026-10-11)和[F2第21节增量](plans/task13_7_f2_trade_day_operating_cycle.md#21-页面不同步时的跨日处理2026-10-09)。

该结论只覆盖本次零点窗口，不重写其他会话已有实现和实机事实。客户端已返回首页，未新建/恢复定时任务、启动生产宿主或Worker、改生产Runtime、写平台、发通知、推送或部署；本轮未运行全量回归。F1/F2完整验收与F3仍未完成。
