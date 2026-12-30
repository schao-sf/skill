# 审查结论
- 任务：TASK-{id}（类型：{research/design/review/diagnose/implement/fix/test/generate}）
- 结论：ACCEPTED／REWORK（连续第 {N} 轮；首次实施不计）
- 审查依据：{查看的 Diff 范围／约定产物；实际运行的验证命令及结果}
- 基线：`baseline.py check` 退出码 {0/1/2/未运行}；{变化是否都在允许范围；只读任务应为 0；错误须说明}
- 执行核验：`executionCompleted={true/false}`、`deliverableReady={true/false}`；`exitCode`、`hasFinal`、`reason`、`cwdMatches`、`toolErrorCodes`、`durationMs`、`usage.totalTokens`；证据 `{summary.json／session-id}`
- 路由：请求 `{provider/model/effort}` → 实际 `{provider/model/effort}`；三态 `{VERIFIED/MISMATCH/UNVERIFIED}`；{证据会话日志路径／缺口}
- 约定产物：{已交什么、是否符合类型要求；只读无写入不扣分；`test` 仅执行默认只读}
- 写任务基线：{开工 git 状态/已有改动/基线测试；新增失败与既有失败如何区分}
- 返工记录：{本次第 N 轮（上限 3）；对应 finding；新 run 目录／session}
- 未验证：{环境/访问限制；无则写无}

## 须修复（阻塞／重要）
- [阻塞] · {文件/区域}：{实际现象}；期望 {行为}；复验 {命令/步骤}
- [重要] · {文件/区域}：{实际现象}；期望 {行为}；复验 {命令/步骤}（没有则写无）

## 非阻塞建议
- {可后续处理的建议；无则写无}

## 下一步
- 按结论保留一项：
  - ACCEPTED：{可交付范围、剩余风险；确认阻塞与重要为空}
  - REWORK：{发给 Worker 的具体小修补单；连续第 N 次（上限 3）；说明相同 cwd 下用 `--session` 或新建 Worker}

规则：有任意“阻塞”或“重要”时必须 `REWORK`；只有“建议”不阻断验收。只读任务（含仅执行的 `test`）无写入、基线 `0` 不构成缺陷。