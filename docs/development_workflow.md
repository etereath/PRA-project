# 开发执行参考（HOW）

角色：Developer Workflow / HOW。本文给出接口适配、UIA 跨平台兼容、定向测试、CI 故障排查、文档校验与本地提交流程的标准操作步骤。范围与治理判断见 [开发范围与效率治理](pra_development_scope_and_efficiency_governance.md)，架构与多 Agent 并行契约见 [多 Agent 开发规格说明](agent_development_spec.md)，硬权限以根级 [AGENTS.md](../AGENTS.md) 为准。

---

## 1. 修改服务接口、DTO 或持久字段

1. 先在 `app/`、`scripts/`、`tests/` 搜索目标符号的全部定义与直接引用。
2. 保持**业务逻辑沉在 `app/services/*`、视图转换留在 `app/operations_web/*`、UI 控件定位留在 `app/adapters/*`** 的分层边界，避免为省事把业务判断塞进 HTML 渲染或 UIA 脚本。
3. 一次性同步生产 caller 与直接受影响的测试 fixture / 断言，保持原有业务安全不变量（不靠放宽断言碰绿）。

---

## 2. 新增平台 UIA 模块或跨平台代码的必检项

由于 Core CI 同时运行 `Windows Core` 与 `Linux Core`（`ubuntu-latest`），每次新增或修改 Windows UIA 相关模块时必须满足以下两点：

1. **Linux 导入与测试收集安全**：
   - `app/` 下的模块顶层不得无条件调用 `ctypes.WinDLL("kernel32")`、`msvcrt` 或无保护导入仅限 Windows 的第三方包（如 `uiautomation`、`comtypes`）；应在运行期入口检查 `sys.platform == "win32"` 或延迟导入。
   - 强依赖真实 Windows 内核句柄/进程的专项测试须标注 `pytest.mark.skipif(sys.platform != "win32", ...)`，或核对 `scripts/run_linux_core_tests.py` 的收集范围，防止 `Linux Core` 在收集阶段崩溃。
2. **发行物打包白名单合规**：
   - 新增非 `app/` 目录（如顶层配置、工具目录）时同步检查 `MANIFEST.in` 的 `prune` 规则，确保 `python -m build --no-isolation` 后通过 `python scripts/verify_packaging.py --scan-dir app --scan-dir shadowbot`（未知 wheel/sdist 成员或疑似明文凭据均会导致 CI 失败）。

---

## 3. 定向验证怎么跑

按“最小复现/契约断言 → 实现修改 → 直接单测与一级依赖 → Ruff 检查”执行（默认不超过 4 个测试文件且不超过 2 分钟）：

```powershell
# 定向运行目标测试文件或用例
.\.venv\Scripts\python.exe -m pytest -q tests/test_target_module.py

# 对修改过的 Python 文件运行静态检查
.\.venv\Scripts\python.exe -m ruff check app/services/target.py tests/test_target_module.py
```

- 涉及授权、持久交接、事务、写锁、`UNKNOWN` 恢复或日结记账时，必须使用临时 SQLite Runtime 数据库覆盖真实持久化与重启路径。
- 注意沙盒差异：若个别用例调用 `os.link()`（如 `test_uia_sales_recorder.py` 的原子硬链接发布）在受限沙盒内报 `WinError 5`，属于沙盒对 `CreateHardLinkW` 系统调用的限制，不要为此破坏业务层的防覆盖设计。

---

## 4. CI 失败怎么定位

1. 核对失败 Run 绑定的提交 SHA、Job（`Windows Core` / `Linux Core`）与本轮改动相关性。
2. 先读取首个失败步骤与首个相关 traceback，区分：**跨平台导入泄漏、打包 allowlist 越界、时序/整秒精度边界、真实业务回归、或已证实的外部 Runner 故障**。
3. 修复代码/测试缺陷后在本地跑通原失败用例与直接回归；Agent 不得在未获用户明确授权的情况下主动触发远端完整 CI 重跑或本地全量 `pytest`。

---

## 5. 文档修改与编码校验步骤

1. **显式编码规范**：普通源码、Markdown、TOML、JSON 统一使用 **UTF-8（无 BOM）**；导出给人工查看的 CSV/TSV 使用 `UTF-8-SIG`；`.bat` 脚本使用 `ASCII + CRLF`。在 Windows PowerShell 中禁止用默认 `>` 重定向覆盖含中文的 UTF-8 文件（默认会写成 UTF-16LE）。
2. **中文回读与链接检查**：每批新增或重写的中文文档必须通过工具回读或 Python `encoding="utf-8"` 严格解码校验，核对相对 Markdown 链接目标存在且未指向已移走路径，并执行 `git diff --check`。
3. **严守防膨胀纪律**：遵循 [治理规范 §6](pra_development_scope_and_efficiency_governance.md#6-文档治理策略强制防膨胀与防漂移)，不在计划文档追加调试日记，不在无实质阶段/能力/blocker 变化时机械修改 `docs/project_current_status.md`，绝不触碰 `docs/evidence/task12|13/` 原字节。

---

## 6. 新增或扩大 Blocker：先提交 Proposal

实现任何会阻断无共享风险 SKU、整个平台写队列、跨平台操作或 `READ_ONLY / Recovery / RECONCILE` 的 blocker 前，必须先停工并向负责人提交简短 Proposal：

```text
Trigger: 触发条件
Concrete accident if not blocked: 不阻断会在家庭农场发生的真实具体事故
Affected scope: 受影响平台 / SKU / 动作范围（不含多账号维度）
Why Task/SKU/action-level isolation is insufficient: 为何单任务/单品级锁不足以防范
Blocked vs Allowed operations: 阻止哪些写动作，保留哪些只读采集/对账/人工恢复入口
Release path: 自动释放条件与管理员一键恢复路径
```

未经负责人明确批准，不得落地扩大作用域的 blocker 或新建平行状态机。

---

## 7. Commit / Push 组织纪律

1. 提交前运行 `git status --short` 与 `git diff --stat`，确认暂存区仅包含本轮目标文件，无 `.sqlite3`、本地配置、临时目录或未脱敏样本。
2. 本地允许按逻辑单元生成清晰的原子 commit；**仅当阶段状态、平台能力矩阵或 blocker 发生实质变化时**才在同一交付中同步 `docs/project_current_status.md`（不再要求每次微小 push 或纯文档润色都改状态页）。
3. 未获用户明确的推送/合并指令前，仅完成本地验证与本地提交（或工作区交付），不擅自执行 `git push`、创建/合并 PR 或操作本机正式服务。
