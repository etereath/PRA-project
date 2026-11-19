# MP-RO1 独立 UIA 销售采样：运行与接入说明

本功能是本地销售页面采样，不接 PRA Runtime、正式 Observation/Importer、库存或结算。JSON 为唯一记录；CSV 可以重建。2026-10-07 已在授权窗口分别取得三个平台的独立 CLI 记录；整轮与定时证据见文末，不能把模拟测试或模板生成当作现场验收。

## 锦成三种扫描的本地实机入口

`scan-jincheng` 使用已打开、已登录的锦成窗口。每个子进程持有现有导航互斥，从已确认的工作台出发，读完后回到工作台并回读；无法安全返回时记录失败。用 `workbench_elapsed_seconds` 读取工作台往返用时，`section_seconds` 查看各段耗时。

```powershell
$env:PYTHONIOENCODING = 'utf-8'
.venv/Scripts/python.exe scripts/run_uia_sales_recorder.py scan-jincheng light --delivery-range 今日送货
.venv/Scripts/python.exe scripts/run_uia_sales_recorder.py scan-jincheng full
.venv/Scripts/python.exe scripts/run_uia_sales_recorder.py scan-jincheng closing --delivery-date 2026-11-18
```

- Light 先读自营销量，再读商品「全部」并筛出仍上架的卡片。按带规格和单位的商品身份关联，歧义保留原因。销量非空时，原生滚动位置到 100%、两次累计读数稳定且合计一致可以取得本地列表终点证据。
- Full 从「全部」读取卡片和可见尾标，按实际卡片计数。分别保留在售、已下架和待激活，售罄可与上架并存。
- Closing 显式选择送货日期。读前读后确认页面「今日送货／明日送货」日期相邻且未变化，目标日须早于已确认的「今日送货」。逐笔数量须与详情摘要、统计商品组和顶部总扎数逐级一致，并核对各组卡片数、金额和两次稳定明细。历史空态使用独立空态证明。仍在「今日送货」范围内或缺证据的读取返回 `PARTIAL`。
- 锦成历史非空批次使用 `JINCHENG_RECONCILED`。既有 OrderObservation 导入器重算每组的订单数、数量和金额，复核来源送货日、已冻结的运行目标和按配置策略计算的每笔交易日。证据随原批次存储，并参与内容哈希。来源目前须选历史送货日，当前送货日的精确冻结时刻仍未确认。
- 锦成窗口的「今日需找质检人员进行人工签到」会弹出独立提示。脚本仅识别匹配「提示 → 该文案 → 确定」的已知弹窗并关闭，随后重新读页面。实际签到由平台流程另行处理。

默认只在终端输出摘要。可指定 `--out` 将完整脱敏结果写入本地 JSON，目标文件必须尚不存在。退出码 0 代表本地 UI 样本成功，1 代表部分或失败。脚本不会启动定时任务或写业务 Runtime。

2026-11-19 锦成 4.5.0 实机，脚本在以下各轮验明工作台起止。Light「今日送货」39.724 秒，绑定 11 月 19 日，读到 6 个可关联销量组、21 张卡并输出 7 张在售卡。Light「明日送货」36.214 秒，另行绑定 11 月 20 日，销量明确空态，仍扫描商品。Full 25.979 秒，21 张卡实读通过。Closing 历史空态修复选日首击失败后复测为 8.985 秒。10 月 4 日非空历史 Closing 36.349 秒，遍历 6 组、24 张卡片，6 组摘要均对账且上层统计列表已到原生终点。6 个明细均无明确尾标或可证实的原生滚动终点，保留为 `PARTIAL`。这些时间由项目脚本计量。

同日后续从工作台重跑 10 月 4 日历史数据。两次读数确认活跃送货日均为 11 月 19 日。6 个商品组、24 张卡片合计 31 扎，经对账取得 `JINCHENG_RECONCILED`，往返 51.315 秒。实机捕获在隔离库以合成 SKU 映射导入为 `ACCEPTED`，重开数据库并重放后仍只有一个批次和 24 行。另对 11 月 19 日实机读到 28 张卡片，数量对账通过，但仍是「今日送货」，以 `PARTIAL` 收尾。两轮均回到工作台。

