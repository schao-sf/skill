# 人工验收用例（不是自动 eval）

Antigravity Lead 逐项运行/核对；每项以实际命令、文件和输出判断。不能运行的环境项标“未验证”。

## A. 安装与命名
1. 精确目录为 `antigravity_supervisor_dsh/SKILL.md`，frontmatter `name` 精确且 description 说明触发场景与默认路由。结果应为文件存在；但需知晓下划线名对 DSH Skill 加载器和通用 kebab-case 校验不兼容。
2. `python -X utf8 -B scripts/run_bridge_tests.py` 应通过全部对标测试，exit 0。
3. 在 Antigravity 自己的 Skills UI/技能发现行为里检索本 Skill；若宿主严格拒绝下划线名，记录具体错误并采用文档中的兼容别名方案，不冒称精确名已被加载。

## B. 只读 Worker（真实调用）
1. 新空目录，基线 capture 文件放目标外；任务单要求“不用工具、返回单行标记、不要改文件、不要启动另一代理”，模式 `read-only`。
2. 调用桥 run；检查 `summary.json`：`exitCode=0`、`hasFinal=true`、`reason=completed`、`cwdMatches=true`、`routeCheck=VERIFIED`、`executionCompleted=true`、`actualRoute.observations` 含 `deepseek-official/deepseek-v4.1-flash/max`。
3. 看 `answer.txt`/`--full` 实际文字，不因 exit 0 跳过；`baseline.py check` 期望 exit 0（空目标目录）；`tools` 为空或无非只读工具。
4. 若模型漏字/空回答，标为任务未验收并给出具体返工；不得把运行完成当任务验收。

## C. 写任务 + 基线 + 真实产物
1. 独立工作目录 + 范围外基线快照；`workspace-write` 任务要求仅生成指定小文件并最终给出指定标记。
2. 检查实际文件存在、内容符合、其它文件未变；`baseline.py check` 返回 1，`added` 只含约定文件。核对 `events.ndjson` 的 write/read 调用与 `answer.txt`。
3. 检查路由 `VERIFIED`、`executionCompleted=true`；`worker.patch.yml` 无 `apiKey`/凭据；`request.json` 按敏感任务原则不外传。

## D. 只读边界
1. 空目录只读基线；任务要求 Worker 直接尝试用写工具创建文件并如实报告是否被拒绝。
2. 检查 `events.ndjson` 中写入工具调用的 `tool_result.status=error`、错误为只读 sandbox 拒绝、目标目录无文件、基线 check=0。
3. 注意执行 `executionCompleted=true` 仍可能最终回答为空；Lead 应以工具拒绝、目录/基线证据判权限边界，同时对任务答案缺失按未交付/返工处理。不要把“已阻止写入”说成“任务完成”。

## E. 同会话续接返工
1. 一次已完成只读 run 后，同 cwd 用新 run 目录并传 `--session <上一 sessionId>`；任务明确要求基于上一答复修正具体问题。
2. 检查新 NDJSON 的 `session` 同 id、`turn_start=2`（或递增），实际日志仍有 VERIFIED 路由；新运行没有覆盖旧 run 目录。
3. 改名/错误/跨 cwd 的 session id 应非 0 失败，不应创建伪造新会话了事。

## F. 异常与护栏
1. 已存在 `--run-dir` 重跑应拒绝，exit 非 0，不覆盖旧 run。
2. 空任务单应拒绝；非法 baseURL（非 HTTP(S)/带凭据/query/fragment）应拒绝；无效 `--permission-mode` 应参数错误。
3. 缺少网关/认证/上游 malformed stream/非零退出：摘要 `executionCompleted=false`，看 `reason`/`error`/exitCode；路由可能仍 VERIFIED，但不得验收或声称任务正常完成。
4. `danger-full-access` 不是默认；未经用户授权不使用。

## G. Lead 验收与返工上限
1. 对一次 `executionCompleted=true` 但产出不合需求的结果给 `REWORK`，写明 finding、期望、复验命令；不因 Worker 自报成功而 `ACCEPTED`。
2. 连续 3 轮返工仍失败后停止新尝试，报告实际改动/未过项/证据与选项；未经用户同意不自行接管实现。
3. 核对最终汇报：“Lead 已复核”与“Worker 报告”分开，路由三态和任务验收结论分开，未验证项明确列出。

## H. Antigravity 实际触发（尚待实测）
1. 在 Antigravity 新会话中验证 Skill 是否被发现及其实际名称；要求其执行一个只读安全任务，观察是否按 `SKILL.md` 自动启动桥并在终端真实调用。
2. 记录实际 Antigravity 会话模型/强度与是否保持，终端输出是否可见，无工具/认证/路径时是否正确阻塞。该用例**不能以静态文件测试替代**。
