# QA Test Case & DSH Supervisor Skills

本仓库包含四个可独立安装的 Agent Skills：

| 目录 | 名称 | 用途 |
|---|---|---|
| [test-case-writer/](test-case-writer/SKILL.md) | `test-case-writer` | 按独立业务场景编写、设计、修订和补漏手工测试用例：多验证点统一检查、系统日志内嵌覆盖、反向去冗余、正向/异常/边界/权限/数据、追溯与清晰度检查。 |
| [test-case-reviewer/](test-case-reviewer/SKILL.md) | `test-case-reviewer` | 评审手工/UAT/回归用例、套件、需求追溯矩阵与 BDD 场景：发现覆盖缺口、弱预期、数据问题、重复检查与低价值用例，给出带证据的定级问题和修改建议。默认只读。 |
| [dsh-supervisor/](dsh-supervisor/SKILL.md) | `dsh-supervisor` | 使用当前会话模型和强度担任 Lead，通过 DSH 原生 subagent 把实现交给独立上下文的 DeepSeek Worker，完成需求理解、设计、分任务、基线、监督、审查和验收。含基线/用量脚本、报告模板和评测用例。 |
| [antigravity_supervisor_dsh/](antigravity_supervisor_dsh/SKILL.md) | `antigravity_supervisor_dsh` | 在 Antigravity 宿主中用当前会话模型担任 Lead，通过本地 Python 桥启动独立 DSH headless DeepSeek Worker，含 `doctor` 预检、异步后台调度、文件基线与路由核验、双重验收、返工续接与进程树清理。 |

## 用例编写与评审的核心规则

- **一个业务场景一条用例，多个验证点统一检查**：操作结果、页面状态、关联数据、告警变化和系统日志都属于当前场景的验证内容，不为单项检查另起用例。
- **仅实质差异才拆分**：业务目标、业务规则、操作权限、触发条件或风险不同才独立成场景；不按检查项数量或步骤数拆用例。
- **系统日志代表性覆盖**：新增、修改、启用、停用、删除等通用写操作和本模块关键处置操作，每种至少有一个代表性业务场景内嵌日志验证；核对操作人、操作对象、操作类型、操作结果等适用信息；不单列日志用例。
- **生成后反向去冗余**：合并同场景重复检查并迁移独有验证点，记录旧 ID → 保留 ID 映射；不得丢失独立规则、权限、风险和日志检查。评审默认只读，删除/合并需用户确认。
- 场景聚合、去冗余、系统日志的权威细则见 [test-case-writer/references/scenario-and-logs.md](test-case-writer/references/scenario-and-logs.md)。

## DSH Supervisor

- 面向支持原生 `subagent` 委派与模型路由的 DSH；Team 任务板可选。缺少委派能力时先告知用户并询问是否由当前主模型直接执行，不手写 HTTP/SSE 替代调度。
- 默认路由以 `dsh-supervisor/SKILL.md` 为准，只有用户明确指定时才覆盖；Lead 负责验收与最终交付。
- 基线、用量和证据方面说明见 [dsh-supervisor/references/baseline-metrics.md](dsh-supervisor/references/baseline-metrics.md)，实测注意见 [operating-notes.md](dsh-supervisor/references/operating-notes.md)。

## Antigravity Supervisor → DSH Worker

- `antigravity_supervisor_dsh/` 用于 **Antigravity 宿主**：通过终端运行本地 `scripts/dsh_worker.py`，启动独立 `--profile headless` 的 DSH Worker，不是 Antigravity 原生代理 API，也不接管当前 DSH 桌面会话。
- 默认 Worker 路由：`deepseek-official / deepseek-v4.1-flash / max`；用户显式指定时可覆盖。运行前先执行 `python -X utf8 -B "<skill>/scripts/dsh_worker.py" doctor`，并按 `SKILL.md` 做范围基线、双重核验与返工上限控制。
- 该技能与 `dsh-supervisor/` 宿主不同：前者面向 Antigravity 通过本地 headless 进程驱动 Worker；后者只在提供原生 `subagent` 的 DSH 宿主内使用。不要混用两者的工具与路由。
- 安装/运行说明见 [antigravity_supervisor_dsh/README.md](antigravity_supervisor_dsh/README.md)；宿主与 CLI 契约见 [references/antigravity-and-dsh.md](antigravity_supervisor_dsh/references/antigravity-and-dsh.md)。

## 使用方式

支持 Agent Skills 的工具可按目录读取 `SKILL.md`；每个技能目录可独立复制使用。参考文档位于各自 `references/`，脚本位于 `scripts/`，模板位于 `templates/`（若有）。

- 编写技能可只读运行 [check_clarity.py](test-case-writer/scripts/check_clarity.py) 做中文用例 CSV 结构/措辞候选检查；脚本不判定语义重复或需求覆盖。
- Supervisor 技能包含 `scripts/baseline.py`、`scripts/metrics.py` 及其 `evals/` 评测脚本；运行前请阅读对应文档与参数约定。

技能为待执行用例的设计/评审辅助材料及协作流程，不代表产品已通过测试；示例均为假设场景，不包含真实凭据。各上游参考来源与本地取舍见对应 `sources.md` / 说明。