## 入口、配置与输出

使用 Windows 交互桌面中的已登录窗口。Python 3.11+，可选依赖 `uiautomation==2.0.29` 与项目的 `tzdata`。在项目独立虚拟环境安装 `.[windows-uia]`，或安装相同 SDK/tzdata；主服务不必启动。

窗口未打开时，程序会使用当前用户桌面的同名 `.lnk`（蚂蚁花团供应商、寻梦供应商、锦成入驻商家）打开，并在本轮剩余超时预算内等待页面。首次配置：在已登录微信的“发现 → 小程序 → 我的小程序”打开对应供应商版，进入右上角“…”菜单选择“添加到电脑桌面”。不猜测 URI、不搜索买家版或其他同名程序。2026-10-07 已补建寻梦快捷方式，另外两者使用现有快捷方式。

登录步骤：微信未登录时由现场操作者扫码登录；小程序登录失效时由操作者在官方登录页完成密码/验证码或微信确认，再回到首页。采集器复用恢复后的登录态，下一次运行继续；不会读取、保存、代填密码或验证码，不自动申请权限。此次三平台现场均复用已有有效登录态，没有为了验证失效分支主动退出登录。

初次打开若有公告遮挡首页，操作者先查看公告并返回首页；采集器遇到“点击查看”启动公告会返回 `STARTUP_NOTICE_REQUIRES_OPERATOR`，不点击被遮挡的销售入口。本轮首次寻梦公告由交互工具只读查看并返回，之后两次独立重新打开未再次出现该公告。

从仓库根目录执行（PowerShell 7）：

```powershell
$env:PYTHONIOENCODING = 'utf-8'
.venv/Scripts/python.exe scripts/run_uia_sales_recorder.py run --config config/uia_sales.example.json
.venv/Scripts/python.exe scripts/run_uia_sales_recorder.py run --config config/uia_sales.example.json --platform xunmeng
.venv/Scripts/python.exe scripts/run_uia_sales_recorder.py summary --config config/uia_sales.example.json
.venv/Scripts/python.exe scripts/run_uia_sales_recorder.py summary --config config/uia_sales.example.json --platform mayi --since 2026-10-01 --until 2026-10-07
```

本地配置可复制为 `uia_sales.local.json`（已忽略），然后修改输出目录。路径相对配置文件目录解析；仓库内输出只允许 `data/uia_sales/`，也可指定仓库外的本地 NTFS 目录。不支持不能原子创建硬链接的存储位置。

| 配置 | 支持范围 |
|---|---|
| `platforms` | 顺序执行的启用平台字典：`mayi`、`xunmeng`、`jincheng`；删除键即可停用该平台 |
| 蚂蚁范围 | `displayed`：订单管理实际所选日期，不自动改成今日，不推断 trade_date |
| 寻梦范围 | `今日`、`昨日`、`近7天`、`近30天`、`近3个月` 或 `displayed` |
| 锦成范围 | `今日送货`、`明日送货` 或 `both`，渠道固定自营。`both` 顺序采两个实际送货日，每档各自确认工作台起止。旧 `displayed` 配置可用于查询归档，现行采集要求显式范围。历史诊断使用下方 `scan-jincheng closing --delivery-date`。 |
| `output` | 独立本地输出目录；例配置为 `../data/uia_sales` |
| `timeout_seconds` | 每平台 5～300 秒，包含子进程启动；默认90秒 |
| `interval_minutes` | 1～1440 分钟，默认30；仅供模板/新鲜度判断，不自动安装任务 |
| `start_time/end_time` | 上海时区的日内运行时段，默认00:00～23:59；结束必须晚于开始，不跨午夜 |

输出：

