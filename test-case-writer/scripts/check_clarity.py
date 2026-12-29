"""Read-only clarity and structure checks for Chinese manual test cases.

Uses only the Python standard library. Supports newline- and HTML `<br>`-delimited
cells (plus optional custom `--separator`). Reports static wording/structure
candidates only; it does NOT verify semantic step-to-expectation alignment,
cross-case scenario splitting/over-merging, or actual system-log coverage.
"""
import argparse
import csv
import io
import re
import sys
from pathlib import Path

FIELDS = {
    "前置条件": ("前置条件", "前提条件", "前置"),
    "步骤": ("步骤", "操作步骤", "测试步骤", "执行步骤"),
    "预期": ("预期", "预期结果", "期望结果", "预期输出"),
}
LITERAL = re.compile(r'【[^】]*】|“[^”]*”|「[^」]*」|《[^》]*》|`[^`]*`|"[^"]*"')
BR_TAG = re.compile(r"<br\s*/?>", re.IGNORECASE)
RULES = {
    "明确分支，写出对应操作和预期": re.compile(
        r"或者|或是|或许|(?<!异)或(?!非)|可能|也许|大概|应该|似乎|推测|不一定|大概率|有时|视情况|必要时|任选|任意|酌情|按实际情况|若有则|若可|如有需要|如有必要|如果|若出现|暂定|待确认|预计|一般来说"
    ),
    "明确数据、数量和操作对象": re.compile(
        r"待登记地址|待测数据|目标对象|引用对象|保留对象|相关(?:信息|数据|内容|记录)|对应数据|非法值|合法值|错误值|边界值|一些|很多|部分(?!字符)|若干次|若干|适量|等等|以此类推|多次|重复几次|稍后|一段时间|一会儿"
    ),
    "写明可观察的判定标准": re.compile(
        r"(?:显示|功能|操作|运行|工作|表现|结果|状态|响应|执行|基本|一切)正常|正常(?:显示|运行|工作|响应|执行|可用)|(?:功能|运行|体验|表现)良好|符合(?:预期|要求)|满足要求|结果正确|无异常|无错误|无报错|没有问题|无问题|提示错误(?!码)|提示失败(?!原因)"
    ),
    "确认斜杠两侧是否为可选动作": re.compile(
        r"(?:新增|删除|编辑|修改|保存|取消|确定|确认|导入|导出|隐藏|置灰|禁用|成功|失败|通过|拒绝|IPv4|IPv6)\s*[/／]\s*(?:新增|删除|编辑|修改|保存|取消|确定|确认|导入|导出|隐藏|置灰|禁用|成功|失败|通过|拒绝|IPv4|IPv6)"
    ),
}

TITLE_VERB_PREFIX = re.compile(r"^(?:测试|验证|检查|核对)")
TITLE_END_PUNCT = re.compile(r"[。！!；;？?]$")
TITLE_CHECK_SUFFIX = re.compile(r"(?:并|后)?(?:查看|核对|检查)(?:操作|系统|审计)?日志|(?:并|后)查看.{0,6}告警")

EXTRA_FIELDS = {
    "用例标题": ("用例标题", "标题", "用例名称"),
    "所属模块": ("所属模块", "模块", "模块路径"),
    "优先级": ("优先级", "用例等级"),
    "用例类型": ("用例类型", "类型"),
}
CASE_TYPES = {"功能测试", "性能测试", "配置相关", "安装部署", "安全相关", "接口测试", "其他"}
NUMBER = re.compile(r"^(?:步骤|预期)?\s*([0-9]+(?:\.[0-9]+)?)(?:[.、．:：)](?![0-9])|\s+|$)\s*(.*)$")


