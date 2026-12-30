"""Unit and regression test suite for test-case-writer static checker & skill integrity.

Covers:
1. Skill frontmatter, description length (<1024 chars), relative links, and evals/evals.json schema.
2. All historical CSV structure/encoding invariants (UTF-8-SIG, GBK, numbering, title length, enums).
3. Parent-child step numbering (`1` + `1.1`/`1.2`):
   - Parent action header + child check verbs -> PASS
   - Parent unified check verb + child data variants -> PASS
   - Neither parent nor child has check verb -> FAIL
   - Single orphan child (`1.1` without `1.2`) -> FAIL
4. Precondition procedural actions / cross-case dependency (`先新建...` / `执行完用例...`) -> FAIL.
5. Developer jargon (`回显`/`落库`/`持久化` in functional vs API cases), button-name literal masking (`点击【查看】`), and expected-result action repetition (`点击保存后，...` / `重新进入页面后...`).
"""
import csv
import json
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPT = SKILL_DIR / "scripts" / "check_clarity.py"
HEADER = ["所属模块", "用例标题*", "前置条件", "操作步骤", "预期结果", "优先级", "用例类型"]

VALID_ROW = [
    "网段管理",
    "新增网段填写特殊词汇名称",
    "1、当前登录管理员具有新增网段权限。\n2、系统中尚无同名网段记录。",
    "1. 进入【网段管理】点击【新增】，依次提交以下名称：\n1.1 输入“可能”并保存，检查新增结果\n1.2 输入“或者”并保存，检查新增结果\n2. 返回【网段管理】按名称查询，查看列表新增记录",
    "1. 两次提交结果分别如下：\n1.1 成功新增名为“可能”的网段\n1.2 成功新增名为“或者”的网段\n2. 列表中显示“可能”和“或者”共2条新增网段",
    "2",
    "功能测试",
]


def mutate(index: int, value: str, base=None):
    row = list(base or VALID_ROW)
    row[index] = value
    return row


def check_skill_integrity():
    skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", skill_md, flags=re.S)
    assert m, "SKILL.md missing YAML frontmatter"
    fm = m.group(1)
    assert "name: test-case-writer" in fm, "frontmatter name mismatch"
    desc_m = re.search(r"^description:\s*(.+)$", fm, flags=re.M)
    assert desc_m and len(desc_m.group(1).strip()) <= 1024, "description missing or >1024 chars"

    link_re = re.compile(r"\[[^\]]+\]\((?!https?://|file://|#|conversation://)([^)#]+)(?:#[^)]*)?\)")
    for md in SKILL_DIR.rglob("*.md"):
        text_no_code = re.sub(r"```.*?```", "", md.read_text(encoding="utf-8"), flags=re.S)
        for lm in link_re.finditer(text_no_code):
            rel = lm.group(1).strip()
            target = (md.parent / rel).resolve()
            assert target.exists(), f"Broken relative link in {md.name}: {rel} -> {target}"

    evals_path = SKILL_DIR / "evals" / "evals.json"
    assert evals_path.exists(), "Missing evals/evals.json"
    evals_data = json.loads(evals_path.read_text(encoding="utf-8"))
    assert evals_data.get("skill_name") == "test-case-writer"
    assert len(evals_data.get("evals", [])) >= 5
    for ev in evals_data["evals"]:
        assert ev.get("id") and ev.get("prompt") and ev.get("expectations")
        for rel_file in ev.get("files", []):
            assert (SKILL_DIR / rel_file).exists(), f"Missing eval fixture: {rel_file}"


