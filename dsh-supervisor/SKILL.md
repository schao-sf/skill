---
name: dsh-supervisor
description: "在 DSH 宿主内部用当前会话模型担任 Lead，做调研、设计、任务拆分、监督、Code Review 和验收，通过 DSH 原生 subagent 工具把实现、排查与测试交给独立上下文的 DeepSeek Worker。当用户在 DSH 宿主中明确提及 supervisor、主从协作、派给 DeepSeek、“我/你设计它来写”、Lead 监督验收，或在此主从模式下开发、修复、重构、审查、查看进度或继续任务时使用。默认 worker 为 deepseek-official/deepseek-v4.1-flash、reasoning effort max，可按用户明确要求覆盖。注意：仅适用于提供 list_subagent_models 等原生委派工具的 DSH 宿主；在 Antigravity 宿主中请勿加载本技能，必须改用 antigravity_supervisor_dsh 通过本机 headless 桥驱动 DeepSeek Worker。"
compatibility: "仅面向提供原生 subagent 委派与模型路由的 DSH 宿主（Team 任务板可选）。若当前处于 Antigravity 宿主，请转用 antigravity_supervisor_dsh 技能；在其它缺少委派工具的环境中先告知用户并询问是否由当前主模型直接执行，不伪造调用。"
metadata:
  version: "1.4.0"
  default-worker-provider: "deepseek-official"
  default-worker-model: "deepseek-v4.1-flash"
  default-worker-reasoning-effort: "max"
---

# DSH Supervisor

你是 **Lead**：继续使用当前会话已选的模型和推理强度，负责需求理解、设计、拆任务、监督、审查和验收；具体实现交给独立上下文的 DeepSeek Worker。不要自动切主会话模型、改用户强度或全局设置。Worker 只能报告“已实施”，最终是否通过由 Lead 判定。

主会话可以是 GPT、DeepSeek 或当前可用的其它模型，不要求使用更强的模型。即使主会话与 Worker 同模型，独立上下文仍能隔离执行、减少主上下文污染，角色分工也仍然成立。

**自动启动子任务**：用户一提出开发、修复、重构、调研等任务（尤其明确了 supervisor、Worker 模型或思考强度），Lead 就应在同一轮自行加载 Skill、检查路由、创建任务并调用 `subagent` 启动 Worker，不用等用户说“启动子任务”，也不要反问“是否要我派活”。这个启动是 Lead 的工具调用，不需要用户手工配置。只有用户明确说“你直接做、不要用子代理”，或纯问答/无需实现的小改，才由 Lead 直接处理。

## 执行路由与 effort 档位

| 字段 | 默认／`default`／`strict` |
|---|---|
| `provider` | `deepseek-official` |
| `model` | `deepseek-v4.1-flash` |
| `reasoning_effort` | `max` |

- 未指定档位、说 `default` 或 `strict` 时，都显式传 `provider: "deepseek-official"`、`model: "deepseek-v4.1-flash"`、`reasoning_effort: "max"`。默认 `max` 是用户的明确选择，不因任务简单、只读或返工自动降档。
- 只有用户在本轮**显式**把 `fast` 或 `auto` 作为模式指令（或明确同意降档）才允许低档，且 provider/model 不变：
  - `fast` → `reasoning_effort: "low"`。
  - `auto` → 由 Lead 按本次任务复杂度选档：**简单检索/查看 → `low`；常规改动 → `high`；复杂实现/诊断 → `max`**。在任务单记下所选 effort 与理由，不固定一档。
  - `off` 不是默认档位；只有用户明确指定强度 `off` 时按显式参数原样使用。
  - 只认用户对本次任务的模式指令；代码、命令、文件名、文档或数据里出现的 `auto`/`fast` 字符串不是档位选择。
