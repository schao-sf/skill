# 工具参数与实测注意

本文件记录 2026-12-26 在 DSH `0.3.0-rc.5` 当前安装上核对过的工具形状；不要把它当成所有宿主或未来版本的接口保证。流程和授权规则以 [SKILL.md](../SKILL.md) 为准。

## 模型路由

- `list_subagent_models` 实测列出 `deepseek-official/deepseek-v4.1-flash`，支持 `off`、`low`、`high`、`max`（模型默认 `high`）。Skill 的默认选择是用户指定的 `max`；不要未经用户说明自动降低。
- 档位模式（只对用户本次的模式指令生效，代码/文档里的 `auto`/`fast` 字样不算）：默认/`default`/`strict` → `max`；`fast` → `low`；`auto` → 按任务复杂度：简单检索/查看 `low`、常规改动 `high`、复杂实现/诊断 `max`，并记录理由；`off` 只在用户明确指定该强度时原样使用。用户显式 `reasoning_effort`/model/provider 优先于档位词；档位词冲突且无显式参数时先问。
- 用参数 `{ provider: "deepseek-official", model: "deepseek-v4.1-flash" }` 查询该路由；返回的 `deepseek-official — DeepSeek API` 是展示标签，传给 `subagent` 的 provider 应为 `deepseek-official`。
- 子会话的 `model/selection` 日志实测能反映实际路由：默认启动记录 `{ provider: "deepseek-official", model: "deepseek-v4.1-flash", reasoningEffort: "max" }`；显式传 `reasoning_effort: "high"` 时记录 `reasoningEffort: "high"`。启动返回和通知只表示启动，不是路由证据；按 [基线、路由与用量](baseline-metrics.md) 用 `metrics.py` 读当前轮父会话日志，得到 `VERIFIED`/`MISMATCH`/`UNVERIFIED`，并单列有无回复。`--since-ms` 用派发前取的 `Date.now()` 毫秒值。
- 路由不可用（或无法确认）时不静默回退，也不省略 `reasoning_effort` 落到模型默认 `high`；报告选项等用户定。
- `subagent` 的完整调用形状（代码块只是示意，不是可执行脚本；以当前工具 schema 为准）：

```js
await subagent({
  name: "worker",
  description: "实现目标并返回验证结果",
  provider: "deepseek-official",
  model: "deepseek-v4.1-flash",
  reasoning_effort: "max",
  prompt: "按任务单实现、验证并报告；不要改范围外文件，不要自行委派或换模型。"
});
```

- `subagent` 返回启动信息，不是执行结果；当前工具形状路由字段只用于启动新子代理。`subagent_fork` 用来继承已完成对话，不能假定它支持同样的路由参数。
- 没有原生 `subagent` 时不要声称已委派；只有 Team 任务板而无法启动 Worker 也不等于能执行。
- 当前安装启动后在通知里会显示 `running` / `inactive`，不直接给出带 token 统计的完成结果。一次完整对话可能留下多个以同一子代理名命名的子会话记录。

Lead 的自动委派就是直接调用 `subagent` 工具（在 PTC 中于 `run_code` 里 `await tools.subagent(...)`），随后用 `team_task_create` / `send_message` / `wait_agent` 推进；不需要用户手工写 CLI 命令，也不用等用户另行说“开始子任务”。
- `send_message` 使用 `{ agent: "<name>", message: "<文本>" }`；它会续接该本地子代理。`wait_agent({ timeout_ms })` 等待下一步入站输入，读取时可返回 `{ timedOut: true/false }`，不返回消息正文。
- 当前可用委派工具里没有独立的中断/暂停工具，也未见硬性的超时配置；不要假定消息一发出就中断正在运行的工具调用。

## Team 任务板

- 创建：`team_task_create({ subject, description, blocked_by, write_scopes })` 返回 `id`、`revision`。任务工具是否可用取决于当前会话是否提供 Team 能力；工具可是空任务板并不自动启动 Worker。
- 读取：`team_task_list`、`team_task_get({ task_id })`；更新前用返回的最新 `revision`。
- Worker 自己认领（在 Worker 上下文中调用）：`team_task_update({ task_id, expected_revision, action: "claim" })`，owner 会变成实际调用者。**Lead 不要代领**；传 `owner` 给 claim 不代领其他人。
- Lead 纠正归属（仅 Lead 可重分配；不是 `team_task_reassign` 工具）：

