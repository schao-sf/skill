# Antigravity Supervisor → DSH Worker (`antigravity_supervisor_dsh`)

在 **Antigravity** 中用当前会话模型担任 **Lead**（负责调研、设计、拆解、审查与验收），通过本地标准库桥脚本 `scripts/dsh_worker.py` 启动独立 **DSH headless Worker**（默认固定 `deepseek-official / deepseek-v4.1-flash / max`，支持用户显式指定 `fast / auto / strict` 或具体模型/强度），并基于文件基线、命令退出码与会话请求头日志做独立双重验收。

## 目录结构

- `SKILL.md`：Lead 执行规范（双技能宿主边界、档位规则、`doctor` 预检、Antigravity 异步后台调度、双重核验与 3 轮返工上限）。
- `scripts/dsh_worker.py`：DSH headless 桥（支持 `doctor`、`run`、`pull --meta/--full/--max-chars/--events-digest`、`cancel`；内置 UTF-8 管道保护、Windows 路径大小写归一、本轮毫秒窗口路由核验、超时进程树清理与 Token/工具错误统计）。
- `scripts/baseline.py`：SHA-256 范围基线工具（防链接穿越、防覆盖，支持 `--exclude-caches` 与 `--exclude-dir`）。
- `scripts/run_bridge_tests.py`：桥接与基线回归单元测试套件。
- `templates/`：自包含任务单 `task.md`（内联 Worker 回复模板）、`review-checklist.md`、`review-report.md`、`worker-report.md`。
- `references/antigravity-and-dsh.md`：宿主边界、CLI 契约、事件流与路由核验细则。
- `evals/`：人工验收清单 `cases.md` 与本机实测记录 `observations.md`（历史烟测运行归档在独立工作区 `~/.agents/skills/antigravity_supervisor_dsh-workspace/smoke/`，不混入技能安装包）。

## 快速自检与常用命令

```powershell
# 1. 一键环境预检
python -X utf8 -B "<skill>/scripts/dsh_worker.py" doctor

# 2. 运行桥接与基线全量单元测试
python -X utf8 -B "<skill>/scripts/run_bridge_tests.py"

# 3. 采集范围基线（放在会话 scratch 目录，排除测试字节码缓存）
python -X utf8 -B "<skill>/scripts/baseline.py" capture "<项目目录>" "<scratch>/snap-1.json" --exclude-caches

# 4. 启动只读/可写 Worker（带 900s 超时保护）
python -X utf8 -B "<skill>/scripts/dsh_worker.py" run `
  --cwd "<项目目录>" `
  --task-file "<scratch>/task-1.md" `
  --run-dir "<scratch>/run-1" `
  --permission-mode read-only `
  --timeout-sec 900

# 5. 查看元数据摘要 / 最终报告 / 脱敏事件诊断
python -X utf8 -B "<skill>/scripts/dsh_worker.py" pull --run-dir "<scratch>/run-1" --meta
python -X utf8 -B "<skill>/scripts/dsh_worker.py" pull --run-dir "<scratch>/run-1" --full
python -X utf8 -B "<skill>/scripts/dsh_worker.py" pull --run-dir "<scratch>/run-1" --events-digest
```