- `runs/<platform>/<上海日期>/<时刻>_<随机ID>.json`：每次尝试独立追加。包含 run/record ID、平台与查询范围、起止时间、程序源码摘要、触发来源、SUCCESS/PARTIAL/FAILED/SKIPPED、失败原因和销售视口。
- `exports/sales_<随机ID>.csv`：UTF-8-SIG，可用 Excel/WPS 打开。导出使用新文件名，不覆盖已打开的工作簿。
- `.tmp` 临时文件不参与历史读取；快照完整序列化、fsync 后以不覆盖方式原子发布。中断后重新运行即可，不续做旧 UI 导航。

`PAGE_HEADER` 是页面原值；`DISPLAYED_ROW` 是该视口销售行；`VIEWPORT_ROW_SUM_ONLY` 仅是同一视口、相同单位的可读行加总。三者不能互相替代，也不能跨视口、跨快照或跨平台再相加。没有稳定身份的多屏保留原始视口，标记 PARTIAL，不按同名同数量去重。金额只保留页面直接提供的字段，订单单价不乘数量冒充成交额。

CSV 同时显示最近尝试、最近状态、最后一次取得数据的时间和新鲜度。PARTIAL 可作为最近可用采样，仍保留其限制；失败不改写旧事实，超过两倍建议周期标为 STALE。`--since` 和 `--until` 过滤采集日期。`summary --platform jincheng --delivery-date YYYY-MM-DD` 可按锦成送货日导出。损坏 JSON 跳过并计入 `corrupt_records`。

### 锦成送货日与午夜边界

相对选项由平台解释。Reader 先核对另一档，再回读请求档，要求两个页面日期相邻、方向与标签一致，并落在上海时间当前或相邻自然日的合理范围。同轮第二档还须与第一档已确认的日期一致。采样过程中跨过自然午夜时拒绝该次结果，剩余相对日期请求记录为跳过，下轮重新读取。JSON 保存请求范围、已确认送货日和对照日期。CSV 的 `requested_delivery_date` 是通过页面证据绑定的目标，`delivery_date` 是实际读到的日期。失败记录可保留已证实目标和原因，实际日期与数量留空。

平台将同一送货日从「明日送货」切到「今日送货」后，两次读数归入同一日期的采样历史。最近结果按送货日独立维护，JSON 摘要见 `latest.jincheng.delivery_dates`。历史保留每次采样与部分性，汇总不加总不同采样的累计。原来按平台的最近状态仍在，用于整个采样器的运维；CSV 中锦成的最近状态与新鲜度按该行送货日查找。

这项日期归档沿用项目对来源日期、同范围累计和历史日结的处理。锦成的销售日窗口、两页是否覆盖同一累计、午夜是否接管尚需现场确认；工作台上的17:55提示用于补证线索。锦成源仍是销售统计自营汇总，当前保留为采样记录。

2026-11-19 01:32（上海时间）首次独立运行分别得到 `CHANNEL_SELECTION_UNCONFIRMED` 和 `REQUESTED_RANGE_MISMATCH`。实机复核显示「今日送货」仍为11月18日，「明日送货」为11月19日；今日空态文案带省略号。旧实现按自然日推断目标，另未识别该空态。修正后于01:37～01:38同轮复测，11月18日自营稳定空态为 `SUCCESS`，11月19日自营两条非空行合计与页头一致，因无尾标为 `PARTIAL`。两份 JSON 与按日查询导出的两份 CSV 一一对应，均保存于 Git 外实机证据目录。28项定向测试通过。此次复测证实凌晨两档尚未按自然日切换，具体切换时刻、同日累计接管和逐笔成交完整性仍待各自验证。

## 定时模板与启停

默认仅生成禁用状态模板，不自动注册或启用：

```powershell
.venv/Scripts/python.exe scripts/run_uia_sales_recorder.py task-template --config config/uia_sales.example.json --user "$env:USERDOMAIN\$env:USERNAME" --out data/uia_sales/task.xml
```

模板绑定生成时的 Python、仓库和配置绝对路径，使用 `InteractiveToken`、最低权限、`IgnoreNew`，不唤醒、不补跑错过时段。搬动目录或解释器后重新生成。模板内 StartBoundary 带 `+08:00`，CLI 也按 Asia/Shanghai 检查时段。

