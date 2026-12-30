# Antigravity → DSH Skill 本机实测记录（更新至 2026-12-30）

环境事实：Windows PowerShell 5.1、Python 3.13.10（含 `zstandard`）、`@deepseek-ai/dsh 0.4.0-rc.1`（`<DSH 安装目录>/DeepSeek Harness.exe`）、Antigravity 桌面宿主。历史烟测产物归档于 `~/.agents/skills/antigravity_supervisor_dsh-workspace/smoke-20261229/`。

## 已实证能力矩阵

| 验证维度 | 实测结果 | 关键证据 |
|---|---|---|
| **Antigravity 宿主发现与双技能分流** | Antigravity 成功发现并加载 `~/.gemini/config/skills/antigravity_supervisor_dsh`（下划线名正常加载）；已与 `~/.agents/skills/dsh-supervisor` 完成宿主分流说明 | 当前 Antigravity 会话技能表实证加载，且明确禁止混用 `invoke_subagent` |
| **`doctor` 一键预检** | `python -X utf8 -B scripts/dsh_worker.py doctor` 返回 `ok=true`、`zstandardAvailable=true`、`credentialsStorePresent=true`、`baseUrlSource="desktop-config"` | 零密钥泄露，1 秒内完成全部环境前提校验 |
| **Antigravity 异步后台调度 + 跨档位同会话续接** | 在真实 Antigravity 会话中通过 `run_command`（10s 自动转后台 + 完成唤醒通知）连续跑通：<br>① 首轮小写正斜杠 `--cwd c:/...` + `--effort fast` → 实际请求头 `reasoningEffort="low"`，`cwdMatches=true`，`routeCheck="VERIFIED"`，含 `✅` Unicode 输出无 GBK 编码崩溃；<br>② 次轮同 `--session` 切回 `--effort strict` → 按 `startedMs` 毫秒窗口隔离首轮日志，精准核验 `reasoningEffort="max"` 为 `routeCheck="VERIFIED"`，`deliverableReady=true` | 会话 `session-e27575ee-9bdf-451a-943a-af1519c3c08e`（`session.v4.jsonl.zstd`） |
| **只读沙箱拦截与空回复保护** | `--permission-mode read-only` 下写工具被 `FS_SANDBOX_DENIED` 拒绝且基线 `0` 变化；当 `final.text` 为空时 `deliverableReady=false` 且桥退出码为 `1`（同时 `toolErrorCodes=["FS_SANDBOX_DENIED"]` 与 `pull --events-digest` 可直接定位） | 归档 `run-7` + `ScanEventsTests` |
| **可写任务与基线缓存降噪** | `workspace-write` 正常落盘并通过 `baseline.py check` 检出 `added/modified`；开启 `--exclude-caches` / `--exclude-dir` 后，运行期间 `__pycache__/*.pyc`、`.pytest_cache`、`node_modules` 变化不触发假阳性越界告警，而真实源码修改仍精准返回退出码 `1` | `run_bridge_tests.py`（22 项全绿）+ `test_baseline.py`（23 项安全套件全绿）+ 现场烟测 |

## 已知边界与跨环境注意

- DSH 可执行路径、ASAR `bin.js` 位置与桌面网关自动复用依赖本机 DSH 安装；换机器或升级版本后先跑 `dsh_worker.py doctor` 复核。
- 当前桥仅针对 `deepseek-official` provider 生成临时 `worker.patch.yml`，非 `deepseek-official` provider 暂不支持。
- `baseline.py` 仅校验传入的 `<目标目录>` 内部相对变化，目标目录外的副作用仍需结合 `git status` 与权限模式共同约束。
