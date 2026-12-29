# TASK-{id} — {标题}

## 目标与背景
- 任务类型：`research` / `design` / `review` / `diagnose` / `implement` / `fix` / `test` / `generate`（选一）
- 要完成什么：{一个可验收的结果}
- 已确认的事实：{路径、技术栈、已有做法、基线测试}
- 原始约束：{不能改变的行为}

## 约定产物（按类型验收）
- 约定产物：{文件路径 ／ 任务板或回复中的报告；至少写清名称与形式}
- 验收看这些产物是否齐全、正确；`research`/`design`/`review`/`diagnose` 只读任务**无写入、无 diff 属正常，不因无改动返工**
- `test` 仅执行现有测试默认只读、不改文件；只有本单写明“编写/修改测试”时才按写任务交付测试变更
- 只读任务不得写文件；若需要设计文档等书面交付，写在上面的约定位置

## 范围与门禁
- 允许修改：{文件/目录}；禁止修改：{公共接口、无关文件等}
- 仅调研：{是／否}；不得做范围外重构或修改无关文件
- 不得弱化/删除测试来掩盖失败；未运行的检查如实写明
- Worker 不得自行再委派或切换模型/强度；不要把凭据、token 等秘密写入消息、任务板或报告
- 验收前保持实际代码状态，不自行清理/回滚用户已有改动

## 基线（所有任务，含只读）
- 写任务另记：`git status --short`、已有未提交改动及归属、已有失败测试/测试基线；非 git 记录初始内容或哈希。不 stash/reset/checkout 用户改动
- 目标目录：`{本次读写范围}`；快照文件（范围外）：`{快照路径}`；本次起点：`{YYYY-MM-DD HH:mm:ss / 毫秒时间戳}`
- 开工前由 Lead 执行 `python -B scripts/baseline.py capture <目标目录> <范围外快照文件>`，退出码 `0` 为采集成功
- Worker 交付后由 Lead 执行 `python -B scripts/baseline.py check <目标目录> <快照文件>`：`0` 无变化、`1` 有变化、`2` 错误；`1` 需逐项核对变化范围，`2` 记 `BASELINE ERROR` 不得当无变化
- 快照不含 `.git`、不跟随链接；只说明相对变化，不用于回滚；范围变化须重新 capture

## 路由
- 派发必须显式传：`provider: "deepseek-official"`, `model: "deepseek-v4.1-flash"`, `reasoning_effort: "max"`（默认／strict 均为 max）
- 用户本轮显式模式指令：{无／fast→low／auto→按复杂度：简单检索 low、常规 high、复杂实现/诊断 max／显式 provider/model/effort}；选定 effort 与理由：{…}
- 只有用户把 fast/auto 作为本次模式指令才降档；代码/命令/文档里的 auto 等字样不算。用户显式 effort/model/provider 优先于档位词；冲突且无显式参数时先问用户
- 路由不可用不静默回退：先 `list_subagent_models` 确认；不可用或无法确认时报告并等用户决定，不得省略 effort 落到默认 `high`
- 验收时用 `python -B scripts/metrics.py --session-dir <父会话目录> --worker <名称> --provider <请求提供方> --model <请求模型> --effort <请求强度> --since-ms <本次起点毫秒> [--rates <JSON文件>]` 独立核验请求与实际路由：`VERIFIED` / `MISMATCH` / `UNVERIFIED`，并单列有无回复；不能只信启动返回。无回复不改变三态，但无约定产物不可验收

## 验收标准与验证
- [ ] {具体可观察行为或约定产物要素，含失败路径}
- [ ] 现有相关功能不回归
- 验证命令：`{可运行命令}`；报告中写真实退出码、输出与未运行项
- 复核还要确认：基线 `check` 结果、约定产物、路由三态与回复结果

## Team 协作（若当前确实可用）
- Team task id：`{task-N／未启用}`；Worker 开工前用 `team_task_get` 看最新 `revision`，自己 `claim`
- 完成后保持 `in_progress`，发消息/报告“已实施，待验收”；**不要设 `completed`**
- 只有 Lead 审查给出 `ACCEPTED` 后才能由 Lead 设 `completed`；`REWORK` 保持任务在进行中
- 进度与返工轮次以任务板/Lead 记录为准（上限 3 轮，不含首次实施）
- Lead 不要代 Worker claim；误领时用 `team_task_update` 的 `action: "reassign"`、`owner: "<worker-name>"` 纠正

## 依赖、容量与并行
- 前置任务：{无／TASK-xx}；`blocked_by` 前置经 Lead 复核 `ACCEPTED` 并 `complete` 后才解锁下游
- 可写文件/目录：{范围}；隔离条件：{独立目录／独立 worktree／无写入}
- 并行：{串行／可与 TASK-xx 并行}；默认上限 3，用户上限 {未指定／N} 优先，容量不足或隔离不明则串行（1）；`write_scopes` 只是提示、不锁文件
- 每个并行任务用各自快照路径；同一可写目录同时只允许 1 个写 Worker；并行主控 totals 只算一次（各 worker 用各自有界窗口）

## 返回
按 [执行报告模板](worker-report.md) 直接回复：status 为已实施/部分完成/阻塞，附改动或约定产物、命令结果、基线核对、路由证据、风险、待决策。不要另建报告文件。
