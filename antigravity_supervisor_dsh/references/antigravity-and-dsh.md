# Antigravity 宿主与 DSH Headless 桥接口契约

本文档记录 `antigravity_supervisor_dsh` 依赖的本机宿主环境与 CLI 契约；跨机器迁移或升级 DSH / Antigravity 后可通过 `python -X utf8 -B scripts/dsh_worker.py doctor` 快速复核。

## 1. 宿主分工与双技能边界

- **Antigravity（Lead 宿主）**：保持当前会话模型与思考强度担任 Lead。全局技能目录 `~/.gemini/config/skills/antigravity_supervisor_dsh/` 与 `~/.agents/skills/` 均会被 Antigravity 发现加载。
  - 在 Antigravity 中执行主从协作时**只使用 `antigravity_supervisor_dsh`**（通过终端调用 `dsh_worker.py`）；
  - `~/.agents/skills/dsh-supervisor` 仅面向 DSH 桌面宿主内部的原生 `subagent` / `list_subagent_models` 工具，在 Antigravity 中不加载；
  - Antigravity 自身的 `invoke_subagent` 工具启动的是 Antigravity 内部模型，**不能**用来代替 `dsh_worker.py`。
- **DSH（Worker 宿主，`@deepseek-ai/dsh 0.4.0-rc.1`）**：每个任务启动独立 `--profile headless` 子进程，不监听端口、不侵入或修改用户桌面 DSH 会话配置。

## 2. DSH 可执行文件、路由覆盖与凭据复用

- **真实入口**：`<DSH 安装目录>/DeepSeek Harness.exe` + 环境变量 `ELECTRON_RUN_AS_NODE=1` + 安装包内 `resources/app.asar/dsh/node_modules/@deepseek-ai/dsh/lib/bin.js`（系统 `PATH` 上同名的 系统 `PATH` 上同名的 `dsh.exe` 是另一套工具，桥不会调用它；`.asar` 内部路径不能用常规 `Path.exists()` 探测，由子进程启动实证）。
- **子进程调用形态**：

  ```text
  <DeepSeek Harness.exe> <bin.js> --profile headless --patch <run-dir>/worker.patch.yml --permission-mode <mode> --approval-policy never --json [--session-id <id>] -
  ```

  任务契约经 `stdin`（`-`）UTF-8 传入，避免命令行转义截断。
- **路由与档位映射**：
  - 默认 / `default` / `strict` → `deepseek-official` / `deepseek-v4.1-flash` / `reasoningEffort: max`；
  - 用户显式指定 `fast` → `low`；`auto` → Lead 按复杂度选 `low|high|max`（若直接传 `--effort auto` 给 CLI，只读默认 `high`、写模式默认 `max`）；具体 `off|low|high|max` 优先于别名。
  - `--profile headless` 静态默认并非 `v4.1-flash + max`，且默认关闭凭据存储；桥每次在 `run-dir` 生成子进程专属 `worker.patch.yml`，写入目标 `model`、`reasoningEffort`、桌面 `profiles/desktop/cordis.patch.yml` 中 `llm-deepseek` 的合规 `baseURL`（若存在且未显式覆盖），并在 `~/.dsh/.credentials.yaml` 存在时设 `credentials.disabled: false`，**全程不读取、不落盘明文密钥**。

## 3. NDJSON 事件流、时间窗口路由核验与摘要字段

- **标准输出事件流（`events.ndjson`）**：
  - `session`：含 `sessionId` 与 `cwd`（桥使用 `os.path.normcase(os.path.realpath(...))` 做 Windows 大小写及软链接归一比对 `cwdMatches`）。
  - `status`：`turn_start` / `step_start` / `step_end`（含 `usage` 四类 Token 与 `totalTokens`）/ `turn_end`。
  - `tool_call` / `tool_result`：`status="completed"` 仅表示工具调用返回，`status="error"` 时含 `error.code`（如只读模式下写文件触发 `FS_SANDBOX_DENIED`）。
  - `final`：`reason.kind == "completed"` 且 `text` 为最终回复正文。注意：工具被沙箱拒绝后模型可能正常结束（`reason.kind="completed"`）但 `text` 为空；因此桥同时输出 `executionCompleted`（进程与路由完成）和 `deliverableReady`（进程路由完成 **且** `finalTextNonEmpty=true`），空回复默认返回退出码 `1`。
- **本轮时间窗口路由核验（`routeCheck`）**：
  - 会话日志位于 `$DSH_HOME/sessions/<workspace-slug>/<sessionId>/session.v4.jsonl.zstd`（本机 Python 已装 `zstandard`）。
  - 每条 `request/header` 事件带毫秒时间戳 `time` 与 `data.header.config`（`provider / model / reasoningEffort`）。
  - 桥在启动子进程前记录 `startedMs`，**仅提取 `event.time >= startedMs` 的本轮请求头**核验路由三态（`VERIFIED / MISMATCH / UNVERIFIED`），确保 `--session` 多轮续接或用户同意的返工换档不会被首轮历史记录误判 `MISMATCH`，也不会在续接轮未发请求时拿旧日志冒充 `VERIFIED`。

## 4. 异步执行、超时进程树回收与基线降噪

- **Antigravity 终端调度**：Antigravity 的 `run_command` 最多同步等待 10 秒后自动后台化并在结束时推送系统通知；Lead 应设 `WaitMsBeforeAsync: 10000` 与合理的 `NotificationTimeoutSeconds`，后台化后结束回合等待唤醒。
- **超时与取消**：`dsh_worker.py run` 默认 `--timeout-sec 900`；超时、中断或调用 `dsh_worker.py cancel --run-dir <run>` 时，在 Windows 上调用 `taskkill /F /T /PID` 清理整个子进程树并落盘 `process.json` / `summary.json`。
- **基线缓存降噪**：`baseline.py` 除默认排除 `.git` 外，支持 `--exclude-caches`（排除 `__pycache__ / .pytest_cache / .mypy_cache / .ruff_cache / .hypothesis / *.pyc`）与 `--exclude-dir <目录名>`（如 `node_modules`、`.venv`），排除配置持久化在快照中供 `check` 自动复用。
