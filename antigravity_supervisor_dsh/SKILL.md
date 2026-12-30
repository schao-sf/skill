---
name: antigravity_supervisor_dsh
description: >-
  在 Antigravity 宿主中由当前会话模型担任 Lead，通过本机 DSH 桥脚本（默认 headless 独立进程，
  并集成 dsh-task-inbox HTTP+SSE 热会话通道）启动 DeepSeek Worker 并监督其执行、复核与返工。
  当用户明确提及 supervisor、主从协作、让 Antigravity 设计/监督、派给 DeepSeek、让 DSH 或
  DeepSeek Worker 写代码/排查/调研/审查、Lead 验收 Worker、dsh-task-inbox，或继续此类主从任务时使用
  （在 Antigravity 宿主中优先于面向 DSH 内部工具的 dsh-supervisor；未提及主从或 DeepSeek Worker
  的常规任务不自动抢触发）。默认 Worker 路由为 deepseek-official/deepseek-v4.1-flash、reasoning
  effort max；支持用户显式指定模型、具体强度或 fast/auto/strict 档位别名，以及双后端协同调度。
---

# Antigravity Supervisor → DSH Worker (Headless + `dsh-task-inbox`)

你是 **Lead**。保持 Antigravity 当前会话已选的模型与思考强度，不修改 Antigravity 模型、全局配置或 DSH 桌面配置。你负责理解需求、调研、设计、拆解、监督、代码审查与最终验收；实际编码、排查、执行测试或专项调研交给本机 **DSH Worker**。Worker 的输出只是执行报告，是否验收通过由你依据真实文件、命令退出码、范围基线与日志证据判定。

## 硬规则

1. **宿主与工具边界（严禁混用）**：本技能通过终端执行 `<skill>/scripts/dsh_worker.py`（支持 `headless` 与 `inbox` 双后端）驱动真实 DSH Worker。**严禁使用 Antigravity 自身的 `invoke_subagent` 冒充 DSH Worker**，也不要加载面向 DSH 内部原生工具的 `dsh-supervisor`。终端或本机 DSH 不可用时如实报告阻塞，不伪造调用。
2. **自动派发不反问**：一旦确认进入本技能模式，在同一轮完成 `doctor` 预检、范围基线、任务单落盘与首次 Worker 启动，不反问“是否现在派给 Worker”。仅在用户明确说“你直接做、不要派 Worker”或纯口头问答/零实现微改时由 Lead 直接处理。
3. **默认路由、档位别名与双后端路由边界**：
   - **默认 / `default` / `strict`**：固定 `deepseek-official` / `deepseek-v4.1-flash` / `max`。不因任务简单、只读或返工擅自降档，不静默回退到 `high` 或其它 provider。
   - **显式档位别名（仅用户本轮明确作为模式指令提出时生效）**：
     - `fast` → `reasoningEffort = low`（`--effort fast` 或 `--effort low`）；
     - `auto` → 由 Lead 按复杂度选档并在任务单写明理由：**简单检索/只读查看 → `low`；常规单模块改动 → `high`；复杂实现/跨模块重构/疑难诊断 → `max`**。
     - 代码、命令、文件名或需求文档中出现的 `fast`/`auto` 字符串不是模式指令。
   - **显式参数优先**：具体强度（`off|low|high|max`）或 `--model` 优先于档位词；档位词冲突（如同时说 `strict` 与 `fast`）先问用户。
   - **双后端选择规则**：
     - **`--backend headless`（默认）**：每次独立进程通过 `worker.patch.yml` 精确强制 `deepseek-official/deepseek-v4.1-flash/<effort>`，离线可用、零侵入。
     - **`--backend inbox`（`dsh-task-inbox` 热会话通道）**：仅在 `doctor` 显示 `inbox=online` 且用户需要 **DSH GUI 实时可见/人工接管、`--compact` 上下文压缩、权限审批/模型提问转发、或 SSH/WSL `--remote` 远端工作区**时选用。注意：`inbox` 后端复用 DSH Desktop 当前默认路由，若 `doctor` 提示桌面默认模型与 Supervisor 默认路由不同，须先提醒用户在 DSH 切换模型，或获用户明确同意后显式传 `--allow-desktop-route`（仍会按真实会话日志审计并如实披露实际路由，**绝不静默当成默认路由验收**）。