现场授权并明确停止其他 UI 自动化后，由现场操作者或获授权实施者在任务计划程序导入 XML，检查用户、路径、时间和禁用状态，然后启用。也可在 PowerShell 7 使用以下明确操作：

```powershell
Register-ScheduledTask -TaskName 'PRA-MP-RO1' -Xml ([IO.File]::ReadAllText((Resolve-Path 'data/uia_sales/task.xml'), [Text.Encoding]::UTF8))
Enable-ScheduledTask -TaskName 'PRA-MP-RO1'
Disable-ScheduledTask -TaskName 'PRA-MP-RO1'
Stop-ScheduledTask -TaskName 'PRA-MP-RO1'
Unregister-ScheduledTask -TaskName 'PRA-MP-RO1' -Confirm:$false
```

暂停新触发用 Disable；停止本次采样用 Stop 或手动 CLI 的 Ctrl+C。退出仅终止本工具子进程，不终止微信或其他应用。卸载任务不删除快照。一次性现场验收可生成短周期模板，记录至少两个实际调度 run_id、任务计划日志、对应 JSON/CSV；验收结束禁用/移除临时任务。

## 桌面、安全与故障处理

受支持方式是专用交互桌面，或负责人已明确停止其他 UI 自动化后的受控窗口。Queue 为空、错峰或旧心跳消失都不证明桌面可用。扫描期间操作者不要切换焦点。失焦、锁屏或会话断连会结束当前轮并为剩余平台保存跳过原因；下一轮从已登录窗口重新开始。

本工具只导航首页/工作台、订单管理/销售统计、时间范围/自营筛选，并在确认的销售区域滚动读取；没有平台写 Executor。窗口缺失、树缺失或无法确认筛选时失败，不猜测按钮、不读取登录输入、不自动登录或获取权限。

| 原因 | 负责者与下一步 |
|---|---|
| `WINDOW_MISSING` / `DESKTOP_SHORTCUT_MISSING` / `LOGIN_REQUIRED` / `PERMISSION_DENIED` | 按上节创建同名桌面快捷方式、恢复登录或现有权限；下轮重读，不自动申请权限 |
| `FOCUS_CHANGED` / `DESKTOP_UNAVAILABLE` | 操作者恢复无竞争交互桌面后，再运行或等待下轮 |
| `RECORDER_BUSY` | 当前轮/导航进程负责完成或退出；新轮跳过，不积压重试 |
| `SCAN_TIMEOUT` | 父进程停止并确认自有子进程退出后才扫描下一平台；下轮重试 |
| `CHILD_STOP_UNCONFIRMED` | 结束本轮，不继续导航；开发者检查本工具进程边界，不能改主系统锁 |
| `CHANNEL_SELECTION_UNCONFIRMED` | 锦成选中态及逐行自营标记/页头与渠道数量关系均无法确认，保留失败；不把点击成功冒充自营事实 |
| `SEARCH_FILTER_PRESENT` / `SEARCH_SCOPE_UNAVAILABLE` | 操作者清空搜索；若仍失败，开发者检查对应页面的搜索控件布局 |
| `SALES_FIELDS_UNAVAILABLE` / `RANGE_UNCONFIRMED` | 没有取得可确认销售字段或范围；开发者补采样兼容，不能登记该平台已完成 |
| `UIA_DEPENDENCY_MISSING` | 在运行解释器安装已固定可选依赖 |
| 命令失败 / 磁盘或导出失败 | 检查本地目录和空间；已经发布的 JSON 保留，summary 可重建 CSV |

本地 round mutex 只阻止本工具的多入口重入。导航子进程另持 navigation mutex，父进程以 Windows Job 的 KILL_ON_JOB_CLOSE 管理它；子进程取得父进程 GO 信号前不导入 SDK、不导航。父进程必须先把子进程加入 Job 才放行。父进程异常退出时 Job 终止子进程；重启入口还需取得导航 mutex，避免旧子进程短暂存活时重叠。实现依据：[Microsoft Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)。它不宣称与未接同一互斥的 ShadowBot/F1/F2 可以安全共存。

## 主项目接入与来源

