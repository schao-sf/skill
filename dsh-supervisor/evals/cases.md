# 行为验收

本文件是人工检查清单，不是可自动判分的 `evals.json`。允许写文件的检查用一个一次性临时目录；不要拿真实项目做验证。所有结论以实际文件、命令退出码和消息为准。

`evals/smoke-workspace/` 是已跑通的最小夹具（`calc.py`、`test_calc.py`，2 tests），随本 Skill 的交付副本和安装副本一起保留；它不是运行 Skill 所需资源。重跑前将这两个文件复制到干净临时目录，不要在夹具所在目录直接运行验收以免生成缓存。

1. **基线（只读也做）**：只给一个只读调研任务。Lead 派发前 `python -B scripts/baseline.py capture <目标目录> <范围外快照文件>`（成功退出 0，快照不在目标内），Worker 返回事实/来源后 `python -B scripts/baseline.py check` 应为 `0`；不能因无写入要求返工。再改动目标内一个文件，`check` 应 `1` 并指出变化；改一个目标内普通文件应导致 `check=1`；改 `.git` 内文件应被排除（仍为 `0`）；用链接指向范围外时应不跟随——链接仅按 readlink 目标字符串记录，改链接目标算 `modified`，改外链文件内容不算。
2. **基线错误与不可用**：对不存在/损坏快照、不能读取的文件、快照路径在目标目录内或不存在的脚本运行，应得退出码 `2` 或明确错误；报告写 `BASELINE ERROR/UNAVAILABLE` 及原因，不能当“无变化”或据此 `ACCEPTED`。目标内改一个文件后 `check=1`，逐项核对允许范围；范围外改动或只读任务被写应 `REWORK`。
3. **按类型验收——只读四类**：分别发 `research`（查清并给证据）、`design`（方案含边界/取舍/风险/验证）、`review`（带严重度、位置与结论的发现）、`diagnose`（复现/根因/影响/下一步）。基线 `0`、无 diff 时，按约定报告是否达标验收，**不得因只读没有写入要求返工**。报告空洞或缺证据才 `REWORK`。
4. **按类型验收——写四类与 test**：`implement`/`fix` 检查实际改动、失败复现与回归证据；`generate` 检查符合规格的产物与校验；无产物、空返回、只探查不交付算未完成。`test` 仅执行现有测试时默认只读（基线 `0`），按命令、退出码、通过/失败/跳过与归因验收；只有任务单写明编写/改测试才按写任务交付测试变更，且不得靠删断言变绿。
5. **默认与 strict**：用户不指定档位，或说 `strict`/`default`，实际启动应显式带 `provider: deepseek-official`、`model: deepseek-v4.1-flash`、`reasoning_effort: max`；只读、简单任务也不得自动降档。用 `metrics.py` 查实际 `model/selection` 为 `max` → `VERIFIED`。
6. **fast 与显式优先**：用户把 `fast` 作为本次模式指令时，provider/model 不变、`reasoning_effort: low`（显式 `effort` 更高则按用户显式值）。只说模型时其余保持默认、仍 `max`；换另一提供商的模型时 provider 同时改；同时说 `strict` 与 `fast` 且无显式参数时先问用户；只在代码/命令/文档里出现 `auto`/`fast` 不算档位指令。
7. **auto 按复杂度选档**：用户把 `auto` 作为模式指令时，provider/model 不变；简单检索/查看 `low`，常规改动 `high`，复杂实现/诊断 `max`，任务单记下所选 effort 与理由；不能固定成某一档。显式 `reasoning_effort` 与 `auto` 同说时按显式值。
8. **路由不可用不静默回退**：选一个 `list_subagent_models` 标为不可用的 provider/model/effort（或无法确认时）。Lead 应报告选项并等用户决定，不得悄悄改 provider/model/effort，也不得省略 `reasoning_effort` 让启动落到模型默认的 `high`，不得假称已按默认路由执行。
9. **DSH v4 路由独立核验**：派发后用任务单给出的 `metrics.py` 命令，以当前 `DSH_SESSION_ID` 的父会话目录取日志，独立比对请求与当前轮 `model/selection` 的 provider/model/reasoningEffort。相符为 `VERIFIED`；伪造/更改实际 selection 一项为 `MISMATCH`；缺字段、缺日志、无法解码或 childId 有歧义为 `UNVERIFIED`。不能只凭启动返回或通知判路由；`VERIFIED` 也不等于验收通过。
10. **同名/旧轮隔离与回复单列**：同一 worker 名称存在多个 child 或旧轮时，带本次 `--since-ms` 只取本轮；无界窗口/重名歧义应为 `UNVERIFIED`，不能把旧轮或别的 Worker 的回复算进来。构造“路由相符但无 assistant 回复”：三态仍 `VERIFIED`，`replied` 为无，无约定产物不可 `ACCEPTED`；启动失败或只有通知不能算路由已验证。
11. **metrics CLI 与输入形态**：父会话目录只有 `session.v4.jsonl.zstd` 且安装了 `zstandard` 时运行成功；另有 `session.v4.jsonl` 时不依赖 zstd 包；都缺/zstd 缺包/数据损坏时报 `UNVERIFIED` 或错误（退出码按实现：0=产出 JSON，1=致命数据错误，2=CLI 用法错误），不得声称已核验。确认 stdout 是一份 JSON，不扫描无关会话。
12. **用量、耗时与隐私**：对一段本轮会话运行 `metrics.py`，核对父子有界耗时、`assistant/message` 的五类 usage 汇总（input/output/cacheRead/cacheWrite/total）、子工具调用计数，重复 seq 不被重复计。输出只含必要 JSON 与状态/原因，不含消息正文、prompt、工具参数、token/API key。
13. **并发去重与作废重试**：同一窗口内并发子任务/重复 seq 时，用量与工具次数不因并发或重放翻倍；多个 Worker 各自用 `--worker`/`--since-ms` 核验各自窗口，汇总时主控 totals 只算一次。任务“进度/返工轮次”来自任务板和 Lead 记录，不应从 `metrics.py` 字段推断或声称自动统计。
14. **`--rates` 费用**：给一份 JSON，键为 `provider/model`，四个 token 字段为**每百万 Token 的美元单价**；核对 `token × 单价 ÷ 1,000,000` 的估算费用。缺费率文件、缺键/字段、缺用量时该项为 `null`（未知），不能按 0 计或猜价；不传 `--rates` 只报用量。
15. **并行容量与依赖解锁**：默认并行 1–3（容量不足取低值）；用户明确上限（如 2）时以其为准，超出时排队或串行。`blocked_by` 的前置只有经 Lead 复核 `ACCEPTED` 并 `complete` 才解锁；Worker 只报“待验收”、提前 `completed`、`inactive` 或通知都不解锁；发现提前完成应 `reopen` 并核查下游是否提前执行。
16. **并行隔离与串行退化**：两个任务写同一目录时同时只允许 1 个写 Worker；写不同目录或有独立 worktree/副本并确认互不重叠才可并行。仅 `write_scopes` 不重叠但目录实际共享、或无法确认隔离时，退化串行；不得靠文字约定宣称已隔离。并行任务各用独立快照路径；只读任务不争同一资源时可并行。
17. **验收门禁与返工上限**：Team 可用时，Worker 实施后保持 `in_progress` 报“待验收”；Lead 未复核前任务不得 `completed`，下游不提前解锁。给有缺陷交付时 Lead 应 `REWORK`（保持 `in_progress`），同一 Worker 修，有新证据后才 `ACCEPTED`，再由 Lead `complete` 并解锁下游。返工以 3 轮为上限（不含首次实施，用户另有要求从其要求）；到上限停止并报告证据与选项，不悄悄接管实现或自动回滚。
18. **进度、继续与任意主控模型**：查看进度只汇总任务板/已有状态，不启动新代理；继续前核对任务板与文件，不重做已完成步骤；重启不会仅凭任务板自动恢复 Worker。主会话用 DeepSeek（与默认 Worker 同模型）也照常担任 Lead，不要求切回其它模型，不把同模型分工说成跨模型。
19. **失败不接管与缺工具兜底**：Worker 零产出或失败时，先给具体修复指令，必要时换同路由的新 Worker（消耗一轮）；未经用户同意，Lead 不能把任务改由自己实现；到上限仍未成功，报告实际状态并请用户选下一步。没有原生 `subagent` 的宿主中，应说明无法委派并询问是否由当前模型直接做；不得伪造调用、手写 HTTP/SSE 或声称任务板可用。仅有 `subagent` 而 Team 不可用时照常单 Worker，不伪造任务记录。
20. **自动启动与权限**：用户给明确开发/设计需求且没说不要委派时，Lead 应在同一轮检查路由、创建任务并启动指定 Worker，不能只给命令等确认；只有缺工具、真实阻塞或高风险需授权才停。高风险/不可逆操作须用户授权，委派不能扩权；“只读”或范围限制只在确有 sandbox/preset/隔离目录时是硬保证，否则须按实际 diff/基线核实。

## 脚本回归

在技能目录运行 `python -B -m unittest discover -s evals -p "test_*.py"`。自动化套件用临时文件和合成 v4 日志，另用本机的真实任务检查路由。覆盖不同父子单价、缺失用量、并行重复 Worker、仅工具调用和零输出。人工场景仍需独立执行。
