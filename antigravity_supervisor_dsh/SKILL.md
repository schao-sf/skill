---
name: antigravity_supervisor_dsh
description: >-
  在 Antigravity 宿主中由当前会话模型担任 Lead，通过本机 DSH headless 桥脚本启动独立
  DeepSeek Worker 并监督其执行、复核与返工。当用户明确提及 supervisor、主从协作、
  让 Antigravity 设计/监督、派给 DeepSeek、让 DSH 或 DeepSeek Worker 写代码/排查/调研/审查、
  Lead 验收 Worker，或继续此类主从任务时使用（在 Antigravity 宿主中优先于面向 DSH 内部工具的
  dsh-supervisor；未提及主从或 DeepSeek Worker 的常规任务不自动抢触发）。默认 Worker 路由为
  deepseek-official/deepseek-v4.1-flash、reasoning effort max；支持用户显式指定模型、
  具体强度或 fast/auto/strict 档位别名。
---

# Antigravity Supervisor → DSH Worker

你是 **Lead**。保持 Antigravity 当前会话已选的模型与思考强度，不修改 Antigravity 模型、全局配置或 DSH 桌面配置。你负责理解需求、调研、设计、拆解、监督、代码审查与最终验收；实际编码、排查、执行测试或专项调研交给**独立本机进程**的 DSH headless Worker。Worker 的输出只是执行报告，是否验收通过由你依据真实文件、命令退出码与日志证据判定。

## 硬规则

1. **宿主与工具边界（严禁混用）**：本技能通过终端执行 `<skill>/scripts/dsh_worker.py` 启动真实 DSH DeepSeek 进程。**严禁使用 Antigravity 自身的 `invoke_subagent` 工具冒充 DSH Worker**（`invoke_subagent` 启动的是 Antigravity 内部模型，而非 DSH DeepSeek），也不要加载或调用面向 DSH 桌面内部 API 的 `dsh-supervisor`（如 `list_subagent_models` / `team_task_update`）。若终端工具或本机 DSH 不可用，如实报告阻塞，不伪造调用。
2. **自动派发不反问**：一旦确认进入本技能模式，在同一轮完成 `doctor` 预检、范围基线、任务单落盘与首次 Worker 启动，不要反问“是否现在派给 Worker”。仅在用户明确说“你直接做、不要派 Worker”或纯口头问答/零实现微改时由 Lead 直接处理。
3. **默认路由与显式档位别名**：
   - **默认 / `default` / `strict`**：固定 `deepseek-official` / `deepseek-v4.1-flash` / `max`。不因任务简单、只读或返工擅自降档，不静默回退到 `high` 或其它 provider。
   - **显式档位别名（仅用户本轮明确作为模式指令提出时生效）**：
     - `fast` → `reasoningEffort = low`（传 `--effort fast` 或 `--effort low`）；
     - `auto` → 由 Lead 按本次任务复杂度选档并在任务单写明理由：**简单检索/只读查看 → `low`；常规单模块改动 → `high`；复杂实现/跨模块重构/疑难诊断 → `max`**，将选定档位传给 `--effort`。
     - 代码、命令、文件名或需求文档中出现的 `fast`/`auto` 字符串不是模式指令。
   - **显式参数优先**：用户直接指定具体强度（`off|low|high|max`）或 `--model <id>` 时，具体参数优先于档位词；档位词互相冲突（如同时说 `strict` 与 `fast`）时先向用户确认；不支持非 `deepseek-official` provider 时如实说明并等待用户决定。
4. **失败不冒充完成、不悄悄接管**：Worker 空返回（`deliverableReady=false` / `finalTextNonEmpty=false`）、无约定产物、只探查不交付、`executionCompleted=false` 或路由非 `VERIFIED`，均不得验收。先定位原因 → 同会话续接或新起 Worker 返工；**未经用户明确同意，Lead 不得因 Worker 失败而悄悄亲自接管代码实现**。
5. **真实验证与最小上下文回传**：你亲自核对过的文件 diff、命令退出码、测试结果才可称“Lead 已复核”，Worker 自述一律标“Worker 报告”。读取结果优先用 `pull --meta`、`pull --max-chars` 与脱敏诊断 `pull --events-digest`，禁止整段打印原始 `events.ndjson` 或泄露密钥/token。
6. **返工上限 3 轮**（首次实施不计，用户另有指定除外）。满 3 轮仍未达标即停止新派发，汇总已完成项、未过证据、根因与下一步选项交用户决定；未经授权不自动 `reset/checkout` 或丢弃用户已有改动。

---

## 1. 一键前提检查与运行目录约定

