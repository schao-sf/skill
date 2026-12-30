"""Deterministic QA output auditor for test-case-writer benchmark runs.

Audits generated response text (Markdown / PlantUML) and optional CSV artifacts for:
1. No leaked internal self-check process (`检查1：场景是否合理`, `强制自检过程`, etc.).
2. Zero developer implementation jargon (`回显`, `落库`, `入库`, `持久化`, `前端渲染`, `前后端校验`, `调接口`, `DOM`) in functional test outputs.
3. Optional domain-isolation guard (e.g., `--forbid-terms 系统日志,操作日志,一级平台,二级平台,准入,阻断` for cross-domain SaaS eval).
4. Optional PlantUML mindmap purity audit (`--puml-only`: pure mindmap block, leaf count, leaf length <=25, no prefix verbs, no `[P1]`/ID tags, no check suffixes).
5. Optional CSV structural & clarity pass via `check_clarity.py --structure`.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
CHECK_CLARITY = SKILL_DIR / "scripts" / "check_clarity.py"

SELF_CHECK_LEAK = re.compile(
    r"检查\s*[1-6]\s*[：:]\s*(?:场景是否合理|步骤是否完整|预期结果是否精简|前置条件是否必要|测试数据是否最小化|标题与元数据)"
    r"|生成后强制(?:优化)?自检过程|自检整改过程"
)
LITERAL = re.compile(r'【[^】]*】|“[^”]*”|「[^」]*」|《[^》]*》|`[^`]*`|"[^"]*"')
DEV_JARGON = re.compile(
    r"回显|落库|入库|持久化|前端渲染|页面渲染|前端校验|后端校验|服务端校验|服务端拦截|调接口|组件置脏|\bDOM\b"
)
STATIC_UI_CONCAT_NOISE = re.compile(
    r"(?:显示|展示|进入|切换至?)\s*【[^】]{1,20}】[^。；;，,]{0,6}[，,、]\s*(?:可|支持)(?:选择|设置|输入|填写|配置|勾选)"
)
TITLE_VERB_PREFIX = re.compile(r"^(?:测试|验证|检查|核对)")
TITLE_TAG_NOISE = re.compile(r"\[P[1-4]\]|\bTC-\d+\b|\bBL-\d+\b|[。！!；;？?]$")
TITLE_CHECK_SUFFIX = re.compile(
    r"(?:并|后)?(?:查看|核对|检查)(?:操作|系统|审计)?日志|(?:并|后)查看.{0,6}告警|(?:保存|新增|修改|删除)(?:成功|失败)$|提示(?:错误|失败)"
)


def audit_puml(text: str):
    results = []
    stripped = text.strip()
    # Allow optional ```plantuml ... ``` fence around pure mindmap
    unwrapped = re.sub(r"^```(?:plantuml|puml)?\s*|\s*```$", "", stripped, flags=re.I).strip()
    pure = unwrapped.startswith("@startmindmap") and unwrapped.endswith("@endmindmap")
    results.append({
        "check": "纯导图输出（无多余正文、统计表或附录）",
        "passed": pure,
        "evidence": "仅含 @startmindmap...@endmindmap" if pure else f"首尾含非导图内容: {stripped[:60]} ... {stripped[-60:]}",
    })
    nodes = []
    for ln in unwrapped.splitlines():
        m = re.match(r"^(\*+)\s+(.*)$", ln.strip())
        if m:
            nodes.append((len(m.group(1)), m.group(2).strip()))
    leaves = []
    for i, (depth, name) in enumerate(nodes):
        next_depth = nodes[i + 1][0] if i + 1 < len(nodes) else 0
        if next_depth <= depth and depth > 1:
            leaves.append(name)

    results.append({
        "check": "导图至少包含5个业务场景叶子节点",
        "passed": len(leaves) >= 5,
        "evidence": f"提取到 {len(leaves)} 个叶子: {leaves}",
    })
    bad_leaves = []
    for lf in leaves:
        reasons = []
        if len(lf) > 25:
            reasons.append(f"超25字({len(lf)})")
        if TITLE_VERB_PREFIX.search(lf):
            reasons.append("含禁用前缀动词")
        if TITLE_TAG_NOISE.search(lf):
            reasons.append("含编号/优先级/句末标点")
        if TITLE_CHECK_SUFFIX.search(lf):
            reasons.append("拼接了预期断言或日志后缀")
        if reasons:
            bad_leaves.append(f"{lf} -> {','.join(reasons)}")
    results.append({
        "check": "所有导图叶子标题纯净、≤25字、无禁用动词与断言后缀",
        "passed": len(bad_leaves) == 0 and len(leaves) > 0,
        "evidence": "全部合规" if not bad_leaves else "; ".join(bad_leaves),
    })
    return results


def main():
    parser = argparse.ArgumentParser(description="Audit test-case-writer eval outputs deterministically.")
    parser.add_argument("--response", type=Path, required=True, help="Markdown/text response file from agent")
    parser.add_argument("--csv", type=Path, default=None, help="Optional generated CSV file to check via check_clarity.py")
    parser.add_argument("--forbid-terms", default="", help="Comma-separated domain terms that must NOT appear")
    parser.add_argument("--puml-only", action="store_true", help="Audit response as pure PlantUML mindmap")
    parser.add_argument("--out-json", type=Path, default=None, help="Optional path to save audit JSON")
    args = parser.parse_args()

    text = args.response.read_text(encoding="utf-8")
    checks = []

    leak_hits = SELF_CHECK_LEAK.findall(text)
    checks.append({
        "check": "静默执行自检（未在输出中泄露6项自检过程清单）",
        "passed": len(leak_hits) == 0,
        "evidence": "无自检过程泄露" if not leak_hits else f"命中: {leak_hits}",
    })

    prose = LITERAL.sub(" ", text)
    jargon_hits = list(dict.fromkeys(DEV_JARGON.findall(prose)))
    checks.append({
        "check": "零开发专业术语（无回显/落库/入库/持久化/渲染/前后端校验/调接口）",
        "passed": len(jargon_hits) == 0,
        "evidence": "0 处开发术语" if not jargon_hits else f"命中: {jargon_hits}",
    })

    ui_noise_hits = list(dict.fromkeys(STATIC_UI_CONCAT_NOISE.findall(text)))
    checks.append({
        "check": "无过渡页静态控件拼接噪音（无“显示/展示【…】，可/支持选择/设置…”）",
        "passed": len(ui_noise_hits) == 0,
        "evidence": "0 处静态控件拼接噪音" if not ui_noise_hits else f"命中: {ui_noise_hits}",
    })

    if args.forbid_terms.strip():
        forbidden = [t.strip() for t in args.forbid_terms.split(",") if t.strip()]
        hit_forbid = [t for t in forbidden if t in text]
        checks.append({
            "check": f"跨业务域隔离（未机械套用: {','.join(forbidden)}）",
            "passed": len(hit_forbid) == 0,
            "evidence": "未出现跨领域套用词" if not hit_forbid else f"命中: {hit_forbid}",
        })

    if args.puml_only:
        checks.extend(audit_puml(text))

    if args.csv is not None:
        if not args.csv.exists():
            checks.append({
                "check": "CSV 静态结构与清晰度校验 (check_clarity.py --structure)",
                "passed": False,
                "evidence": f"CSV 文件不存在: {args.csv}",
            })
        else:
            res = subprocess.run(
                [sys.executable, "-I", "-X", "utf8", str(CHECK_CLARITY), "--structure", str(args.csv)],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            checks.append({
                "check": "CSV 静态结构与清晰度校验 (check_clarity.py --structure)",
                "passed": res.returncode == 0,
                "evidence": (res.stdout + res.stderr).strip(),
            })

    passed_cnt = sum(1 for c in checks if c["passed"])
    report = {
        "passed": passed_cnt,
        "total": len(checks),
        "all_passed": passed_cnt == len(checks),
        "checks": checks,
    }
    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    for c in checks:
        mark = "PASS" if c["passed"] else "FAIL"
        print(f"[{mark}] {c['check']} -> {c['evidence']}")
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
