# 基线、路由与用量

本文件是 [SKILL.md](../SKILL.md) 的配套说明。命令按技能目录的 `scripts/` 约定写；若技能被安装到别处，用其 `scripts/baseline.py`、`scripts/metrics.py` 的实际路径。输出只用于核验，不修改源码、不清理用户改动。不要贴原始日志或工作区内容。

## 限定范围基线：`scripts/baseline.py`

**所有任务**（含 `research`/`design`/`review`/`diagnose` 与仅执行的 `test`）在派发前和收到交付后各做一次，快照放在**目标目录之外**：

```text
python -B scripts/baseline.py capture <目标目录> <范围外快照文件>
python -B scripts/baseline.py check <目标目录> <快照文件>
```

无额外标志（不支持 `--json`/`--help`），stdout 为单行精简 JSON。`capture` 成功给 `ok:true,entries,links`；`check` 给 `ok:true,changed,added[],removed[],modified[]`（相对路径，字典序）；错误给 `ok:false,error`（常见 `usage`、`snapshot_inside_target`、`snapshot_exists`、`snapshot_invalid`、`unreadable_entry` 等，退出码 `2`）。

| 退出码 | 含义 | 处理 |
|---|---|---|
| `0` | `capture` 成功；`check` 无变化 | 只读任务的预期结果；写任务若完全无变化，检查是否未交付 |
| `1` | `check` 发现新增/删除/修改 | 逐项核对是否都在允许范围；越界或只读/仅执行测试任务被写 → `REWORK` |
| `2` | 参数、快照、权限或执行错误 | 记为 `BASELINE ERROR/UNAVAILABLE`，不能当作无变化 |