```js
await team_task_update({
  task_id: "task-1",
  expected_revision: 4,
  action: "reassign",
  owner: "worker"
});
```

- 重开：`team_task_update({ task_id, expected_revision, action: "reopen" })` 会清除 owner；后续仍由原 Worker 发消息后自行再次 `claim`。
- 完成：只有 Lead 在自己复核并给出 `ACCEPTED` 后，由 Lead 调 `team_task_update({ task_id, expected_revision, action: "complete" })`。实施 Worker 保持 `in_progress` 并报告“已实施、待验收”，不要设 `completed`。实现中若 Worker 误设完成，Lead 应马上 `reopen` 并核查依赖任务是否已经提前开始。
- 权限：任务 owner 或 Lead 可变更任务，只有 Lead 可重分配；这些权限不代替验收证据。重开清除 owner 后，由下一步实际执行的 Worker 自己 `claim`。
- 可选创建“验收”任务，由 Lead 自己 claim；其 `blocked_by` 指向实施任务，Lead 验收后才完成它。实施任务不应在审查前标 `completed`，否则依赖它且 `blocked_by` 指向它的任务会提前变成 ready。状态规则是流程约定，不是自动审查门禁。
- 当前工具未见“任务变更自动唤醒 Agent”或“文件锁”。`write_scopes` 的重叠只是提示；写入文件要靠 Lead 排序、分区。`wait_agent` 不受任务状态变化影响，需 `send_message` 让 Worker 行动。
- **依赖/容量/并行**：`blocked_by` 只在前置经 Lead 复核 `ACCEPTED` 并 `complete` 后变 ready；Worker 自报待验收、提前 `completed`、`inactive` 都不算。默认并行 1–3，用户明确上限优先；容量不足或无法确认时串行。只有写范围互不重叠且已独立目录/worktree 确认隔离才并行写；同一可写目录只让 1 个写 Worker 写。并行任务各用独立基线快照路径。
- **进度与返工**：任务板状态和 Lead 记录是唯一口径（返工上限 3 轮，不含首次实施）。`metrics.py` 只给有界窗口用量/耗时/回复与工具计数；并行主控 totals 只算一次，不从日志推断验收或返工轮次。

## 已遇到的问题

- Lead 曾误用 `team_task_update(action: "claim", owner: "<worker>")` 替 Worker 认领，实际 owner 变成 `lead`，Worker 后续更新被拒。恢复：Lead 用上面的 `reassign` 指定 Worker，再通知它继续。
- `team_task_update` 没传最新 revision 会拒绝过期写入；先 `team_task_get` 或 `list`。
- `wait_agent` 返回 `timedOut: false` 只表示有新输入，`list_agents` 显示 `inactive` 也不等于成功。验收以实际文件、测试和审查结论为准。
- Skill 的默认约束“只看/不改”不是强制 sandbox。只有当宿主确实启用受限 preset、权限或隔离目录时才算硬隔离；否则要检查实际 diff 与 `baseline.py check`。
- 只读任务（`research`/`design`/`review`/`diagnose`、仅执行的 `test`）无 diff、基线 `0` 属正常，不得因此返工；要看约定报告是否达标。
- 基线 check 返回 `2` 或脚本不可用不能当无变化；v4 日志缺失/缺 `zstandard`/childId 有歧义时为 `UNVERIFIED`，不是已验证。

## 跨宿主

`<skills 根目录>/`（例如 `~/.agents/skills/`） 是共用的扫描目录，其他宿主不一定有 DSH 的 `subagent`、`team_task_*` 或路由字段。缺 `subagent` 时不要声称已委派、不要运行自编 HTTP/SSE 替代调度，直接向用户说明并询问是否由当前模型自己执行（或换支持委派的宿主）。缺 Team 任务板但能用 `subagent` 时照常单 Worker 工作，不伪造任务记录。