def decode_csv_bytes(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("无法以 utf-8-sig / utf-8 / gb18030 / gbk 解码文件")


def split_cell_lines(value: str, extra_sep_re=None):
    """Normalize `<br>` tags, CRLF/CR/LF newlines, and optional custom separator into logical lines."""
    normalized = BR_TAG.sub("\n", value)
    if extra_sep_re is not None:
        normalized = extra_sep_re.sub("\n", normalized)
    return normalized.splitlines()


def numbered_lines(value, field, extra_sep_re=None):
    numbers, notes = [], []
    major = minor = 0
    lines = split_cell_lines(value, extra_sep_re)
    for line_no, line in enumerate(lines, 1):
        stripped = line.strip()
        if not stripped:
            continue
        match = NUMBER.fullmatch(stripped)
        if not match:
            notes.append(f"{field}第{line_no}行缺少可识别编号")
            continue
        number, content = match.groups()
        numbers.append(number)
        if '.' in number:
            minor += 1
            expected = f"{major}.{minor}"
            if not major or field == '前置条件':
                notes.append(f"{field}第{line_no}行子编号缺少主项或位置有误")
        else:
            major += 1
            minor = 0
            expected = str(major)
        if number != expected:
            notes.append(f"{field}第{line_no}行编号应为{expected}，实际为{number}")
        if not content:
            notes.append(f"{field}第{line_no}行内容为空")
    if not any(ln.strip() for ln in lines):
        notes.append(f"{field}为空")
    if field == '步骤' and major > 7:
        notes.append(f"共{major}个主步骤，复核是否可合并/改用子编号验证清单，仅按业务实质差异拆用例")
    return numbers, notes


def structure_notes(row, columns, seen, index, extra_sep_re=None):
    values = {key: row[col].strip() for key, col in columns.items()}
    if '用例标题' in values:
        title = values['用例标题']
        key = (values.get('所属模块', ''), title)
        if not title or len(title) > 25:
            yield f"标题长度{len(title)}，应为1至25字符"
        if title and TITLE_VERB_PREFIX.search(title):
            yield "标题含禁用前缀动词（测试/验证/检查/核对），请复核"
        if title and TITLE_END_PUNCT.search(title):
            yield "标题含句末标点，建议去除"
        if title and TITLE_CHECK_SUFFIX.search(title):
            yield "标题疑拼接了日志/告警检查动作，请复核是否应写入步骤和预期"
        if title and key in seen:
            yield f"与第{seen[key]}条同名，复核是否等价"
        seen.setdefault(key, index)
    if '优先级' in values and values['优先级'] not in {'1', '2', '3', '4'}:
        yield '优先级应为1至4'
    if '用例类型' in values and values['用例类型'] not in CASE_TYPES:
        yield '用例类型不在七种枚举中'
    sequence = {}
    for field in FIELDS:
        sequence[field], notes = numbered_lines(values[field], field, extra_sep_re)
        yield from notes
    if sequence['步骤'] != sequence['预期']:
        yield f"步骤与预期编号不一致 {sequence['步骤']} / {sequence['预期']}"


def review(path, structure=False, extra_sep_re=None):
    text = decode_csv_bytes(path.read_bytes())
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    header = [s.strip().rstrip("*").strip() for s in next(reader, [])]
    columns = {}
    for field, names in FIELDS.items():
        matches = [i for i, h in enumerate(header) if h in names]
        if len(matches) != 1:
            raise ValueError(f"请检查表头，{field}列应恰有一列")
        columns[field] = matches[0]
    title_matches = [i for i, h in enumerate(header) if h in EXTRA_FIELDS["用例标题"]]
    if len(title_matches) > 1:
        raise ValueError("请检查表头，用例标题列匹配多列")
    title_col = title_matches[0] if title_matches else None
    if structure:
        for field, names in EXTRA_FIELDS.items():
            matches = [i for i, h in enumerate(header) if h in names]
            if len(matches) > 1:
                raise ValueError(f"请检查表头，{field}列匹配多列")
            if matches:
                columns[field] = matches[0]
    seen = {}
    total = hits = 0
    for row in reader:
        if not any(s.strip() for s in row):
            continue
        total += 1
        if len(row) != len(header):
            raise ValueError(f"第{total}条列数与表头不符")
        title = row[title_col] if title_col is not None else "未提供标题"
        if structure:
            for note in structure_notes(row, columns, seen, total, extra_sep_re):
                hits += 1
                print(f"{path.name} | 第{total}条 {title} | {note}")
        for field in FIELDS:
            col = columns[field]
            for line_no, line in enumerate(split_cell_lines(row[col], extra_sep_re), 1):
                prose = LITERAL.sub(" ", line)
                for reason, pattern in RULES.items():
                    terms = list(dict.fromkeys(pattern.findall(prose)))
                    if terms:
                        hits += 1
                        print(f"{path.name} | 第{total}条 {title} | {field}第{line_no}行 | {reason} | 命中 {'、'.join(terms)} | {line.strip()}")
    if total == 0:
        raise ValueError("文件中没有用例")
    print(f"{path.name} 共{total}条，发现{hits}处静态候选（未检查语义对齐、场景拆分或日志覆盖）")
    return int(hits > 0)


def main():
    parser = argparse.ArgumentParser(
        description="只读扫描 CSV 用例中的歧义、弱预期及结构编号；默认按换行和 <br> 拆分单元格（序号不含表头）。"
        "注：不检查步骤与预期语义是否对应、业务场景拆分/过度合并或实际系统日志覆盖。"
    )
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument('--structure', action='store_true', help='同时复核编号、标题、优先级和类型')
    parser.add_argument(
        '--separator',
        default=None,
        help='可选的额外单元格分隔符正则（默认仅按换行与 <br>/<br/> 拆分，如需按分号拆分可传 ";|；"）',
    )
    args = parser.parse_args()
    try:
        extra_sep_re = re.compile(args.separator) if args.separator else None
    except re.error as exc:
        print(f"无效的 --separator 正则：{exc}", file=sys.stderr)
        return 2
    status = 0
    for path in args.files:
        try:
            status = max(status, review(path, args.structure, extra_sep_re))
        except (OSError, ValueError, csv.Error) as exc:
            print(f"无法检查 {path} — {exc}", file=sys.stderr)
            status = 2
    return status


if __name__ == "__main__":
    sys.exit(main())