| 文件 | 职责及未来接入 |
|---|---|
| `app/adapters/uia_sales.py` | 纯数据与三平台解析，保留原始范围/状态，不导入 Runtime 模型 |
| `app/adapters/windows_uia_readonly.py` | 最小公开 SDK 桌面读取实现；Selector 属于平台边界，后续 Reader 复用此处 |
| `app/adapters/windows_sales_readers.py` | 固定平台读取路径，返回可序列化采样；主项目可直接复用，不绑定 CLI/文件/定时器 |
| `app/uia_process.py` / `uia_sales_child.py` | 独立工具的生命周期和进程组合，后续接入由宿主统一安排 |
| `app/uia_sales_recorder.py` / CLI | 采样持久化、查询、CSV 和任务模板；主项目接管后按实际消费者退役 |

规划基线 `main@aaa93497ea2862fc80d303be2aeafc65227d943b`；F2 源码已在本地核验 `4c8ce4c77adb100dc0525a71ad3aba7fbb76ea03`。桌面检查、窗口/节点遍历、焦点保护从其 `mayi_huatuan_windows_uia.py` 最小提取适配；蚂蚁订单字段顺序复用该提交 `mayi_huatuan_uia.py` 与测试布局。没有复制 F1/F2 宿主、claim/lease、冻结交易日、完整采集资格或经营模型。

F2 的正式 Reader 会绑定请求交易日、完整性与经营 Capture，不适合直接承载本任务“旧日期照实记录、保留订单状态、允许部分视口”的输出。因此保留最小采样适配，不拷贝正式 importer/累计资格算法。共用 Windows 能力在本分支只有一份；F2 分支未被修改。后续 F2/主服务整合负责人需把重叠基础能力收敛到这一共用实现或当时选定的单一实现，不能长期维护两个平台驱动副本。

寻梦/锦成基于探索 `756454279c2253a4e56b249949dd038326fdb924` 的 X16、E08/E09；报告没有原始采集包。本轮现场增量确认：寻梦时间范围位于 disabled Edit 的 Value，统计单位由表头给出；锦成渠道/日期快捷标签带数量后缀，行数量为 `*N`，单位由总扎数表头给出。锦成没有可靠 SelectionItem 时核对每行“自”标记、自营标签数量与页头总扎数，保留页面范围，不宣称获得平台会话证明。空态需明确空态文字、绑定范围和连续稳定读取（无终点时至少3.2秒），不把无行/加载失败当零，也不据此宣称全平台订单完整性。

本期新增记录元数据是为了避免旧日期冒充当前、失败覆盖成功、累计重复相加；新增 OS 隔离是为了避免重复启动或父进程中止后残留导航。现有 Runtime Task/Queue 锁不覆盖这个独立入口，不能承担这些职责。没有新增数据库、经营字段、业务状态机或服务。

主服务接入时按平台复用 Reader/解析或适配 `schema_version=1` 快照。接入负责人完成同范围采集验证后停用相应独立定时平台项，删除替代的 CLI 包装、配置和无人消费代码，保留历史快照。若保留人工导出入口，记录实际消费者与用途。同桌面不同时启用未隔离的两套调度；独立文件不能成为正式 authority 的隐式 fallback。F3/S3 完成标准不变。

## 本轮验证交接

定向文件为 `tests/test_uia_sales_readers.py`、`tests/test_uia_sales_recorder.py`、`tests/test_uia_sales_process.py`。只替换外部 UI，真实执行解析、快照发布与 CSV。Windows 生命周期用真实自有进程验证，不触碰销售窗口。寻梦/锦成夹具由探索结论构造，明确不是实读包。

首次定向运行：22 passed / 1 failed，8.94 秒。失败为超时用例将 Python/pytest 子进程启动预算设为0.8秒，进程尚未写入 PID 就被终止；调整该用例为3秒，生产采集超时仍按配置5～300秒。后续结果在本节追加。

整改后的同范围验证：23 passed，11.43秒。后续现场布局适配另行定向复验，不能把此前结果用于未运行过的新布局代码。