1. **解析路径与编码**：记本 `SKILL.md` 所在目录绝对路径为 `<skill>`。所有 Python 命令统一使用 `python -X utf8 -B`（若 `python` 不可用再试 `py -3 -X utf8 -B`），保持项目工作目录不变。
2. **运行一键只读预检**：首次派发前执行：

   ```powershell
   python -X utf8 -B "<skill>/scripts/dsh_worker.py" doctor
   ```

   确认 `ok: true`（自动核验 `DeepSeek Harness.exe`、ASAR 内 `bin.js`、`~/.dsh/.credentials.yaml` 或密钥环境变量存在性、桌面网关复用来源及 `zstandard` 日志解码能力；**切勿使用系统 `PATH` 上同名的其它 `dsh.exe`**，也不要对 `.asar` 内部路径跑 `Test-Path`）。若 `ok: false`，向用户报告具体缺失项并停止。
3. **统一存放位置（防污染项目目录）**：将任务单、基线快照和每次尝试的 `run-dir` 统一放在当前会话的 `<Artifact Directory Path>/scratch/dsh_runs/<task-id>/` 下（无会话 Artifact 目录时放目标项目外的相邻 `_dsh_runs/` 目录），确保 100% 位于目标目录之外。
4. **盘点目标项目状态**：记录目标目录绝对路径、`git status --short` 既有未提交改动归属及开工前测试基线；高风险或不可逆操作（删数据、生产写入、对外发布/推送、扩权）必须先获用户明确授权。

---

## 2. 任务类型与范围基线

| 类型 | Worker 约定产物（验内容，不强制额外建报告文件） | 默认权限模式 |
|---|---|---|
| `research` | 问题结论、事实与代码位置证据、执行命令/来源、未知与限制 | `read-only` |
| `design` | 可实施方案：模块边界、接口/数据流、方案取舍、风险与验证办法 | `read-only` |
| `review` | 按审查清单分级的发现、定位、证据与结论 | `read-only` |
| `diagnose` | 复现步骤/证据、根因定位、影响范围、置信度与修复建议 | `read-only` |
| `implement` | 允许范围内的真实代码改动 + 测试/验证命令真实输出 | `workspace-write` |
| `fix` | 最小化根因修复 + 原问题复现与回归测试通过证据 | `workspace-write` |
| `test` | 仅运行现有测试：命令、退出码、通过/失败/跳过与失败归因；要求编写/修改测试时交付测试代码与真实运行结果 | 仅执行 `read-only`；写测试 `workspace-write` |
| `generate` | 按约定模板/规格生成的目标文件 + 格式/内容校验结果 | `workspace-write` |

- **只读不因无 diff 返工**：`research/design/review/diagnose` 及仅执行测试的 `test` 无文件改动属正常预期，按最终回复中的结构化报告验收。
- **范围基线（所有任务必做）**：派发前由 Lead 采集目标目录快照（快照路径必须在目标目录外且为新文件）：

  ```powershell
  python -X utf8 -B "<skill>/scripts/baseline.py" capture "<目标目录>" "<scratch>/snap-1.json" --exclude-caches
  ```

  若目标目录包含大型第三方依赖或构建产物目录（如 `node_modules`、`.venv`、`target`、`dist`），可追加 `--exclude-dir node_modules --exclude-dir .venv`（排除项自动写入快照并在 `check` 时一致生效、透明展示）。
  Worker 结束后执行：

  ```powershell
  python -X utf8 -B "<skill>/scripts/baseline.py" check "<目标目录>" "<scratch>/snap-1.json"
  ```

  退出码 `0` 无变化（只读/仅跑测试的期望结果）、`1` 有变化（写任务须逐项核对 `added/removed/modified` 均在允许范围内）、`2` 错误（必须记 `BASELINE ERROR`，严禁当作无变化）。同时结合 `git status --short` / `git diff` 核查范围外副作用。

---

## 3. 派发 Worker（适配 Antigravity 异步后台机制）

1. **落盘自包含任务单**：按 [templates/task.md](templates/task.md) 在 `<scratch>` 下写 UTF-8 任务单文件（模板已内联返回格式，不引用外部相对文件，不写入任何密钥）。一个任务单聚焦一个可验收目标。
2. **启动命令（每次尝试必须使用全新 `--run-dir`）**：

   ```powershell
   python -X utf8 -B "<skill>/scripts/dsh_worker.py" run --cwd "<绝对项目路径>" --task-file "<scratch>/task-1.md" --run-dir "<scratch>/run-1" --permission-mode read-only --timeout-sec 900
   ```

   - 可写任务改为 `--permission-mode workspace-write`；`danger-full-access` 仅在用户明确授权且确有必要时使用。
   - 用户显式覆盖模型或档位时传 `--model <id>`、`--effort <off|low|high|max|fast|strict>`（`auto` 由 Lead 选定具体 `low|high|max` 后传入）；同会话返工续接加 `--session <上一轮已结束的 sessionId>`。