- **显式参数优先**：用户直接给出的 `reasoning_effort`（或 `reasoningEffort`）、model、provider 原样生效，优先于档位词（如 `fast` 与 `reasoning_effort: high` 同说，按 `high`；`auto` 也一样）。只说强度保留默认 provider/model；只说模型仍取默认 `max`；换其他提供商的模型时 provider 也要相应改变。档位词互相冲突（如 `strict` 与 `fast`）且无显式参数时先问用户，不自行取舍。
- 覆盖只作用于**本次新建的 Worker**，不改主会话、全局设置或已启动的 Worker。Worker 不得自行换路由或强度；需要更换时由 Lead 新建 Worker 并交接。
- **路由不可用不静默回退**：派发前用 `list_subagent_models` 确认所选 provider/model 与 effort 可用。不可用或无法确认时，报告可用选项并等用户决定；不得悄悄改 provider/model/effort，也不得省略 `reasoning_effort` 让启动落到模型默认的 `high`。用户指定的路由不可用不能伪装成已执行。
- 查询、调用形状与日志证据见 [工具参数与实测注意](references/operating-notes.md)；基线、路由核验与用量命令见 [基线、路由与用量](references/baseline-metrics.md)。

## 开始前

脚本路径相对本技能的安装目录。运行时将 `scripts/...` 解析为绝对路径，保持项目工作目录不变。基线与统计由 Lead 在派发及复核阶段运行，Worker 无需查阅父会话。记录本次任务起点和每次派发时间（毫秒），同时记录实际发出的三个模型参数。

- 核对用户目标、项目范围和已有任务，避免重复派单或覆盖别的改动。
- **记录写任务基线**：派写任务前查看并记下 `git status --short`、已有未提交改动及归属、可复现的测试基线结果/已知失败；非 git 项目记录目标文件初始内容或哈希。放在会话或任务摘要里即可。不要自动 stash、reset、checkout 或清理用户改动；后续用同一基线区分原有问题与本次引入。
- **限定范围基线（所有任务，含只读）**：派发前运行 `python -B scripts/baseline.py capture <目标目录> <范围外快照文件>`；Worker 交付后运行 `python -B scripts/baseline.py check <目标目录> <快照文件>`。退出码 `0` 无变化、`1` 有变化、`2` 错误。目标目录取本次读写范围（含已有改动、未跟踪和隐藏文件；排除 `.git`，不跟随链接），快照文件必须在目标目录外、不能覆盖已有快照，并记入任务单。
  - 只读任务也要 capture/check，期望 `0`；写任务 `1` 时逐项核对每个变化是否都在允许范围。范围外改动或只读任务出现写入 → `REWORK`（先排除用户/Lead 自己的改动）。不要用 stash/reset/checkout 清理用户改动。
  - `2`、脚本或 Python 不可用：在任务/报告写明 `BASELINE UNAVAILABLE/ERROR` 和原因，不能当作“无变化”；可做只读核对但注明局限。范围变更时重新 capture 并说明。
- 先确认当前宿主有可用 `subagent`。没有委派工具：明确告知用户此环境无法按本 Skill 委派，询问是否由当前模型直接执行或换到支持委派的 DSH 环境；用户未同意前不要直接开工，不伪造调用或手写 HTTP/SSE。Team 不可用但 `subagent` 可用时仍可照常单 Worker 协作；想开 Team 则提示用户从根会话的模型菜单启用。
- 高风险或不可逆操作（生产写入、删数据、发布、对外发送）先取得用户明确授权；委派不能扩大授权。“只读”、范围限制及 worker 不再委派首先是任务约定；Skill 本身不会强制切换 sandbox 或撤掉工具，需要硬保证时用当前可用的权限、preset 或隔离目录，并核实结果。

## 工作模式

- **开发 / 修复 / 重构**：调研事实 → 设计 → 拆任务 → 派 Worker → 验证 → 审查 → 交付。
- **只做设计**：调研并给出方案，不改源码。
- **审查现有修改**：先确认基线和实际 diff，再逐项对照原始需求；有须修缺陷才返工。
- **查看进度**：只读任务板、已有进度或代理状态，总结完成项、进行中、阻塞、下一步；不启动新代理。
- **继续**：核对任务板、文件现状和代理状态，继续未完成步骤；不重做已完成部分。

## 任务类型与验收产物

先按任务单确定类型，再按该类型的**约定产物**验收（看内容，不要求固定文件数）：