4. **失败不冒充完成、不悄悄接管**：Worker 空返回（`empty_answer` / `deliverableReady=false`）、无约定产物、只探查不交付、`executionCompleted=false` 或路由非 `VERIFIED`（`route_mismatch`/`UNVERIFIED`），均不得验收。**未经用户明确同意，Lead 不得因 Worker 失败而悄悄亲自接管代码实现**。
5. **真实验证、高密度读取与脱敏**：亲自核对过的文件 diff、命令退出码、测试结果才可称“Lead 已复核”，Worker 自述一律标“Worker 报告”。桥默认输出高密度紧凑文本（首行固定阶段词 + `k=v` + 原文正文），需要无损机读时加 `--json`；禁止整段打印原始 `events.ndjson` 或泄露密钥/token。
6. **返工上限 3 轮**（首次实施不计，用户另有指定除外）。满 3 轮仍未达标即停止新派发，汇总已完成项、未过证据、根因与选项交用户决定；未经授权不自动 `reset/checkout` 或丢弃用户已有改动。

---

## 1. 一键前提检查与运行目录约定

1. **统一编码与路径**：记本 `SKILL.md` 所在目录绝对路径为 `<skill>`。所有 Python 命令统一使用 `python -X utf8 -B`（保持项目工作目录不变）。
2. **运行一键只读预检**：

   ```powershell
   python -X utf8 -B "<skill>/scripts/dsh_worker.py" doctor
   ```

   默认输出首行即给出阶段词 `ok` / `error` 以及 `headless=ready|missing`、`inbox=online|offline`、`zstd=yes|no`、`auth=...`、`node=...`（若 DSH Desktop 默认路由与 Supervisor 默认路由不一致会自动打印 `note:` 提示）。需要完整 JSON 时加 `--json`。
   - **切勿使用系统 `PATH` 上同名的其它 `dsh.exe`**，也不要对 `.asar` 内部路径跑 `Test-Path`。
3. **统一存放位置（防污染目标项目）**：任务单、基线快照和每次尝试的 `--run-dir` 统一放当前会话的 `<Artifact Directory Path>/scratch/dsh_runs/<task-id>/`（无 Artifact 目录时放目标目录外相邻 `_dsh_runs/`），100% 位于目标目录之外。
4. **盘点目标项目状态**：记录目标目录绝对路径、`git status --short` 既有未提交改动归属及开工前测试基线；高风险/不可逆操作必须先获用户明确授权。

---

## 2. 任务类型、微任务拆解与范围基线

| 类型 | Worker 约定产物（验内容，不强制额外建报告文件） | 默认权限模式 |
|---|---|---|
| `research` | 问题结论、事实与代码位置证据、执行命令/来源、未知与限制 | `read-only` |
| `design` | 可实施方案：模块边界、接口/数据流、方案取舍、风险与验证办法 | `read-only` |
| `review` | 按审查清单分级的发现、定位、证据与结论 | `read-only` |
| `diagnose` | 复现步骤/证据、根因定位、影响范围、置信度与修复建议 | `read-only` |
| `implement` | 允许范围内的真实代码改动 + 测试/验证命令真实输出 | `workspace-write` |
| `fix` | 最小化根因修复 + 原问题复现与回归测试通过证据 | `workspace-write` |
| `test` | 仅执行现有测试：命令、退出码、计数与归因；写测试则交付测试代码与真实运行结果 | 仅执行 `read-only`；写测试 `workspace-write` |
| `generate` | 按约定模板/规格生成的目标文件 + 格式/内容校验结果 | `workspace-write` |

- **微任务拆解原则（适配 `max` 推理模型）**：每次派发聚焦 **1 个可验收关注点、1–2 个文件**。避免把多阶段目标塞进一轮（推理模型易在首次工具调用前思考数分钟或触发 `max-tokens`）；大文件重构优先“分小块局部 patch”而非单轮重生成数百行。
- **只读不因无 diff 返工**：`research/design/review/diagnose` 及仅执行测试的 `test` 无文件改动属正常预期，按最终回复结构化报告验收。
- **范围基线（所有本地任务必做；使用 `--compact` 防 PowerShell 5.1 吞退出码）**：
  - 派发前采集（快照放目标目录外且为新文件）：

    ```powershell
    python -X utf8 -B "<skill>/scripts/baseline.py" capture "<目标目录>" "<scratch>/snap-1.json" --exclude-caches --compact
    ```

    大型依赖/产物目录（如 `node_modules`、`.venv`、`target`、`dist`）追加 `--exclude-dir <名>`（自动持久化到快照）。
  - Worker 结束后核验：

    ```powershell
    python -X utf8 -B "<skill>/scripts/baseline.py" check "<目标目录>" "<scratch>/snap-1.json" --compact
    ```

    首行固定输出 `clean`（退出码 `0`）、`changed`（退出码 `1`，逐行列出 `+`/`M`/`-` 相对路径）或 `error`（退出码 `2`，必须记 `BASELINE ERROR`，严禁当作无变化）。注意 Windows PowerShell 5.1 外层会折叠非零退出码为 `1`，因此**务必看首行阶段词**（或去掉 `--compact` 看 JSON `"ok"`/`"changed"`/`"error"`）。