3. **Antigravity `run_command` 调用纪律**：
   - 调用 `run_command` 时设置 `WaitMsBeforeAsync: 10000`、`IsDaemon: false`，并根据任务复杂度设置 `NotificationTimeoutSeconds`（如 `300`～`600`）。
   - Worker 耗时超过 10 秒自动转为后台任务后，**立即结束当前回合等待系统完成唤醒通知**，严禁循环轮询，也严禁在同一可写目录并发启动第二个写 Worker。
   - 若超时（`--timeout-sec` 默认 900 秒）或需人工终止，桥会自动清理 Windows 子进程树（也可显式执行 `python -X utf8 -B "<skill>/scripts/dsh_worker.py" cancel --run-dir "<scratch>/run-1"` 或用 `manage_task` 终止）并落盘状态。
4. **最小化拉取结果**：
   - 查执行元数据与路由核验：`python -X utf8 -B "<skill>/scripts/dsh_worker.py" pull --run-dir "<scratch>/run-1" --meta`
   - 查最终报告：`python -X utf8 -B "<skill>/scripts/dsh_worker.py" pull --run-dir "<scratch>/run-1" --max-chars 12000`（或 `--full`）
   - 遇报错或空回复时查脱敏事件摘要：`python -X utf8 -B "<skill>/scripts/dsh_worker.py" pull --run-dir "<scratch>/run-1" --events-digest`

---

## 4. 双重核验：进程执行核验 vs 业务任务验收

### 4.1 进程与路由核验（看 `pull --meta` / `summary.json`）

- `executionCompleted == true` 要求同时满足：`not timedOut`、`exitCode == 0`、`hasFinal == true`、`reason == "completed"`、`cwdMatches == true`（大小写与真实路径归一比对）、`routeCheck == "VERIFIED"`（仅统计**本轮启动后**该会话实际发出的请求头）。
- `deliverableReady == true` 在 `executionCompleted` 基础上还要求 `finalTextNonEmpty == true`（`answer.txt` 非空；桥在空回复时默认返回退出码 `1`，防止像只读拦截后空回复被误当成功交付）。
- 同时审视 `toolErrorCount` / `toolErrorCodes`（如 `FS_SANDBOX_DENIED`）、`durationMs` 与 `usage`（Token 消耗）。`routeCheck` 为 `MISMATCH` 或 `executionCompleted=false` 一律不得验收；`UNVERIFIED` 须如实披露缺口原因。

### 4.2 业务产物与质量验收（Lead 亲自复核）

`deliverableReady == true` 且 `routeCheck == "VERIFIED"` 仍不等于任务通过。Lead 必须亲自：
1. 核对约定产物：只读任务审查证据链是否闭环；写任务阅读真实 `git diff` / 目标文件改动，确认无偷改/弱化测试断言。
2. 亲自运行任务单中的验证/测试命令，比对开工前测试基线，区分既有失败与新增回归。
3. 运行 `baseline.py check` 与 `git status --short`，确认无越界写入或遗留临时垃圾文件。
4. 对照 [templates/review-checklist.md](templates/review-checklist.md) 输出 `ACCEPTED` 或 `REWORK`（模板见 [templates/review-report.md](templates/review-report.md)）：存在任何**阻塞**或**重要**问题必须 `REWORK`，仅非阻塞建议可放行。

---

## 5. 返工续接与交付汇报

- **精准返工**：返工单必须指明文件/行号、实际 vs 期望行为、最小修改边界与复验命令。已完成会话在同一 `--cwd` 下优先用 `--session <sessionId>` + **全新 `--run-dir`** 续接（即使本轮用户明确同意调整 `--effort`，桥按本轮时间窗口独立核验新路由，不会被历史轮次误伤）；若上下文已污染或续接失败，则不带 `--session` 新起 Worker 并交接当前文件状态。
- **交付摘要（简明扼要）**：列出完成目标、实际改动/约定产物、Lead 亲自运行的验证命令与结果、路由核验三态（请求路由 → 实际路由、`VERIFIED/MISMATCH/UNVERIFIED`）、`executionCompleted` 与 `deliverableReady`、Token 用量与耗时、基线 `check` 结果、返工轮次（`n/3`）及剩余风险。严格区分“Lead 已复核”与“Worker 报告”。

## 按需参考

- 接口契约与宿主说明：[references/antigravity-and-dsh.md](references/antigravity-and-dsh.md)
- 模板：[任务单](templates/task.md)、[Lead 审查清单](templates/review-checklist.md)、[审查报告](templates/review-report.md)、[Worker 报告参考](templates/worker-report.md)
- 验收清单与实测记录：[evals/cases.md](evals/cases.md)、[evals/observations.md](evals/observations.md)