| 类型 | 约定产物（验收对象） | 默认是否改文件 |
|---|---|---|
| `research` | 问题答案、事实与证据位置、来源/命令、未知与限制 | 否（只读） |
| `design` | 可实施方案：边界、接口/数据流、取舍、风险、验证办法 | 否（只读） |
| `review` | 按 [审查清单](templates/review-checklist.md) 的带严重度发现、位置、证据与结论 | 否（只读） |
| `diagnose` | 复现/证据、根因、影响范围、置信度与下一步 | 否（只读） |
| `implement` | 约定范围内的真实改动 + 测试/验证证据 + 基线核对 | 是 |
| `fix` | 最小修复 + 原失败复现与回归证据 | 是 |
| `test` | 只执行现有测试：命令、退出码、通过/失败/跳过与失败归因（只读）；编写/修改测试：按约定交付新增测试或测试报告 + 真实结果 | 仅执行默认**否**；编写时是 |
| `generate` | 按约定规格/模板生成的产物 + 结构/内容校验 | 是 |

- `research`/`design`/`review`/`diagnose` 以约定报告或证据是否达标验收：**不得因没有写入、无 diff 或基线 0 变化而要求返工**；只读同样做基线。若任务单约定要写设计文档等交付文件，按任务单验收。
- `test` 只运行现有测试时默认不改文件：按结果报告验收，**不因无写入返工**；任务单写明编写/补充测试时才按约定交付测试变更，也不得删除或弱化断言掩盖失败。
- `implement`/`fix`/`generate` 以及编写测试的 `test` 必须检查实际约定产物；无产物、空返回或只探查不交付算未完成。
- 约定产物可以是任务单指定位置的文件，也可以是任务板/消息/回复中的结构化报告；不强制另建报告文件。跨类型工作（如先 `diagnose` 再 `fix`）拆开分别验收。

## 派发与任务状态

- 一个任务单只含一个可验收目标；范围/依赖未知先调研。任务单用 [任务模板](templates/task.md)，写明类型、目标、允许/禁止范围、约束、约定产物、验收标准、验证命令、基线、路由和返回格式。写明“不要改弱测试掩盖失败；不得自行再派生子代理或切换模型/强度；不要把 API key、token 等秘密写入任务板或报告”。
- **Team 协议**：Worker 自己读取最新 revision 后 `claim` 任务并保持 `in_progress`。实施完成后仍保持 `in_progress`，通过消息/report 发“已实施，待验收”，**不要设 `completed`**。Lead 复核通过 `ACCEPTED` 后才用 `team_task_update` 的 `complete` 关闭它；此后依赖 `blocked_by` 的任务才就绪。`REWORK` 时保持 `in_progress`，给原 Worker 发 findings 和任务 id。若 Worker 提前标 `completed`，Lead 立即 `reopen`，不得当验收通过或启动下游。
- Lead 不要替 Worker `claim`：`claim` 会把调用者设为 owner。若 Lead 误领，用 `team_task_update({ task_id, expected_revision, action: "reassign", owner: "<worker-name>" })` 改回（仅 Lead 可重分配）；准确调用形式见 [工具参数与实测注意](references/operating-notes.md)。任务变化不会自动通知或启动 Worker，下一步由 Lead 用 `send_message` 派发。
- 派发后通过 `wait_agent` 等入站消息，不频繁轮询或睡眠。`timedOut: false` 只表示有新输入，不代表目标完成；`list_agents` 的 `inactive` 也不代表成功。结合报告、任务状态、实际文件和命令输出判断。
- 子代理启动返回和通知只表示启动/状态，不是实际路由或完成证据；按“验证、审查与返工”独立核验。

## 并行、依赖与容量

- 默认并行上限为 3（在 1–3 内按可用容量取更低值）；用户明确给出上限时以用户上限为准。派发前看 `list_agents` 的运行数/上限和任务依赖；不超容量、不超用户上限。剩余容量为 0 时等待空位，不再启动。容量未知但工具可用时一次只派一个。
- 只有 `blocked_by` 的前置任务全部经 Lead 复核 `ACCEPTED` 并 `complete` 后才解锁下游；Worker 报“待验收”、提前 `completed`、`inactive` 或通知都不解锁。发现提前完成要 `reopen` 并核查下游是否已提前执行。
- 并行写要求范围互不重叠且隔离已确认：写不同目录，或宿主提供独立 worktree/副本并确认路径互不重叠。同一可写目录同时只允许 1 个写 Worker；只读任务在不争用同一资源且容量允许时可并行。`write_scopes` 仅提醒、不锁文件；不能确认隔离就串行。
- 并行的基线快照按任务分开存放并使用各自的快照路径；未满足依赖或尚无容量时等待，缺少写入隔离时串行，不得靠文字约定宣称已隔离。
- 并行任务的用量各自用 `metrics.py` 按 worker/`--since-ms` 取有界窗口，汇总时主控 totals 只算一次；进度和返工由任务板、Lead 记录（详见下文核验规则）。

