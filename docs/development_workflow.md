# 开发执行参考（HOW）

角色：Developer Workflow / HOW。本文给出接口适配、UIA 跨平台兼容、定向测试、CI 定位、文档校验、提交流程、**实机验证窗口 SOP** 与 **UIA Fixture 脱敏规则** 的操作步骤。范围与治理判断见 [开发范围与效率治理](pra_development_scope_and_efficiency_governance.md)，硬边界以根级 [AGENTS.md](../AGENTS.md) 为准。

---

## 1. 修改服务接口、DTO 或持久字段

1. 搜索目标符号在 `app/`、`scripts/`、`tests/` 的全部定义与直接引用。
2. 保持“业务逻辑沉在 `app/services/*`、HTML 转换留在 `app/operations_web/*`、UI 定位留在 `app/adapters/*`”的三层边界。
3. 一次同步生产 caller 与直接受影响的测试 fixture/断言，保持原有业务安全不变量。

---

## 2. 新增 Windows UIA 模块与跨平台门禁

1. **Linux Core 导入安全**：`app/` 顶层不得无条件调用 `ctypes.WinDLL("kernel32")`、`msvcrt` 或无保护导入仅限 Windows 的包（`uiautomation`、`comtypes`）；应检查 `sys.platform == "win32"` 或延迟导入。依赖真实 Windows 内核句柄的测试标注 `pytest.mark.skipif(sys.platform != "win32", ...)` 并核对 `scripts/run_linux_core_tests.py`。
2. **发行物白名单合规**：新增顶层非 `app/` 目录时同步更新 `MANIFEST.in` 的 `prune` 规则，并通过 `tests/test_packaging.py` 或 `scripts/verify_packaging.py --scan-dir app --scan-dir shadowbot` 审计。
3. **Codex 配置生效前提**：项目级 [`.codex/config.toml`](../.codex/config.toml) 仅在本地 Codex 将本仓库标记为 `trusted` 时生效，否则会被静默跳过。

---

## 3. 定向验证怎么跑

默认不超过 4 个测试文件、总测试量 20% 或 2 分钟（三项任一超出先申请授权）：

```powershell
# 运行直接受影响的测试文件
.\.venv\Scripts\python.exe -m pytest -q tests/test_target_module.py

# 静态检查修改过的 Python 文件
.\.venv\Scripts\python.exe -m ruff check app/services/target.py tests/test_target_module.py
```

- 涉及授权、持久化、事务、写锁、`UNKNOWN` 恢复或日结记账时，必须使用 `tmp_path` 临时 SQLite 覆盖真实落盘与重启路径（严禁触碰工作区内 `data/runtime/pra_runtime.sqlite3`）。
- 若沙盒阻塞 `os.link()`（如 `test_uia_sales_recorder.py` 的防覆盖硬链接测试报 `WinError 5`），属于沙盒系统调用限制，不要削弱业务层的防覆盖逻辑。

---

## 4. CI 失败怎么定位

1. 核对失败 Run 绑定的 SHA、Job（`Windows Core` / `Linux Core`）与本轮改动相关性。
2. 先读首个失败步骤与首个 traceback，区分跨平台导入泄漏、打包 allowlist 越界、时序边界、真实业务回归或外部 Runner 故障。
3. 本地修复并定向验证通过；未获用户明确授权不得主动触发远端完整 CI 重跑或本地全量 `pytest`。

---

## 5. 文档修改与编码校验步骤

1. **显式编码**：源码、Markdown、TOML、JSON 统一 **UTF-8（无 BOM）**；CSV/TSV 使用 `UTF-8-SIG`；`.bat` 使用 `ASCII + CRLF`。PowerShell 中禁止用默认 `>` 覆写含中文 UTF-8 文件。
2. **中文回读与全量链接检查**：每批新增或重写中文文档后严格回读，扫描全部现役文档的相对 Markdown 链接确保 0 断链，并执行 `git diff --check`。
3. **防膨胀与证据保护**：遵循 [治理规范 §6](pra_development_scope_and_efficiency_governance.md#6-文档治理策略强制防膨胀与单一事实源)，绝不触碰 `docs/evidence/task12|13/` 原字节。

---

## 6. 新增或扩大 Blocker：先提交 Proposal

阻断无共享风险 SKU、整个平台写队列、跨平台或 `READ_ONLY / Recovery / RECONCILE` 前，先停工提交短 Proposal 获批：

```text
Trigger: 触发条件
Concrete accident if not blocked: 在 1～3 人家庭农场会发生的真实具体事故
Affected scope: 受影响平台 / SKU / 动作范围（不含多账号维度）
Why Task/SKU/action-level isolation is insufficient: 为何单任务/单品锁不足以防范
Blocked vs Allowed operations: 阻止哪些写动作，保留哪些只读/对账/人工恢复入口
Release path: 自动释放条件与管理员一键恢复路径
```

---

## 7. Commit / Push 组织纪律

1. 提交前运行 `git status --short` 与 `git diff --stat`，确认无 `.sqlite3`、本地配置、临时文件或未脱敏样本。
2. 仅当阶段、平台能力矩阵或实质 blocker 变化时同步 `docs/project_current_status.md`。
3. 未获用户明确授权不执行 `git push`、PR 合并或操作本机/`base-dev-01` 服务。

---

## 8. 实机验证窗口 SOP（防桌面焦点冲突）

在开发机或 `base-dev-01` 执行任何经用户授权的真机 Windows UIA 读/写验证前，严格按顺序执行：

1. **停宿主确认**：若目标机有常驻采集宿主（如开发机 `D:\PRA_Runtime\operating-cycle\`），先建 `stop-host` 文件并检查 `heartbeat.json` 确认 `status == "STOPPED"`；在 `base-dev-01` 上确认无冲突的 GUI 自动化进程。
2. **停影刀确认（仅开发机）**：确认 `D:\PRA_Runtime\shadowbot_queue\heartbeat.json` 为 `STOPPED` 且 `inbox/working/results` 无活动请求。
3. **隔离库与桌面锁**：验证必须使用**隔离临时 Runtime DB**（绝不直连正式库，除非本轮明确授权正式库切流），并持 `Local\PRA.Desktop.UIA.v1` 互斥锁运行。
4. **收尾与恢复**：确认自有 UIA 子进程全部退出（0 残留）、微信返回首页或已知锚点；若此前停了常驻宿主且用户要求恢复，再移除 `stop-host` 并重启对应计划任务。
5. **如实标注结论**：实机证据记录固定 commit SHA、目标机名（开发机 vs `base-dev-01`）、可观察微信/WMPF 版本与实际覆盖动作，不将单次或单平台通过夸大为长期稳定。

---

## 9. UIA 控件树 Fixture 脱敏规则（入 Git 前必检）

向 `tests/` 提交任何来自真实微信/小程序页面的 UIA 控件树、订单卡片或列表样本前，**必须完成以下脱敏**：

1. **订单与买家 PII 清除**：替换或删除买家昵称/店铺名、手机号、收货地址、真实订单号及真实下单人信息；保留结构字段（如品种、等级、扎数、金额格式、合法正整数 `purchase_sequence` 样例）。
2. **账号与配置凭据清除**：严禁保留真实登录手机号、密码、Windows Credential Manager target 名称、`applet_uri` 参数、Webhook URL、Review Token 或本机用户 UUID 路径。
3. **脱敏复核**：提交前确认 `tests/test_packaging.py` / `scripts/verify_packaging.py` 敏感信息扫描通过。
