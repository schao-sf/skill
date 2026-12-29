# 来源与本地取舍

本技能由本地需求综合多份公开 Agent Skills 实践，参考公开实现及其仓库约定后改写；未安装或调用上游技能，也未把上游规则整体复制。各仓库许可：`qa-skills`（MIT）、`claude-skills`（MIT）、`test-case-reviewer`（MIT）、`LambdaTest/agent-skills`（MIT）；`awesome-qa-skills` 根目录为 PolyForm Noncommercial 1.0.0（仅参考结构与评审理念，未复刻受许可限制的长文本）。以下供追溯，不构成运行依赖。

| 上游来源 | 借鉴 | 本地化处理 |
|---|---|---|
| [naodeng/awesome-qa-skills](https://github.com/naodeng/awesome-qa-skills) · test-case-writing / test-case-reviewer / test-case-reviewer-plus | 先锁定范围与材料可信度；独立推导应测义务；区分已确认事实/假设/缺口；Blocker/Critical/Major/Minor 与修改顺序；AI 建议不等于人工决定；只审与评审后改写的边界 | 融入本地万悟“一例一目的、标题纯场景、≤25 字、7 种用例类型、优先级 1–4、日志嵌入业务例、短标题”约束；不采用其许可下的长引用；严重度增补 Suggestion，工作建议结论保留人工决定边界 |
| [petrkindlmann/qa-skills](https://github.com/petrkindlmann/qa-skills) · test-case-management / test-suite-curation / ai-test-generation / risk-based-testing / ai-qa-review | 每条预期确定可判、一条用例一个业务规则、执行/预期分离；覆盖追踪要暴露未覆盖而非证明全覆盖；只模拟/静态观察不宣称运行通过；套件重复不能凭标题或覆盖率判删；不编造环境和阈值 | 不改写为自动化代码或 TestRail/Xray API 操作；保留手工/UAT/回归用途；重复判断明确业务目的和副作用，将工具/平台操作放进可选建议；风险只用于补测顺序和覆盖分析，不引入本技能不支持的评分规则 |
| [Jeffallan/claude-skills](https://github.com/Jeffallan/claude-skills) · test-master / code-reviewer / 项目约定 | 先理解意图，再分块评审；可操作反馈；发现优先分级；测试要可观察而非实现细节；具体优点与作者问题/待确认；简明路由到参考文件；从非标准输入说明限制 | 改写为用例评审，不审自动化代码；不继承其代码、TDD、工具约束或文档回链；把“问题—证据—影响—修改—复核”融入本地报告；保留中文化和本地模板优先 |
| [jovd83/test-case-reviewer](https://github.com/jovd83/test-case-reviewer) | artifact/mode 区分（手工用例 vs BDD，review/rewrite/generate）；oracle 强弱顺序；requirement-to-test 双向映射；测试义务/场景粒度/弱预期；按 MSS/EXT/ERR 及状态/边界等选方法；套件层次与 >20 只作为候选；不把代码当首要 oracle；严重度分级和用例质量协议 | 统一指令默认中文；融合本地万悟规则；BDD 仅抽出行为规格评审/改写，不要求安装上游；不复制其长模板、不复用自动化技能边界；不把“大而全报告”强加给只要求简短意见的用户 |
| [LambdaTest/agent-skills](https://github.com/LambdaTest/agent-skills) · test-plan-from-url、test-coverage-teardown、api-to-testcase-generator 等 | 输入事实与判断分离（站点事实/候选场景）；覆盖仅讲已读/已运行范围；traceability/覆盖结果必须基于真实运行；单接口/API 用例按契约拆分正/负/权限/边界/流程；不把计划/未运行当结果 | 不依赖 Kane/TestMu 商业服务或 CLI 账号，不复制其推广代码；将“先收集事实、再评审”与“NOT_RUN”落到 oracle 和报告；API 覆盖特别在检查表提示契约、边界与待确认状态码 |
| 本地 `test-case-writer`（同目录 `~/.agents/skills/`）及配套技能 | 万悟标题、步骤、前置、预期、类型、优先级、日志、模糊搜索、CSV 脚本；场景聚合与系统日志权威正文见 `test-case-writer/references/scenario-and-logs.md` | 独立评审/评分/BDD 用 `test-case-reviewer`；编写/修订及编写内校验用 `test-case-writer`；基线挑选/瘦身用 `baseline-case-selector`；禅道导入用 `zentao-case-generator` |

## 维护提醒

- 规则为本地实践改写，不是上游官方认证；若上游更新，不自动同步。
- 样例是假设需求，不能用作用户真实系统的产品规则；生成的报告也应保持这一边界。