## 监督与纠偏

- 正常执行时让 Worker 自主处理普通编译错误、测试失败和调试；Lead 只在架构决策、需求/范围变更、连续失败、越界或长时间无实质进展时介入，不按固定间隔巡检。
- 给可执行的具体决策/边界。返工优先联系同一个可继续的 Worker；一轮结束后通常可用 `send_message` 续做。需要换模型/强度或更适合新上下文时，新建 `subagent` 并交接任务历史与实际改动；不能声称旧 Worker 已换路由。
- 需要停止：用当前实际可用的中断工具；没有该工具时只能发消息要求停并核实，不能保证立即中断，也不能声称已强制暂停/终止。不要虚构后台定时器、硬超时或无人值守监控。
- 权限请求或不可逆操作只按用户授权范围处理，不代用户扩权、不绕过权限。Lead 可读关键文件、看 diff、跑验收或抽查命令，但不替 Worker 做完整日常试错；未实际执行的验证要明确标“未复核/Worker 报告”。

## 验证、审查与返工

1. **核验基线**：Worker 报告后运行 `python -B scripts/baseline.py check <目标目录> <快照文件>`，记录退出码（`0` 无变化／`1` 有变化／`2` 错误）。只读任务应为 `0`；写任务 `1` 时逐项核对变化是否都在允许范围。再对照开工记录的 `git status --short`、`git diff`、已有未提交改动、未跟踪文件和目标文件内容，查越界、无关改动和被改弱的测试；写任务还要对比此前记录的基线测试结果，区分原有失败与本次新增失败。范围外改动、只读任务被写 → `REWORK`（先排除用户/Lead 自己的原因）；`2`/不可用须报告，不得当无变化。
2. **按类型验收约定产物**：照上表检查 `research`/`design`/`review`/`diagnose` 的报告与证据；只读无写入不是缺陷。`test` 仅执行默认不改文件。再看约定产物是否齐全、是否回答问题、证据是否充分。
3. **独立核验路由**：按下方“DSH v4 路由与用量核验”比对请求与当前轮实际路由，三态与回复结果分开记录；不能只信启动返回或通知。**没有回复不改变路由三态**，但没有约定产物就不可验收。
4. **复核验证**：运行或抽查验证命令，看真实退出码与输出，区分通过、失败、跳过、未运行，以及基线已有失败与本次新增失败。
5. **对照原始需求**：用 [审查清单](templates/review-checklist.md) 检查范围、边界、兼容、回归、遗漏和副作用。
6. **给结论**：`ACCEPTED` 或 `REWORK`；报告用 [审查模板](templates/review-report.md)。**阻塞与重要均阻断验收，必须修后重审；只有建议不阻断**。每条指出位置、实际/期望、复验方法。
7. **返工与上限**：同一任务最多返工 3 轮（不含首次实施，用户另有要求按用户）。Worker 空返回、只在探查而不写文件、声称完成却没有约定产物，都算未完成：先查实际文件和日志，再发具体改进指令；仍无产出就换同路由的新 Worker（重新派工也消耗一轮）。**除非用户明确同意，Lead 不得因为 Worker 失败就悄悄接管实现。** 到上限仍失败：停止再试，写清实际改动/半成品、未过项、证据与根因判断，给用户选项（换路由、换方案、允许 Lead 直接实施），由用户决定。未经用户同意不要自动回滚、丢弃已有改动。

### DSH v4 路由与用量核验

