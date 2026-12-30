# Antigravity Supervisor → DSH Worker (`antigravity_supervisor_dsh`)

在 **Antigravity** 中由当前会话模型担任 **Lead**（负责调研、设计、微任务拆解、进度监督、审查与验收），通过统一桥脚本 `scripts/dsh_worker.py` 驱动本机 **DSH Worker**（支持默认 `headless` 独立进程与 `dsh-task-inbox` HTTP+SSE 热会话双后端），并基于 SHA-256 范围基线、命令退出码与会话请求头日志做独立双重验收。

## 目录结构

- `SKILL.md`：Lead 执行规范（双后端协同、默认 `deepseek-v4.1-flash/max` 与 `fast/auto/strict` 档位、微任务拆解、实时进度探针与检查点决策表、400k 上下文预算、脏会话防护、双重核验与 3 轮返工上限）。
- `scripts/dsh_worker.py`：统一双后端桥（`doctor`、`run --backend headless|inbox`、`status` 实时进度探针、`pull`、`cancel --reason`、`verify` 路由审计、`inbox` 透传；内置默认高密度文本 + `--json` 单行无损恢复、脱敏 `recent_tools` `xN` 折叠、单步上下文水位、`0 tool calls` 脏会话检测、稳定 Prompt Wrapper、UTF-8 BOM 剥离、细粒度 `TurnEndReason` 与同 session 互斥锁）。
- `scripts/dsh-inbox.mjs`：内置零依赖 `dsh-task-inbox` Node 22+ HTTP/SSE 客户端（用于热会话、`--compact`、checkpoint、审批/提问转发与 SSH/WSL `--remote`）。
- `scripts/baseline.py`：SHA-256 范围基线工具（防链接穿越、防覆盖，支持 `--exclude-caches`、`--exclude-dir` 与 PowerShell 5.1 安全的 `--compact` 输出）。
- `scripts/run_bridge_tests.py`：桥接与基线回归单元测试套件。
- `templates/`：自包含任务单 `task.md`、`review-checklist.md`、`review-report.md`、`worker-report.md`。
- `references/antigravity-and-dsh.md`：双后端契约、`dsh-task-inbox` 安装说明与遥测细则。

## 快速自检与常用命令

```powershell
# 1. 一键环境预检（同时体检 headless CLI 与 dsh-task-inbox 状态、桌面默认路由差异）
python -X utf8 -B "<skill>/scripts/dsh_worker.py" doctor

# 2. 运行桥接与基线全量单元测试
python -X utf8 -B "<skill>/scripts/run_bridge_tests.py"

# 3. 采集与核验范围基线（--compact 输出首行固定 clean/changed/error，防 PowerShell 5.1 吞退出码）
python -X utf8 -B "<skill>/scripts/baseline.py" capture "<项目目录>" "<scratch>/snap-1.json" --exclude-caches --compact
python -X utf8 -B "<skill>/scripts/baseline.py" check "<项目目录>" "<scratch>/snap-1.json" --compact

# 4. 默认 headless 后端派发（强制 deepseek-v4.1-flash + max；完成后直接输出高密度元数据与原文正文）
python -X utf8 -B "<skill>/scripts/dsh_worker.py" run `
  --cwd "<项目目录>" `
  --task-file "<scratch>/task-1.md" `
  --run-dir "<scratch>/run-1" `
  --permission-mode read-only

# 5. 运行中实时进度探针 & 带原因取消
python -X utf8 -B "<skill>/scripts/dsh_worker.py" status --run-dir "<scratch>/run-1"
python -X utf8 -B "<skill>/scripts/dsh_worker.py" cancel --run-dir "<scratch>/run-1" --reason "retry loop on pytest"

# 6. dsh-task-inbox 热会话通道（需先在 DSH Desktop 插件管理安装 https://github.com/CJYLZS/dsh-task-inbox 并重启）
python -X utf8 -B "<skill>/scripts/dsh_worker.py" run `
  --backend inbox `
  --cwd "<项目目录>" `
  --task-file "<scratch>/task-1.md" `
  --run-dir "<scratch>/run-2" `
  --permission-mode workspace-write `
  --checkpoint 300
python -X utf8 -B "<skill>/scripts/dsh_worker.py" inbox status
python -X utf8 -B "<skill>/scripts/dsh_worker.py" verify --run-dir "<scratch>/run-2"
```