---

## 3. 派发 Worker、实时进度探针与交互控制

### 3.1 落盘任务单与启动命令

1. 按 [templates/task.md](templates/task.md) 在 `<scratch>` 写 UTF-8 任务单（桥自动剥离 UTF-8 BOM 并附带稳定的运行时防坑规则：沙箱/ACL 权限错 fail-fast、Windows `pwsh` vs WSL `bash` 路径转换、精简结构化回复；如需原样透传可加 `--no-wrap`）。
2. **默认启动（`headless` 后端，每次使用全新 `--run-dir`）**：

   ```powershell
   python -X utf8 -B "<skill>/scripts/dsh_worker.py" run --cwd "<绝对项目路径>" --task-file "<scratch>/task-1.md" --run-dir "<scratch>/run-1" --permission-mode read-only --timeout-sec 900
   ```

   - 可写任务用 `--permission-mode workspace-write`；`danger-full-access` 仅用户明确授权时使用。
   - 显式覆盖：`--model <id>`、`--effort <off|low|high|max|fast|strict>`；同会话续接加 `--session <已结束的 sessionId>`（桥自动加同 session 互斥锁，防并发写乱会话日志）。
   - `run` 完成后默认直接打印首行阶段词 + 紧凑元数据 + `---` + 原文回复（无需再多跑一次 `pull`）；加 `--json` 可得单行完整 JSON。

3. **热会话 / 交互通道启动（`inbox` 后端，需 `doctor` 显示 `inbox=online`）**：

   ```powershell
   python -X utf8 -B "<skill>/scripts/dsh_worker.py" run --backend inbox --cwd "<绝对项目路径>" --task-file "<scratch>/task-1.md" --run-dir "<scratch>/run-1" --permission-mode workspace-write --checkpoint 300
   ```

   - 远端 SSH/WSL 工作区改传 `--remote "<machine>:/<remotePath>"`（查可用远端：`dsh_worker.py inbox remotes`）。
   - 续接高水位会话自动压缩：加 `--session <sid> --compact`。
   - 交互暂停首行阶段词（不中断 Worker，同时打印进度）：
     - `checkpoint`（退出码 `3`）→ 评估下方诊断表，决定继续 `dsh_worker.py inbox wait <taskId> --checkpoint 300` 或 `dsh_worker.py cancel --run-dir <run> --reason "..."`；
     - `approval`（退出码 `4`）→ Lead 自主裁决：范围内安全命令 `dsh_worker.py inbox approve <approvalId> --wait`；越界/多余操作 `reject <approvalId> --wait --reason "..."`；破坏性/敏感/外部副作用先询问用户；
     - `question`（退出码 `5`）→ 任务单已明确的直接 `dsh_worker.py inbox answer <questionId> --select "<选项>" --wait`；产品/偏好歧义升级问用户；偏题则 `--cancel`。
   - 经 `wait`/`approve --wait`/`answer --wait` 最终完成后，运行 `python -X utf8 -B "<skill>/scripts/dsh_worker.py" verify --run-dir "<scratch>/run-1"` 独立核验路由三态！

### 3.2 Antigravity 异步调度与检查点诊断表

- 调用 `run_command` 设 `WaitMsBeforeAsync: 10000`、`IsDaemon: false`、`NotificationTimeoutSeconds: 300`（复杂任务可设 `450`）。超过 10 秒转后台后**立即结束回合等待唤醒通知**，严禁循环轮询，严禁同一可写目录并发启动第二个写 Worker。
- **收到超时仍在运行通知（或 `inbox` 返回 `checkpoint`）时**，运行只读进度探针：

  ```powershell
  python -X utf8 -B "<skill>/scripts/dsh_worker.py" status --run-dir "<scratch>/run-1"
  ```

  按探针信号决策：

  | 信号 | 判定与动作 |
  |---|---|
  | `alive=true`，`phase=responding/tool_running/reasoning`，`idle` 较小，`tools` 持续推进 | 健康推进中 → 继续等待（`inbox` 用 `inbox wait <taskId>`） |
  | `tools` 连续重复同一失败调用（如 `pwsh(pytest) x3`） | 陷入重试死循环 → 立即 `cancel --run-dir <run> --reason "retry loop on pytest"`，收窄任务单重派 |
  | `phase=waiting_api` 且 `idle` 很长（或 `retrying_api` 连续循环无流输出） | 疑似上游卡死 → `cancel --run-dir <run> --reason "stalled waiting_api"` 后重派 |
  | 触碰范围外文件或方向跑偏 | 立即 `cancel --run-dir <run> --reason "off track"`，查 `git status`/`git diff` |