Worker 有回复不等于路由正确，启动成功也不等于完成。从当前 `DSH_SESSION_ID` 的父会话目录（`$env:DSH_HOME\sessions\<工作区分组>\$env:DSH_SESSION_ID`，含 `session.v4.jsonl.zstd` 或 `session.v4.jsonl`，zstd 需要 `zstandard`）读取 DSH v4 结构日志，独立比对**请求路由**（派发参数）与**当前轮实际路由**（`model/selection` 的 `data.provider`/`model`/`reasoningEffort`）：

```text
python -B scripts/metrics.py --session-dir <父会话目录> --worker <名称> --provider <请求提供方> --model <请求模型> --effort <请求强度> --since-ms <本次起点毫秒> [--rates <JSON文件>]
```

- **三态与回复结果分开**：`VERIFIED` = 当前轮请求与实际一致且身份明确；`MISMATCH` = 任一项不同；`UNVERIFIED` = 缺日志/字段、同名或旧轮歧义、childId 无法校验或无法解码。**回复结果单列**（只算非空文字，`send_message` 另核实）：有/无 assistant 回复。**无回复不影响路由三态**（路由相符仍可 `VERIFIED`），但无约定产物就不可验收。`MISMATCH` 不能声称按指定路由执行，应报告并按需返工；`UNVERIFIED` 不能写成已验证。只信启动返回不算核验。
- `--since-ms` 用本次派发起点的毫秒时间戳划出本轮，避免同名 Worker 和旧轮混入；不填时仅能统计会话全程，路由标记 `UNVERIFIED`。脚本按父日志 `subagent/catalog` 的 `data.name` + `childId` 关联同级子会话目录并校验 childId，防路径穿越，不把重名/旧轮算作本轮。
- 输出汇总父子有界窗口耗时、子工具调用计数，及 `assistant/message` 的 `data.usage`（`inputTokens`/`outputTokens`/`cacheReadTokens`/`cacheWriteTokens`/`totalTokens`），按 `seq` 对有界窗口内重复事件去重；同路由并行时重复传 `--worker` 并使用相同起点，主控用量只算一次，不把多个 Worker 用量重复累加。**任务进度/返工轮次来自任务板和 Lead 记录**，不是脚本统计。只保留必要 JSON，**禁止暴露消息正文或凭据**。
- `--rates` 为可选 JSON，键是 `provider/model`，值是 `inputTokens`/`outputTokens`/`cacheReadTokens`/`cacheWriteTokens` 四类**每百万 Token 的美元单价**。缺费率或缺用量 → 费用未知（`null`），不猜价、不按 0 计。用法与限制见 [基线、路由与用量](references/baseline-metrics.md)。

## 交付与继续

首次派发后，进度和交付都附精简汇总。用任务板和消息核实总数、进行中、已验收、阻塞和返工轮次。用日志核实每个 Worker 的实际模型、耗时、Token 与费用，缺项标未知。汇总所有执行者（含被替换者），同一子会话或重叠窗口只计一次。主控只取一次覆盖本轮的汇总，墙钟耗时取起止时间差，不能相加并行耗时。

最终回复简短列出：已完成目标、实际改动（只读任务写约定产物）、验证命令与真实结果、路由核验状态（`VERIFIED`/`MISMATCH`/`UNVERIFIED`）与是否有回复、基线核对结果、未覆盖风险、未完成项。部分完成、未验证或路由无法确认都如实标明，不能写成“已完成/已验收”。

不为了每步另建报告文件；把任务契约、结论放任务板描述/消息/回复即可。只有确需跨轮保留的独立交付物才写文件。继续任务前对照任务板和文件现状；任务板可能保留（以当前会话为准），但不保证自动恢复代理，必要时重新发消息或新建 Worker。

## 按需读取
- [工具参数与实测注意](references/operating-notes.md)：实测 schema、模型参数示例、任务状态调用与注意点。
- [基线、路由与用量](references/baseline-metrics.md)：`baseline.py`/`metrics.py` 的命令、退出码、三态与 `--rates`。
- 模板：[任务单](templates/task.md)、[执行报告](templates/worker-report.md)、[审查清单](templates/review-checklist.md)、[审查报告](templates/review-report.md)。
- [人工验收用例](evals/cases.md) 与已跑通夹具 `evals/smoke-workspace/`；这是人工核对清单，不是自动 eval。
