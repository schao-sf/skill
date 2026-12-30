# Antigravity 宿主与 DSH 双后端桥接口契约

本文档记录 `antigravity_supervisor_dsh` 依赖的本机宿主环境、`headless` CLI 与 `dsh-task-inbox` HTTP+SSE 双后端契约；跨机器迁移或升级 DSH / Antigravity 后可通过 `python -X utf8 -B scripts/dsh_worker.py doctor` 快速复核。

## 1. 宿主分工与双技能边界

- **Antigravity（Lead 宿主）**：保持当前会话模型与思考强度担任 Lead。全局技能目录 `~/.gemini/config/skills/antigravity_supervisor_dsh/` 与 `~/.agents/skills/` 均会被 Antigravity 发现加载。
  - 在 Antigravity 中执行主从协作时**只使用 `antigravity_supervisor_dsh`**；
  - `~/.agents/skills/dsh-supervisor` 仅面向 DSH 桌面宿主内部的原生 `subagent` / `list_subagent_models` 工具，在 Antigravity 中不加载；
  - Antigravity 自身的 `invoke_subagent` 启动的是 Antigravity 内部模型，**不能**用来代替 `dsh_worker.py`。

## 2. 双执行后端对比与切换

### 2.1 `headless` 后端（默认）
- **真实入口**：`<DSH 安装目录>/DeepSeek Harness.exe` + `ELECTRON_RUN_AS_NODE=1` + `resources/app.asar/dsh/node_modules/@deepseek-ai/dsh/lib/bin.js`（忽略 `PATH` 上同名的 系统 `PATH` 上同名的 `dsh.exe`；`.asar` 内部路径不能用常规 `Path.exists()` 探测）。
- **子进程形态**：
  ```text
  <DeepSeek Harness.exe> <bin.js> --profile headless --patch <run-dir>/worker.patch.yml --permission-mode <mode> --approval-policy never --json [--session-id <id>] -
  ```
- **核心优势**：
  - 每次生成独立 `worker.patch.yml`，强制锁定 `deepseek-official / deepseek-v4.1-flash / <effort>`（不修改 Desktop 配置、不落盘明文密钥），自动复用 Desktop 中 `llm-deepseek.baseURL` 与 `~/.dsh/.credentials.yaml`；
  - 不需要 DSH Desktop GUI 打开，零插件依赖，自带同 `--session` 互斥锁（`<dsh-home>/.supervisor-locks/<sessionId>.lock`）。

### 2.2 `inbox` 后端（集成 `CJYLZS/dsh-task-inbox`）
- **安装要求（DSH Desktop 插件侧）**：
  - 本机 DSH `0.4.0-rc.1` 限制 `desktop` profile 仅由 Electron 应用插件管理器维护（`dsh plugin --profile desktop` 会提示 `profile "desktop" is managed exclusively by the Electron application`）。
  - 在 DeepSeek Harness Desktop 打开 **插件管理（Plugin Manager）**，粘贴仓库地址 `https://github.com/CJYLZS/dsh-task-inbox` 安装并**重启 DSH Desktop**；加载后 `autoStart: true` 会自动监听 `127.0.0.1:<ephemeral>` 并写入 `~/.dsh/inbox/server.json`（可用 `/inbox status` / `/inbox on` / `/inbox off` 控制）。
- **客户端集成**：本技能已内置零依赖客户端 `scripts/dsh-inbox.mjs`（需 Node.js ≥ 22.19），通过 `dsh_worker.py run --backend inbox` 或 `dsh_worker.py inbox <子命令>` 统一调用。
- **能力与边界**：
  - 支持 GUI 实时可见与接管、热会话复用、`--session <id> --compact` 历史压缩、`--checkpoint <sec>` 无硬超时进度探针、权限审批转发（`approve`/`reject`）、模型提问/方案评审转发（`answer`）、以及联动 `dsh-remote-development` 的 `--remote <machine>:/<path>`（SSH/WSL）。
  - **路由注意**：`dsh-task-inbox` 继承 DSH Desktop 的当前默认路由（`profiles/desktop/cordis.patch.yml` 的 `agent-default-model`）。`doctor` 会主动比对并提示差异；`run --backend inbox` 结束后仍会对 `session.v4.jsonl.zstd` 做独立 `routeCheck`，若桌面默认路由与请求路由不符会返回 `route_mismatch`（仅用户明确授权时传 `--allow-desktop-route`）。

## 3. 实时进度、高密度输出与上下文遥测

- **实时进度探针（`status --run-dir <run>`）**：
  - 增量解析正在写入的 `events.ndjson` 与 `process.json`，通过 OS PID 探测确认存活状态，输出 `elapsed`、`idle`、`phase`、`calls`、`steps`、`ctx` 及脱敏 `tools` 轨迹（仅提取白名单键 `path`/`file_path`/`command`/`pattern` 等 ≤40 字符线索，连续相同调用折叠为 `xN`）。
- **高密度文本输出 + PowerShell 5.1 退出码防护**：
  - Windows PowerShell 5.1 外层 `powershell.exe -Command` 会把所有非零退出码折叠为 `1`。
  - `dsh_worker.py` 默认输出首行固定阶段词（`ok`/`done`/`running`/`checkpoint`/`approval`/`question`/`empty_answer`/`route_mismatch`/`timeout`/`session_busy`/`unreachable`/`error`/`cancel`/`verified`）+ 单行紧凑 `k=v` + `---` 后原文正文；加 `--json` 可无损取回单行紧凑 JSON。
  - `baseline.py` 保留默认 JSON 兼容性，并新增 `--compact` 模式（首行固定 `captured`/`clean`/`changed`/`error`）。
- **上下文水位与脏会话检测**：
  - `scan_events()` 除统计总 `usage` 外，单独提取最后一步 `step_end` 的 `inputTokens + cacheReadTokens + cacheWriteTokens` 作为 `lastContextTokens`，结合 `contextWindow` 计算 `contextRatio`（渲染 `ctx=140k(14%)`），支撑 400k 上下文预算规则。
  - 异常结束或取消时若 `toolCallCount == 0` 且存在 `sessionId`，标记 `sessionPolluted=true`，防止把残留悬空 prompt 的脏会话误续接。
- **Prompt Wrapper 与 BOM / `TurnEndReason` 处理**：
  - 任务文件以 `utf-8-sig` 读取（自动剥离 PowerShell 5.1 UTF-8 BOM）。
  - 默认附加稳定尾缀 `[supervisor-runtime-rules]`（沙箱/ACL 错 fail-fast、Windows/WSL 路径转换、结构化摘要要求；`--no-wrap` 可关闭）。
  - 显式区分 `completed`/`max-tokens`/`blocked`/`aborted`/`timeout`/`error` 并附带 `reasonHint`。

## 4. 本轮时间窗口路由核验与基线降噪

- **时间窗口路由核验**：`actual_route()` 从 `$DSH_HOME/sessions/<workspace-slug>/<sessionId>/session.v4.jsonl(.zstd)` 仅提取 `event.time >= startedMs` 的请求头，核验 `VERIFIED / MISMATCH / UNVERIFIED`；多轮续接或 `inbox` 经 `wait`/`approve`/`answer` 结束后均可用 `dsh_worker.py verify --run-dir <run>` 独立复核。
- **超时回收与基线降噪**：`headless` 超时/取消时用 `taskkill /F /T /PID` 清理整个 Windows 进程树并记录 `--reason`、释放 session 锁；`baseline.py` 支持 `--exclude-caches` 与 `--exclude-dir`（持久化于快照中）及 `--compact`。