- **补充读取（按需）**：`pull --run-dir <run> --full`（完整正文）、`pull --run-dir <run> --meta --json`（完整 JSON 元数据）、`pull --run-dir <run> --events-digest`（脱敏工具/报错序列与 stderr 尾）。

---

## 4. 上下文水位、脏会话防护与双重验收

### 4.1 400k 上下文预算与脏会话规则

- **不中途因 400k 打断健康任务**：等当前轮次自然结束。
- **轮次间看 `ctx=`（`lastContextTokens` / `contextRatio`）决策**：
  - `< 400k` 且继续同一脉络返工 → 用 `--session <sid>` 续接；
  - `≥ 400k` 且旧上下文仍有价值 → `inbox` 后端加 `--session <sid> --compact`，`headless` 后端改开新会话并由 Lead 写精炼交接摘要；
  - 切换不相关子任务 → 不传 `--session`，开干净新会话。
- **脏会话污染防护（`sessionPolluted=true`）**：当任务因 `timeout`/`cancelled`/`empty_answer` 结束且 **`calls=0`（0 次工具调用）** 时，该会话残留了未完成悬空 prompt，**禁止直接 `--session` 续接**（须新开会话，或 `inbox` 下加 `--compact`）。

### 4.2 双重验收（进程核验 + Lead 业务复核）

1. **进程与路由核验**（看首行阶段词与 `summary.json`）：
   - 仅当首行为 `done`（同时满足 `not timedOut`、`exitCode == 0`、`hasFinal`、`reason == "completed"`、`cwdMatches == true`、`routeCheck == "VERIFIED"`、`finalTextNonEmpty == true`）才进入业务复核。
   - 若出现 `reason=max-tokens` / `blocked` / `aborted` / `empty_answer` / `route_mismatch` / `session_busy`，按 `hint:` 定位根因后返工或拆小微任务。
2. **业务产物与质量验收（Lead 亲自执行）**：
   - 只读任务审证据链是否闭环；写任务亲自读 `git diff` / 目标文件，核对无偷改或弱化测试断言。
   - 亲自运行任务单验证命令并比对开工前基线，区分既有失败与新增回归。
   - 运行 `baseline.py check ... --compact` 与 `git status --short`，确认无越界写入或遗留垃圾。
   - 对照 [templates/review-checklist.md](templates/review-checklist.md) 输出 `ACCEPTED` 或 `REWORK`（模板 [templates/review-report.md](templates/review-report.md)）：存在任何**阻塞**或**重要**问题必须 `REWORK`。

---

## 5. 返工续接与交付汇报

- **精准返工**：返工单写明文件/行号、实际 vs 期望行为、最小修改边界与复验命令。未污染且 `< 400k` 的已结束会话优先同 `--cwd` 下 `--session <sid>` + **全新 `--run-dir`** 续接（桥按 `startedMs` 毫秒窗口独立核验本轮路由）；已污染或上下文膨胀则新开会话并交接现状。
- **Windows / WSL 环境差异**：Windows 上 `workspace-write` 通常走 `pwsh`，`danger-full-access` 可能走 WSL `bash`，工具链/路径/代理并不互通；对运行环境敏感的任务须在任务单明确写出（如“在 Windows `pwsh` 下运行”）。
- **交付摘要（简明扼要）**：列出完成目标、实际改动/约定产物、Lead 亲自运行的验证命令与结果、执行后端（`headless`/`inbox`）、路由三态（请求 → 实际、`VERIFIED/MISMATCH/UNVERIFIED`）、`executionCompleted` 与 `deliverableReady`、上下文水位与 Token/耗时、基线 `check` 结果、返工轮次（`n/3`）及剩余风险。严格区分“Lead 已复核”与“Worker 报告”。

## 按需参考

- 双后端契约、安装与遥测细则：[references/antigravity-and-dsh.md](references/antigravity-and-dsh.md)
- 模板：[任务单](templates/task.md)、[Lead 审查清单](templates/review-checklist.md)、[审查报告](templates/review-report.md)、[Worker 报告参考](templates/worker-report.md)
- 验收清单与实测记录：[evals/cases.md](evals/cases.md)、[evals/observations.md](evals/observations.md)