- 范围：目标目录内的已有改动、未跟踪和隐藏文件；**任何层级的 `.git` 条目（文件或目录）都排除且不进入**（`.gitignore`/`.github` 照常纳入）。
- 符号链接/junction/reparse **不跟随、不打开外部目标**，但会作为一条 `kind=link` 条目记录（按 readlink 目标字符串哈希）：改链接目标或路径算 `modified`，外链所指文件的内容变化不在基线内，不要声称已覆盖。
- 无法读取/哈希的文件、无法枚举的目录或特殊文件：直接退出 `2`，不跳过；`capture` 拒绝覆盖任何已存在路径（含悬挂链接），`check` 要求快照是普通文件（不跟随 symlink/reparse）。
- 快照必须在目标目录外，拒绝写入目标目录内或覆盖已有快照；范围变化要重新 `capture`，并行任务各用独立快照路径。快照是哈希清单，不是备份，不能回滚，也不会自行阻止写入。
- 基线只说明“相对快照变了什么”，不能证明是谁改的。`1` 时看变更明细，并结合开工时记录的 `git status --short`、`git diff`、已有未提交改动/归属及用户或 Lead 自己的操作归因。`.git` 内部变化（如提交、stash）不在基线内，另用 git 核对。写任务仍要保留原有 git 基线和基线测试结果/已知失败，用来区分既有问题与本次引入。
- 命令/Python 不可用、脚本报错、快照缺失或损坏：写明 `BASELINE UNAVAILABLE/ERROR` 与原因，用可用的只读方式补充并标明局限；**不得写“无变化”或据此给 `ACCEPTED`**。
- 只读无写入不是缺陷：`research`/`design`/`review`/`diagnose` 与只执行现有测试的 `test`，`0` 变化属正常，按 [任务类型与验收产物](../SKILL.md#任务类型与验收产物) 验约定产物。`test` 只有在任务单要求编写/修改测试时才按写任务处理。写任务即使 `0` 变化也不能自动通过：`implement`/`fix`/`generate` 要有约定产物，`test` 编写要有测试变更或写明未写入的约定产物形式。

## DSH v4 路由与用量：`scripts/metrics.py`

在 DSH v4 会话中，从当前 `DSH_SESSION_ID` 找到父会话目录，再传 `--session-dir`；不扫描无关日志：

```powershell
$sessionDir = Join-Path (Join-Path $env:DSH_HOME "sessions\<工作区分组>") $env:DSH_SESSION_ID
python -B scripts/metrics.py --session-dir $sessionDir --worker <名称> --provider deepseek-official --model deepseek-v4.1-flash --effort max [--since-ms <本次起点毫秒>] [--rates <JSON文件>]
```

示例采用默认路由。使用 fast、auto 或用户指定的路由时，把三个参数改成任务单实际请求的值。路径和名称有空格时请加引号。

可选参数只在需要时给：`--since-ms` 用本次派发前记录的毫秒时间戳（`Date.now()`），避免同名 Worker、旧轮和此前并发的记录混入；`--rates` 填真实有效价目。

### 输入与边界

- 父会话目录内有 `session.v4.jsonl.zstd`（解压需 Python 的 `zstandard` 包）或 `session.v4.jsonl`。都没有、解压失败或缺 `zstandard`：结果 `UNVERIFIED`/无法核验，要报告原因，不能写成已核验；不要为此安装依赖或改读未授权来源。
- 脚本由父日志 `subagent/catalog` 的 `data.name` 与 `childId` 关联同级子会话目录，并校验 childId 与归属，防路径穿越；重名子代理、旧轮或无界窗口不能当作本轮。
- 核验本轮必须给 `--since-ms`，用派发前记下的毫秒起点。省略时统计整个会话，只能标 `UNVERIFIED`。父会话先前的模型选择只用于父会话计价。子路由只能由关联子会话中的 `model/selection` 证明。复用同一 Worker 返工时沿用最初派发时间，并单独核对返工消息和交付物。

### 三态与回复结果

| 值 | 含义 | 能怎么说 |
|---|---|---|
| `VERIFIED` | 当前轮请求与实际 `model/selection` 的 `data.provider`/`data.model`/`data.reasoningEffort` 全一致，身份/窗口明确 | 路由相符；不等于验收通过 |
| `MISMATCH` | 已确认身份的子会话中，任一请求字段与实际值不同 | 不能声称按指定路由执行；报告差异并按需 `REWORK` |
| `UNVERIFIED` | 缺日志/字段、不可解码、重名/旧轮歧义、childId 无法校验或窗口无界 | 不能写成已核验；不得给 `ACCEPTED`，除非按任务要求补到证据 |

- **回复结果单列**（`replied`）记录窗口内是否有非空助手文字。仅有工具调用、推理事件或 `turn/end` 均不算文字回复。通过 `send_message` 提交的报告需由 Lead 另行核实。无回复**不改变**路由三态（路由一致仍 `VERIFIED`），但无约定产物就不能 `ACCEPTED`，按未完成/阻塞处理。
- 启动返回、通知、`inactive` 都不等于 actual 路由或完成；`VERIFIED` 也不等于验收通过。

### 输出要点（`schemaVersion: 1`）

stdout 只有一份 JSON；退出码 `0` 表示成功产出 JSON（即使内容为 `MISMATCH`/`UNVERIFIED`/未找到子会话），`1` 为致命数据错误（`ok:false` + `error{code,message}`），`2` 为 CLI 用法错误。以实际实现为准，下面仅列核验时看的字段：

- `route{expected,actual,verdict,evidence{...}|null,replied,reason}`：三态、证据（session/seq/time）和有无回复。
- `parent`/`child`：`found`、`startMs`、`endMs`、`elapsedMs`、`usage{inputTokens,outputTokens,cacheReadTokens,cacheWriteTokens,totalTokens}`、`usageEvents`；子侧另有 `replied`、`assistantMessages`、`toolDispatchStarts`。
- `window{sinceMs,untilMs,sinceSource}`：本轮有界区间。
- `cost{currency:"USD",estimated:true,total,parent,child}`：费用估算，缺数据为 `null`，见下。
- 顶层 `ok`（成功后为 true）、`worker`、`warnings[]`（歧义、缺数据等说明）。

### 汇总口径

- **用量**：汇总有界窗口内 `assistant/message` 的 `data.usage` 五类 token，按 `seq` 对有界窗口内重复事件去重，并发不会把同一事件累计两次。
- 多个 Worker 使用相同请求路由时，重复传 `--worker dev --worker qa` 和一个共同的 `--since-ms`。结果 `workers[]` 列出各自路由和指标，`usage` 与 `cost` 按唯一子会话汇总，主控只计一次。`elapsedMs` 为整个窗口的经过时间。不同请求路由需分别核验，再取同一窗口的父用量一次和各子用量各一次。
- **进度/返工不来自脚本**：任务进度、返工轮次、是否 `ACCEPTED` 以 Team 任务板和 Lead 记录为准。`metrics.py` 只提供耗时、用量、`assistantMessages`、`toolDispatchStarts` 等可观测计数，不推断验收状态。
- **只报必要 JSON**：不输出消息正文、prompt、工具参数、凭据；不要把原始 v4 日志或整个会话目录贴到任务板/回复。

### 费率（可选 `--rates`）

`--rates` 是 JSON 文件，键为 `provider/model`，值为四个 token 类的**每百万 Token 的美元单价**。示例数值只示结构、不是报价：

```json
{
  "deepseek-official/deepseek-v4.1-flash": {
    "inputTokens": 0.00,
    "outputTokens": 0.00,
    "cacheReadTokens": 0.00,
    "cacheWriteTokens": 0.00
  }
}
```

费用按 `token 数 × 每百万 Token 的美元单价 ÷ 1,000,000` 计算；以实际 `model/selection` 的 provider/model 查表。缺费率文件/键/字段、缺用量或记录不完整 → 该侧费用 `null`（未知），不按 0 计、不猜价；没有可靠价目就省略 `--rates`，只报用量。`cost.estimated:true` 表示估算，不是账单。

脚本缺失/报错时如实记为“未核验/工具不可用”并保留原因；若人工读 v4 日志，仍按同一三态与回复分离标准记录，且不得泄露正文。

## 与验收的衔接

复核顺序：约定产物（按任务类型）→ 基线 `check` 退出码与范围（以及写任务的 git/测试基线）→ 路由三态与是否有回复 → 验证命令与退出码 → 审查清单与结论。关键证据缺失或矛盾要写清是待补证据还是 `REWORK`；`REWORK` 后保持 `in_progress`，`ACCEPTED` 后才由 Lead `complete` 并解锁 `blocked_by` 下游。