现场授权于本聊天明确取得：三平台指定只读页面、约30分钟受控桌面、临时1分钟定时两次，结束移除任务；用户确认其他 UI 自动化已停止。随后用户要求补齐打开/登录步骤。真实快照只保存在忽略目录 `data/uia_sales`，不提交真实经营记录、窗口树、快捷方式参数或截图。

已发现并修正首页与统计页同名文本、Page-Frame 外部底部导航、只读筛选值、带数量的渠道标签。早期 `FOCUS_CHANGED` 中包含初次 SetForegroundWindow 失败，已复用 F2 的一次 SetFocus 初始激活回退；开始扫描后失焦仍立即停止，不反复抢焦点。失败记录原样保留，不追认成功。

现场布局适配后，读取与记录两个文件23 passed（1.82秒）；最终增加启动公告保护及蚂蚁原始“货架号待生成”状态、下单时间、直接单商品合计后，读取文件14 passed（0.19秒）。记录10项、进程4项未受最后解析增量影响，复用有效证据；并非运行了全量 Gate。目标文件 Ruff、严格 UTF-8 与 diff 检查通过。

| 现场证据 | 实际结果与边界 |
|---|---|
| 独立整轮 `63427e5c6c2b4d2f8e4bb80ce329cc8d` | 三平台顺序读到 JSON/CSV；蚂蚁与寻梦 SUCCESS，锦成 PARTIAL |
| Windows 定时 `ca6fd6ea59174b1fa495c82f8241a4f4`、`ae43e01062ca4ef5afca6ecabc9dedbc`、`e3c9d8d32e6c40bcb764be22e496b725` | 18:01:38、18:02:38、18:03:39 三次实际触发；重复区间包含末端触发，因此实际为3轮。9份平台快照，顺序起止时间无重叠；每轮均2个SUCCESS、1个PARTIAL |
| 定时清理 | 18:04:33 已确认任务移除、自有采集进程0；没有留下30分钟生产定时项。最后完成轮的任务计划退出码0 |
| 寻梦自动重新打开 `c8634afa19a545dfb806a35256ebdcd0` | 关闭小程序窗口后，独立 CLI 使用桌面快捷方式重新打开、等待首页、复用登录态、导航并保存今日明确空态；SUCCESS |
| 最终整轮 `e02fb9856c8047e7a4a1dd008896469d` | 18:08:45～18:09:23 再次取得三平台记录；蚂蚁保留原始状态、下单时间及单商品订单直接金额。锦成仍为PARTIAL，缺终点不冒充完整订单 |

定时运行源码摘要为 `ca4216c20298c1db60e69d620776d791c5c18eeae5ae8b7b29a1877ba589f4fe`；最终整轮为 `d5a9a14622003eba29e22dede412e68e311332d5a1a99952b5fbf1836bc8b5e2`。二者之间仅上述解析/启动公告保护变化；定时/进程/持久化代码未变，定时证据不冒充最后解析版本的单独重跑。摘要由6个运行模块内容生成，每份快照自行携带；真实路径及逐轮时间保存在忽略目录 `data/uia_sales/acceptance-evidence.json`。

第一次任务注册已明确失败：UTF-8 XML 声明经 Windows 字符串接口传入时“无法切换编码”，当时任务未创建。文件经严格 UTF-8 解码确认正常后，模板改为不指定编码的 XML 声明（文件仍显式 UTF-8），以 XML 根元素字符串成功注册。这个失败保留，不写成尚待验证。

目前不宣告全平台订单完整性、Implementation Review 或 Stage Goal PASS。RO-01/04/06 有独立文件链、实际调度及直接进程证据；RO-02 有三平台实读，但寻梦现场只有今日明确空态，非空行仍为合成覆盖；RO-03 有当前范围/单位/蚂蚁状态与锦成部分性证据；RO-05 的超时停止/下一平台继续由真实进程测试和隔离文件链组合证明，未人为制造平台权限事故、主动注销登录；RO-07/08 的只读入口、运行恢复说明与接管责任已交付，未验证长期无人值守或与主系统自动化共存。