def run_csv_suite():
    count = 0
    with TemporaryDirectory() as directory:
        path = Path(directory) / "中文用例.csv"

        def check(rows, code=0, term="", encoding="utf-8-sig", structure=True):
            nonlocal count
            with path.open("w", newline="", encoding=encoding) as f:
                csv.writer(f, quoting=csv.QUOTE_ALL).writerows([HEADER, *rows])
            before = path.read_bytes()
            args = [sys.executable, "-I", "-X", "utf8", str(SCRIPT)]
            if structure:
                args.append("--structure")
            result = subprocess.run([*args, str(path)], capture_output=True, encoding="utf8")
            combined = result.stdout + result.stderr
            assert result.returncode == code and term in combined, (
                f"Check #{count + 1} failed: expected code={code} term={term!r}, "
                f"got code={result.returncode}\nOutput:\n{combined}"
            )
            assert path.read_bytes() == before, "check_clarity.py modified input file!"
            count += 1

        # Historical 20 invariants + encoding
        check([VALID_ROW])
        check([VALID_ROW], encoding="gbk")
        check([mutate(4, VALID_ROW[4].replace("1.2", "1.3"))], 1, "编号不一致")
        check([mutate(4, VALID_ROW[4].replace("1.2", "1.1"))], 1, "应为1.2")
        check([mutate(4, "1. ")], 1, "内容为空")
        check([mutate(4, "1. 无异常")], 1, "可观察")
        check([mutate(2, "1、已登录\n3、无同名记录")], 1, "应为2")
        check([mutate(1, "名" * 26)], 1, "标题长度26")
        check([mutate(1, "名" * 25)])
        check([VALID_ROW, VALID_ROW], 1, "第1条同名")
        check([VALID_ROW, mutate(0, "其他模块")])
        check([mutate(5, "0")], 1, "优先级")
        check([mutate(6, "权限测试")], 1, "用例类型")
        check([mutate(4, "3. 列表有2条记录")], structure=False)
        check([mutate(3, "1. 可能提交并检查结果")], 1, "可能", structure=False)
        check([VALID_ROW[:-1]], 2, "列数")
        check([], 2, "没有用例")
        check([mutate(3, "\n".join(f"{i}. 查询并检查列表" for i in range(1, 9)))], 1, "8个主步骤")
        check([mutate(2, "")], 1, "前置条件为空")

        # Parent-child 1.1/1.2 check-purpose inheritance rules
        # Pattern B: Parent has check verb, children are pure input variants -> PASS
        check([
            mutate(
                3,
                "1. 进入【网段管理】依次输入以下非法地址保存并检查报错提示：\n1.1 输入“0.0.0.0/24”\n1.2 输入“999.1.1.1/24”\n2. 返回列表查看网段总数",
            )
        ])
        # Pattern C: Neither parent nor child has check verb -> FAIL
        check(
            [
                mutate(
                    3,
                    "1. 进入【网段管理】依次输入以下内容：\n1.1 输入“0.0.0.0/24”并点击【保存】\n1.2 输入“999.1.1.1/24”并点击【保存】\n2. 返回列表查看网段总数",
                )
            ],
            1,
            "子步骤1.1",
        )
        # Single orphan child 1.1 without 1.2 -> FAIL
        check(
            [
                [
                    "网段管理",
                    "单子项反模式校验",
                    "1、管理员已登录。",
                    "1. 进入弹窗：\n1.1 输入名称并保存，检查结果",
                    "1. 结果如下：\n1.1 新增成功",
                    "2",
                    "功能测试",
                ]
            ],
            1,
            "仅含单个子编号1.1",
        )

        # Button literal masking: `点击【查看】` without actual check content -> FAIL
        check(
            [
                [
                    "网段管理",
                    "按钮字面量遮蔽检测",
                    "1、存在至少1条网段。",
                    "1. 进入列表点击行内【查看】按钮。",
                    "1. 弹出网段详情窗口。",
                    "3",
                    "功能测试",
                ]
            ],
            1,
            "步骤第1行未见明确检查内容",
        )

        # Expected result action repetition -> FAIL
        check(
            [
                [
                    "网段管理",
                    "预期重复操作检测",
                    "1、存在至少1条网段。",
                    "1. 选择目标网段点击【删除】并确认，检查列表移除结果。",
                    "1. 点击删除后，目标网段从列表移除。",
                    "2",
                    "功能测试",
                ]
            ],
            1,
            "预期第1行疑似重复描述操作过程",
        )

        # Precondition procedural action / cross-case dependency -> FAIL
        check([mutate(2, "1、先新建一个分行组织。")], 1, "前置条件第1行疑似包含操作动作或跨用例依赖")
        check([mutate(2, "1、已执行完用例BL-001。")], 1, "前置条件第1行疑似包含操作动作或跨用例依赖")

        # Developer jargon: `回显` / `持久化` blocked in 功能测试, `持久化/幂等` allowed in 接口测试
        check(
            [
                [
                    "策略管理",
                    "开发术语拦截校验",
                    "1、存在至少1条策略。",
                    "1. 修改策略并保存，检查页面回显。",
                    "1. 配置修改成功。",
                    "2",
                    "功能测试",
                ]
            ],
            1,
            "回显",
        )
        check(
            [
                [
                    "策略管理",
                    "非接口测试拦截持久化",
                    "1、存在至少1条策略。",
                    "1. 修改策略并保存，检查配置显示。",
                    "1. 数据持久化成功。",
                    "2",
                    "功能测试",
                ]
            ],
            1,
            "持久化",
        )
        check(
            [
                [
                    "开放接口",
                    "资产上报接口重复请求幂等校验",
                    "1、已获取有效鉴权令牌。",
                    "1. 连续2次发送相同流水号请求，核对接口返回状态码与持久化记录数。",
                    "1. 接口返回200，满足幂等要求且仅新增1条记录。",
                    "2",
                    "接口测试",
                ]
            ],
            0,
        )

        # Minimal data phrasing `其中部分选中` must NOT false-positive
        check(
            [
                [
                    "准入管理",
                    "批量准入IPv4和IPv6资产",
                    "1、管理员具有批量准入权限。\n2、存在至少3台未准入资产，其中部分选中、至少1条未选中。",
                    "1. 勾选2台资产点击【批量准入】并确认，检查选中与未选中资产状态。",
                    "1. 选中的2台资产移入准入列表，未选中资产保持未准入状态。",
                    "2",
                    "功能测试",
                ]
            ],
            0,
        )

        # Wizard transition pseudo-checkpoint (`点击【下一步】，查看页面显示。`) -> FAIL
        check(
            [
                [
                    "测绘任务",
                    "新增停用状态的测绘任务",
                    "1、存在可用网段与在线探针。",
                    "1. 进入【测绘任务】点击【新增】，填写名称、关闭【是否监控】，点击【下一步】，查看页面显示。\n2. 选择网段与探针并点击【保存】，检查任务列表新增记录。",
                    "1. 显示【测绘信息】页签。\n2. 任务列表新增1条停用状态的任务。",
                    "2",
                    "功能测试",
                ]
            ],
            1,
            "过渡伪检查步",
        )

        # Legitimate wizard validation step (`点击【下一步】，检查必填项未填拦截提示。`) -> PASS
        check(
            [
                [
                    "测绘任务",
                    "新增测绘任务基本信息必填项留空点击下一步",
                    "1、当前登录用户具有新增测绘任务权限。",
                    "1. 进入【测绘任务】点击【新增】，任务名称留空直接点击【下一步】，检查必填项拦截提示及当前停留步骤。",
                    "1. 无法进入下一步，任务名称下方提示必填，界面仍停留在基本信息步骤。",
                    "3",
                    "功能测试",
                ]
            ],
            0,
        )

        # Concatenated wizard transition expectations (`显示【XX】，可选择…` + mid-sentence `选择【XX】后，`) -> FAIL
        check(
            [
                [
                    "测绘任务",
                    "合并步骤后机械拼接旧预期检测",
                    "1、存在可用网段与在线探针。",
                    "1. 点击【新增】填写名称并点击【下一步】，选择网段并点击【保存】，查看任务列表。",
                    "1. 显示【测绘信息】，可选择网段、台账及探针。 组织架构选择【深圳分行】后，网段列表仅显示该分行网段。 列表新增1条任务。",
                    "1",
                    "功能测试",
                ]
            ],
            1,
            "过渡页静态控件罗列",
        )
        check(
            [
                [
                    "测绘任务",
                    "预期句中操作复述检测",
                    "1、存在可用网段与在线探针。",
                    "1. 点击【新增】填写配置并点击【保存】，检查任务列表。",
                    "1. 保存成功。 组织架构选择【深圳分行】后，列表仅显示该分行数据。",
                    "2",
                    "功能测试",
                ]
            ],
            1,
            "疑似重复描述操作过程",
        )
        check(
            [
                [
                    "测绘任务",
                    "合并步骤残留翻页词检测",
                    "1、存在可用网段与在线探针。",
                    "1. 点击【新增】填写基本信息，点击【下一步】，勾选网段与探针，点击【保存】，查看任务列表。",
                    "1. 列表新增1条已启用的测绘任务。",
                    "2",
                    "功能测试",
                ]
            ],
            1,
            "省去中间翻页词",
        )

        # Negative conjunction `或` must NOT false-positive; ambiguous branching `或` MUST still trigger
        check(
            [
                [
                    "网段管理",
                    "删除未关联任务或白名单的网段",
                    "1、存在至少1条未关联任务或白名单的网段（记为网段A）。",
                    "1. 在【网段管理】定位网段A点击【删除】并确认，检查列表移除结果。",
                    "1. 网段A从列表移除，且无法新增或编辑已删除记录。",
                    "P2",
                    "功能测试",
                ]
            ],
            0,
        )
        check(
            [
                [
                    "网段管理",
                    "模糊分支仍须拦截",
                    "1、存在至少1条网段。",
                    "1. 选择网段或输入名称点击【删除】并确认，检查列表移除结果。",
                    "1. 目标网段从列表移除。",
                    "2",
                    "功能测试",
                ]
            ],
            1,
            "明确分支",
        )

        # Broadened static UI noise (`展示【…】页签，支持选择…`) -> FAIL
        check(
            [
                [
                    "测绘任务",
                    "泛化静态控件罗列检测",
                    "1、存在可用网段与在线探针。",
                    "1. 点击【新增】填写配置并点击【保存】，检查任务列表。",
                    "1. 展示【测绘信息】页签，支持选择网段和探针。列表新增1条任务。",
                    "2",
                    "功能测试",
                ]
            ],
            1,
            "过渡页静态控件罗列",
        )

        # Hardcoded account / IP / branch count in preconditions -> FAIL
        check(
            [mutate(2, "1、管理员账号为hq01，操作终端IP为10.18.1.20。")],
            1,
            "疑似写死无关具体账号/固定IP/支行数量",
        )

        # Run-on bloated step (>180 chars) -> FAIL
        long_step = "1. 进入【任务中心】点击【新增】，" + "配置参数项A、" * 28 + "点击【保存】，检查任务列表。"
        check(
            [
                [
                    "任务中心",
                    "超长单步预警检测",
                    "1、管理员具有新增任务权限。",
                    long_step,
                    "1. 任务列表新增1条任务。",
                    "2",
                    "功能测试",
                ]
            ],
            1,
            "过长",
        )

    return count


if __name__ == "__main__":
    check_skill_integrity()
    total_checks = run_csv_suite()
    print(f"[PASS] Skill integrity + {total_checks} CSV regression assertions passed.")
