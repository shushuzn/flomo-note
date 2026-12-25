#!/usr/bin/env python3
"""memo 写入前静态自检（脚本/工具层）。

用法：
  python validate_memo.py memo.txt                    校验纯文本卡片文件
  python validate_memo.py --file memo.txt             同上（别名）
  python validate_memo.py --file create.json          文件是 JSON 时自动抽取 content
  python validate_memo.py --content "...正文..."       校验命令行传入
  python validate_memo.py --create create.json        校验 JSON 里的 content
  python validate_memo.py --no-gate ...               降级闸门为警告（须凭证带授权标记）
退出码：0=通过（可写云）；1=存在必须修复的错误；2=参数/用法错误。
警告(WARN)不阻塞，错误(ERR)必须修复。
`--no-gate` 降级须配套 `sop_gate.py --allow-no-gate <理由>` 先在凭证中留下授权标记，
仅供批量处理历史卡等特殊场景；无授权的 --no-gate 一律判 ERR（防止绕过整套 SOP 闸门）。
标签须为两级 `#顶层/二级`（恰一个 /）；三级及以上或裸顶层均判 ERR（对应 SKILL「标签规则」硬限）。
卡片格式：首行标签段，第二行概念名称（简明概括卡片主题的名词/概念），空一行接正文；所有卡片均为追踪卡，后续进展用 memo_update 更新。
模板前缀回显（ERR）：「结论先行」等 SKILL 条目名/格式指令词写进正文即判错——结论直接作为正文首段第一句，不加引导词。

输入健壮性：
  - 读取文件统一走 utf-8-sig，容忍 BOM。
  - CRLF/CR 归一化为 LF，避免行内容被 \r 污染。
  - --create/--file 同时兼容两种 JSON 形态：flomo_client.py 实际发送的
    `{"content": ...}`（顶层），以及 JSON-RPC 信封 `params.arguments.content`。
"""
import json
import re
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from memo_util import (
    body_hash,
    find_truncation,
    has_tag_token,
    memo_signature,
    roundup_hits,
    signature_key,
    slice_qualifiers,
)

ERR: list[str] = []
WARN: list[str] = []

# 模块级 ERR/WARN 保留给命令行入口与旧调用方；纯快照 API（inspect_content /
# inspect_gate）用 ContextVar 捕获本次校验的追加项，调用方不再碰全局列表，也不会
# 因并发请求互相污染。空列表必须与「未绑定」区分开，故不能写成 `sink or ERR`。
_ERR_SINK: ContextVar[list[str] | None] = ContextVar("validate_memo_err", default=None)
_WARN_SINK: ContextVar[list[str] | None] = ContextVar("validate_memo_warn", default=None)

# 单卡正文（含标签段）字数上限，与 SKILL「卡片格式」承诺的硬限一致。
MAX_MEMO_CHARS = 20000

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
GATE_DIR = PROJECT_ROOT / ".sop_gate"

TAG_CHAR_OK = re.compile(r"^[\w\u4e00-\u9fff/]+$")

# 表格：分隔行（|---|---|）、被竖线包裹的行（| a | b |）、空格包围的竖线成组（a | b | c）
# 半角 `|` 与全角 `｜`（U+FF5C）同等认定——中文输入法下常打出全角，漏认会造成漏报。
_P = "|｜"
TABLE_SEP = re.compile(rf"^\s*[{_P}]?\s*:?-{{2,}}:?\s*(?:[{_P}]\s*:?-{{2,}}:?\s*)+[{_P}]?\s*$")
TABLE_WRAPPED = re.compile(rf"^\s*[{_P}].*[{_P}]\s*$")
SPACED_PIPE = re.compile(rf"(?:^|\s)[{_P}](?=\s|$)")

# ---- Markdown / HTML 残留形态（口径 = flomo 官方格式指南的受支持清单）----
#
# flomo 只渲染五种语法：加粗 `**文字**`、高亮 `<mark>`、下划线 `<u>`、有序/无序列表。
# 其余语法的标记会原样显示，故按「在不在清单内」判定，而非按「像不像 markdown」。
_DELETION_RE = re.compile(r"~~(?=\S)(?:[^~]|\*(?!\*))*?(?<=\S)~~")
# 斜体：`*文字*`（单星号）。三重约束缺一不可：
#  ① 内容**整段不含空白**——CommonMark 里 `* 文字 *` 不是强调（会被解析成列表），
#     而数学记号 `f*g 与复共轭 z*`、`2*3 乘积` 的星号对之间必然有空格，靠这一条
#     整体豁免。**这是防误伤的关键**：单星号在数学里是卷积 / 复共轭 / 乘号的主力记号。
#     整段排除空白（每步都排），不能只在首尾排——中间段若仍允许空白，
#     惰性量词会跨过空格去凑另一处星号，把 `f*g 与复共轭 z*` 判成斜体。
#  ② 星号紧贴内容（前不后不邻接空白）——中文语境 `这是*斜体*写法` 无字词边界可依，
#     不能用 \b；改以空白为界，`\w` 在 re 下默认匹配中文，用它会把中文斜体整条漏掉。
#  ③ 成对加粗 `**` 已由 _strip_bold 先剔除，故不误伤最高频的加粗。
#  ④ 前置星号不是**转义星号**（`\*`）：flomo 存储层会把正文里的 `*` 转义成 `\*`，
#     数学记号 `p\*=2d/(d−2)`、`L^{p\*}` 回读后就是转义形态。不排反斜杠会把
#     转义星号当成斜体起点，判错整张数学卡。
#  ⑤ 内文不以**运算符**起头（`+ - = / < > *`）：强调的内文是词句，不会以算符开头；
#     而 `dd*+d*d`（伴随算子 `d*` 与拉普拉斯 `dd*+d*d`）的星号对内文正是 `+d`——
#     实测被 _ITALIC_RE 判成斜体 `*+d*`，逼人改掉数学记号。判 ERR 会逼人删内容，
#     按取舍原则收紧判据而不是让人改写法。
_ITALIC_RE = re.compile(r"(?<![\\*])\*(?!\s|\*|[-+=/<>])(\S[^*\s]{0,78}?\S?)\*(?!\*)")
# 英文斜体 `*italic word*`：内容含空格，被 _ITALIC_RE 的整段排空白规则豁免，
# 但它同样是 markdown 斜体、同样不渲染。**用「全 ASCII 词 + 含空格」与数学记号区分**——
# `f*g 与复共轭 z*` 混了中文与数学算符，而英文斜体是纯拉丁词组。
_ITALIC_ASCII_RE = re.compile(
    r"(?<!\*)\*(?!\s|\*)([A-Za-z][A-Za-z0-9 ,.'\-]{0,60}?[A-Za-z0-9])\*(?!\*)"
)
# 加粗 `**文字**`：本库禁止。内容整段不含空白、不紧贴空白，与 _ITALIC_RE 同理。
_BOLD_RE = re.compile(r"(?<!\*)\*\*(?!\s)(?:(?!\*\*).)*?(?<!\s)\*\*(?!\*)")
# 粗斜体 `***文字***`。
_BOLD_ITALIC_RE = re.compile(r"\*\*\*(?!\s)(?:(?!\*\*\*).)*?(?<!\s)\*\*\*")
# 水平分隔线：整行只有 --- / *** / * * * / ___（含首尾空白）。`- 要点` 因带空格与文字不匹配。
_RULE_RE = re.compile(r"^(?:-{3,}|_{3,}|\*{3,}|(?:\*\s*){3,})$")
# 行内代码：反引号成对（落单的单个反引号也一并拦，见 check 内的 `"` in s）。
# 未受支持的 inline HTML 标签。`<mark>` `<u>` 在受支持清单内，必须豁免。
# 只认**闭合**形态（带 `>`），避免误伤数学尖括号（`|Im z|<d/2`、集合真包含号）。
# 另加两条收紧，均为实测回放全库存量卡得来的误伤：
#  ① 前置断言排除「`>` 在左」——HTML 必有开标签在闭标签之前，`>text<` 不是标签；
#  ② **单字母标签须有斜杠收尾**（`<br>` / `<hr>` / `<img>`），否则 `<R`、`<T`
#     这类数学不等号 + 常数记号（收敛半径 |x|<R）会被当成标签。
_UNSUPPORTED_TAG_RE = re.compile(
    r"(?<!>)\s?</?([A-Za-z][A-Za-z0-9]*)"
    r"(?:\s+[^<>]*?)?"
    r"(/?)>",
)
# 汉字：真 HTML 标签的标签体（标签名 + 属性）不会含汉字，含汉字即误匹配。
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
# 5.5) 旧格式状态行（「状态：…」/「当前状态：…」/「- 1. 进展状态：…」）：卡片格式硬限
# 禁状态行。判据与批量清状态行的脚本（`_tmp/drop_status.py`）共用这一份正则——各写一份
# 必然漂移：脚本按宽口径删行、判据按窄口径复查，漏删的永远不报。
META_STATUS_LINE_RE = re.compile(
    r"^\s*(?:[-*~\u2022]\s*)?(?:\d{1,2}[.、)]\s*)?"
    r"(?:当前|进展|最新|追踪|更新|既往)?"
    r"(状态)"
    r"(?:说明|信息|描述)?\s*[：:]"
)


# HTML 自闭合（void）标签：无闭标签形态，本身即完整标签。
_VOID_TAGS = ("br", "hr", "img")

# 行内 URL：来源检测前先剥掉，剥完仍剩文字才继续判。
# 不能按「含 http 就整行跳过」处理——那会让「来源: https://…」这类行彻底逃过来源检测。
URL_IN_LINE = re.compile(r"https?://\S+")

# 工具回包混入：改存量卡时若把 `dedup.py --ids` 或 `publish.py --batch` 的输出当成
# 草稿中转，尾部的汇总行会一起写进正文。它不影响首行标签、概念名与各项形态，所有
# 后续机械项照过——只有逐字 diff 或人读全文才发现。这几类串只可能来自工具回包，
# 卡片正文里不会合法出现，故按正面模式直接判死（不写「除…之外」式的反面定义）。
# 云端回读会把方括号转义成 `\[`，故括号两侧都允许可选反斜杠。
_TOOL_ECHO_RES = (
    (re.compile(r"\\?\[汇总\\?\]"), "dedup 汇总行"),
    (re.compile(r"\\?\[批次汇总\\?\]"), "publish 批次汇总"),
    (re.compile(r"\\?\[批次\\?\]\s*已写"), "publish 写后回显"),
    (re.compile(r"=====\s*Mj[A-Za-z0-9]{8,}"), "dedup 卡片分隔行"),
    (re.compile(r"全文（\s*\d+\s*/\s*\d+\s*张"), "dedup 全文表头"),
)

# 裸邮箱地址：云端会把裸地址自动链接化，存回 `[a@b.c](mailto:a@b.c)`。
# `(?<!mailto:)` 排除已写在 mailto 链接里的地址——那种本来就要被「Markdown 链接」
# 那条管，两条都报只会让人以为是两个问题。
_BARE_EMAIL = re.compile(
    r"(?<![A-Za-z0-9.+_-])(?<!mailto:)[A-Za-z0-9.+_-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")

# 括号注释切分：载体检测（5.6）与概念名来源检测（5.8）共用这一份实现。
# 两处各写一份正则，改一侧会让另一侧静默失配，故只此一处。
BRACKET_RE = re.compile(r"[（(][^（()）]*[）)]")


def _strip_bold(s: str) -> str:
    """剔除成对加粗 `**文字**`，只留单星号形态供斜体判定。

    必须先剔除再加粗占位再判斜体：`**文字**` 本身会被 _ITALIC_RE 的宽松前置断言
    命中（中文紧贴时无字词边界可依），不剔除则每个加粗都误报。
    粗斜体 `***文字***` 剔除后残留一个孤立 `*`，成对条件不成立、斜体分支兜不住，
    故另由 _BOLD_ITALIC_RE 显式拦截。
    """
    return re.sub(r"\*\*(?!\s)(?:(?!\*\*).)*?(?<!\s)\*\*", "", s)


def _is_supported_tag(name: str) -> bool:
    """该 HTML 标签是否**本库允许**。

    注意不是「flomo 官方是否渲染」。`<mark>` 高亮与 `<u>` 下划线官方清单里都有、
    客户端也会渲染，但它们同属 markdown/HTML **强调**语法，本库一律不用
    （H14：卡是纯文本，强调靠句式与结构承担），故不在豁免名单内。
    """
    return False


def _unsupported_tags_in(s: str) -> list[str]:
    """返回该行不受支持的 HTML 标签名（去重、保序）。

    单字母标签的收紧规则（避免误伤数学记号）：纯文本里 `<R`、`<T` 极常见
    （收敛半径 |x|<R、泛函 <T,f>），无脑拦会把整类数学卡判错。故单字母标签只在
    **本行找不到对应闭标签**、且不是自闭合标签（br/hr/img）时才判作数学记号放行；
    `<b>甲</b>`、`<i>乙</i>` 这类成对标签不受此限。
    多字母标签（div/span/slug…）无此问题：中文正文里不会以数学记号形态出现。
    """
    found = []
    for m in _UNSUPPORTED_TAG_RE.finditer(s):
        name = m.group(1)
        low = name.lower()
        if _is_supported_tag(name):
            continue
        # 标签体内含汉字 → 不是标签。shell 的 heredoc「cmd <<EOF … cat > file.txt」
        # 会被 `<EOF …>` 形态吞掉（开尖括号 + 之后的第一个 `>`），逼人改 shell 语法
        # 属于用改写素材换取过检，故按「真标签不含 CJK」放行。
        if _CJK_RE.search(m.group(0)):
            continue
        # 单字母、未自闭合、本行也无闭标签 → 判作数学记号（如 |x|<R），放行。
        if (len(name) == 1 and m.group(2) != "/" and low not in _VOID_TAGS
                and f"</{low}>" not in s.lower()):
            continue
        if low not in found:
            found.append(low)
    return found


def _errors() -> list[str]:
    sink = _ERR_SINK.get()
    return ERR if sink is None else sink


def _warnings() -> list[str]:
    sink = _WARN_SINK.get()
    return WARN if sink is None else sink


def err(msg: str) -> None:
    _errors().append(msg)


def warn(msg: str) -> None:
    _warnings().append(msg)


@contextmanager
def _capture() -> Iterator[tuple[list[str], list[str]]]:
    """捕获本次校验的 ERR/WARN，不读写模块级列表（线程/上下文隔离）。"""
    errs: list[str] = []
    warns: list[str] = []
    err_token = _ERR_SINK.set(errs)
    warn_token = _WARN_SINK.set(warns)
    try:
        yield errs, warns
    finally:
        _ERR_SINK.reset(err_token)
        _WARN_SINK.reset(warn_token)


def inspect_content(content: str | None) -> dict[str, list[str]]:
    """纯快照式格式自检；不改动模块级 ERR/WARN，调用方按返回值判断。"""
    with _capture() as (errs, warns):
        check(content)
    return {"errors": list(errs), "warnings": list(warns)}


def inspect_gate(content: str) -> dict[str, list[str]]:
    """纯快照式流程闸门校验；不改动模块级 ERR/WARN，调用方按返回值判断。"""
    with _capture() as (errs, _warns):
        check_gate(content)
    return {"errors": list(errs)}


def concept_name_index(lines: list[str]) -> int | None:
    """返回概念名所在行号；取不到返回 None。

    概念名 = 标签段之后的首个非空行。**必须兼容两种形态**：本地草稿第 2 行
    就是概念名（无空行），而 flomo 云端回读的正文第 2 行常被存储层插入空行、
    概念名落到第 3 行。

    单一来源：来源检测（5.6）与切片限定检测（5.8）都取概念名，若各写一份
    定位逻辑，一旦只改其中一处，同一张卡就会在两条规则上得到**不一致**的
    概念名定位（一条认为第2 行是、另一条不认为），判错结果随之自相矛盾。
    故只此一处实现，两处共用。
    """
    if not lines or len(lines) < 2:
        return None
    for j in range(1, min(len(lines), 4)):
        if lines[j].strip():
            return j
    return None


def _is_table_row(s: str) -> bool:
    """判定是否真的是 Markdown 表格行。

    旧实现用 `s.count('|') >= 2`，把数学绝对值 `|p|≤r`、集合势 `|F(s)−F(t)|<2|s−t|`
    一律误判为表格。改为只认三种真表格形态：
    分隔行、竖线包裹行、空格包围的竖线成组；紧贴文字的竖线（绝对值/条件概率/势）放行。
    判定前剥掉列表标记，使「- | a | b |」这类列表内的表格也能识别。
    竖线半角与全角同等认定（中文输入法常打出全角）。
    """
    core = re.sub(r"^(?:[-*~\u2022]|\d{1,2}[.、)])\s+", "", s).strip()
    if TABLE_SEP.match(core):
        return True
    if TABLE_WRAPPED.match(core) and core.count("|") + core.count("｜") >= 2:
        return True
    return (len(SPACED_PIPE.findall(core)) >= 2
            and core.count("|") + core.count("｜") >= 2)


def _check_truncation(content: str) -> None:
    """0) 截断占位符（ERR）：草稿取自检索回包时中段已被挖成占位符，属内容已缺失而非格式问题，故排在最前。"""
    # 0) 截断占位符：草稿一旦取自检索回包（memo_search / memo_recommended），长正文的
    # 中段就已被挖成 `...[此处省略N字]...`。它不是格式问题而是**内容已缺失**：
    # 写进去即永久固化，且写后逐字对账会拿同一段坏文本比同一段坏文本、照判「一致」。
    # 放在所有形态检查之前，是因为后面那些检查对着一份缺了中段的正文都会给出误导性结论
    # （比如「要点不足」「字数偏少」都会让人去补写，而不是回去重取全文）。
    for mark in find_truncation(content):
        err(f"正文含截断占位符 {mark}：内容已缺失，须用 memo_batch_get 现取全文重写成稿"
            "（检索回包 memo_search / memo_recommended 都会把长正文中段挖掉）")


def _check_tool_echo(content: str) -> None:
    """0b) 工具回包混入（ERR）：dedup / publish 的回显行只可能来自工具输出，卡片正文里不会合法出现。"""
    # 0b) 工具回包混入：与上一条同属「内容已被污染」，且同样对后续形态检查隐形
    # （汇总行落在正文末尾，不改首行、不改概念名、行数也正常）。放在同一位置，
    # 是让「内容坏了」先于「格式对不对」被报出来。
    for pat, what in _TOOL_ECHO_RES:
        m = pat.search(content)
        if m:
            err(f"正文混入工具回包（{what}）：{m.group(0)[:40]!r} —— "
                "取全文请用 memo_batch_get 现取，不要把 dedup / publish 的输出当草稿中转")


def _check_tag_line(lines: list[str]) -> None:
    """1) 首行标签段（ERR）：只允许两级 #顶层/二级，禁裸顶层、三级及以上与疑似裸子标签。"""
    # 1) 首行标签段
    first = lines[0].strip()
    if not first.startswith("#"):
        err("首行必须是标签段（以 # 开头）；无标签的卡片无法检索")
    else:
        tags = first.split()
        has_slash = any("/" in t for t in tags)
        for t in tags:
            if not t.startswith("#"):
                err(f"标签必须以 # 开头：{t}")
                continue
            name = t[1:]
            if not name:
                err("空标签 #")
                continue
            if not TAG_CHAR_OK.match(name):
                bad = "".join(sorted(set(re.findall(r"[^\w\u4e00-\u9fff/]", name))))
                err(f"标签含非法字符（仅允许中文/英文/数字/下划线/层级 /）：{t}"
                    + (f" —— 非法字符：{bad}" if bad else ""))
                continue
            # 层级严格两级（硬限，对应 SKILL「标签规则」）：只允许 #顶层/二级（恰一个 /）
            # 零个 / = 裸顶层（也非法，须带二级）；≥2 个 / = 三级及以上（非法）
            n_slash = name.count("/")
            if n_slash == 0:
                err(f"标签须为两级 `#顶层/二级` 形式（缺二级）：{t}")
            elif n_slash >= 2:
                err(f"标签层级超过两级（禁止三级及以上）：{t} —— 只允许 #顶层/二级，如 #科技/安全")
            # 子标签前缀检查：存在带 / 的主标签时，裸二级（无 /）即疑似建错顶层
            if has_slash and "/" not in name:
                err(f"疑似裸子标签（无主标签前缀）：{t} —— 应写成 #主/子，否则会建出独立顶层标签")


def _check_tag_gap(lines: list[str]) -> None:
    """1b) 标签段后多空行（ERR）：概念名被空行隔开，云端取第二行读到空串。

    事故形态：本地草稿写「#标签\n\n概念名\n\n正文」，新建路由服务端规整成
    「#标签<br>\n概念名」，覆盖路整篇替换照样落盘，于是同一张卡在新建与更新后
    概念名一个有、一个空，报告闸门报「概念名不符：云端「」」。
    """
    first = next((i for i, ln in enumerate(lines) if ln.strip()), None)
    if first is None or not lines[first].strip().startswith("#"):
        return
    if first + 2 < len(lines) and not lines[first + 1].strip() \
            and lines[first + 2].strip() and not lines[first + 2].strip().startswith("#"):
        err("首行标签段后多了一个空行，概念名被隔开了——云端按第二行取概念名会读成空串；"
            "删掉这个空行，让概念名紧接标签行")


def _check_concept_layout(lines: list[str]) -> None:
    """2) 概念名结构（ERR/WARN）：第二行应为概念名，标题后必须空一行接正文，概念名行不得是标签。"""
    # 2) 标签段后第二行应为概念名称标题（非空），第三行空行接正文
    # 注意：标签段后空行（line 2 = 空）是已知误报（flomo 存储层自动插空行），只提示不阻断
    if len(lines) > 1 and lines[1].strip() == "":
        warn("标签段后第二行应为概念名称（简明概括卡片主题的名词/概念），不应为空行")
    elif len(lines) > 2 and lines[2].strip() != "":
        err("标题行后必须空一行再接正文（标题单独成段）——缺少空行时 flomo 会将标题与正文首段合并为一大段，无法辨识标题")
    # 概念名行不得以 # 开头：否则卡片签名（首行标签段 + 第二行概念名）不成立，
    # 会导致签名取不到 → 幂等查重失效 + SOP 闸门凭证无从校验，一路静默放行。
    # 此检查必须在「结构本身不合规」层就报错，不能依赖下游以缺签名为由兜底。
    for i in range(1, min(3, len(lines))):
        s = lines[i].strip()
        if s and s.startswith("#"):
            err(f"第 {i + 1} 行是标签（以 # 开头），但它应为概念名称——"
                f"标签只能出现在首行标签段，多写一行标签会让卡片签名失效"
                f"（连带使写前幂等查重与 SOP 闸门校验同时失效）")
            break


_HEADING_RE = re.compile(r"^\s*要点\s*[:：]\s*$")


def _check_heading_block(lines: list[str]) -> None:
    """2b) 缺「要点：」引导行（ERR）：H14 的正文骨架，没有它就不是卡片格式。

    为什么单列一项：此前格式组检查了标签行、概念名、加粗、要点里的小标签，
    却没有一项要求「要点：」这一行本身存在。结果是只有段落、一条要点都没有的卡
    照样 0 错放行——用户看到的就是「有些卡片连『要点』两个字都没有」。
    判据只认独立成行的「要点：」（半角冒号、两侧空格都放行）；句中出现不算。
    """
    filled = [i for i, ln in enumerate(lines) if ln.strip()]
    if len(filled) < 3:
        # 连正文都没有的情况由 _check_body_length 报，这里不重复。
        return
    concept_at = filled[1]          # 第一非空行是标签段，第二非空行是概念名
    if _HEADING_RE.match(lines[concept_at]):
        # 概念名位被「要点：」占了：这是概念名缺失，由 _check_concept_layout 报，
        # 这里再报一次只是同一个毛病数两遍。
        return
    body = lines[concept_at + 1:]
    if any(_HEADING_RE.match(ln) for ln in body):
        return
    err("正文缺少「要点：」引导行——H14 的卡片骨架是「标签行 → 概念名 → 空行 → "
        "结论句 → 空行 → 要点： → 列表」。只有段落、没有要点的卡不是卡片格式；"
        "把结论之后的内容整理成「- 对象标签：内容」的列表，并在列表前单独一行写「要点：」")


_GLUE_BULLET = re.compile(r"[^\n]- [^-—–\s][^\n]{0,14}：")


def _check_bullet_break(lines: list[str]) -> None:
    """2c) 要点未换行（ERR）：追加要点时少了换行，两条要点粘在同一行。

    事故形态：云端读回是「…适合做区域大气演化与气候影响研究- 塔体结构：不靠厚重
    墙体…」——读者看到的是一条没有标签的长句，要点结构整段塌掉，而格式组此前只认
    行首的「- 」，粘在行中的那一条既不报错也不计数。判据只看非行首出现的「- 词：」，
    命中即 ERR，改法是把换行补回去、并按主题把要点移到该在的位置。
    """
    for i, ln in enumerate(lines, 1):
        s = ln.strip()
        if not s:
            continue
        hits = [m.start() for m in _GLUE_BULLET.finditer(s)]
        if s.startswith("- "):
            hits = [h for h in hits if h > 0]   # 行首那一条是正常要点，不算粘连
        if hits:
            err(f"第 {i} 行的要点标记「- 」没有换行，两条要点粘成了一行——"
                "补齐换行后再按主题把新增要点插到该在的位置，不要一律追加到末尾")


def _check_body_length(content: str, lines: list[str]) -> None:
    """3) 正文（ERR）：正文为空，或含标签段超过字数上限。"""
    # 3) 正文
    body = "\n".join(lines[1:]).strip()
    if not body:
        err("正文为空")
    # 字数上限：与 SKILL「卡片格式」承诺的硬限一致（含标签段，按字符数计）。
    # 上限存在的意义是防膨胀——超限往往是该拆卡或多事件混装（见 H7）的信号。
    total_len = len(content)
    if total_len > MAX_MEMO_CHARS:
        err(f"卡片正文含标签段共 {total_len} 字，超过上限 {MAX_MEMO_CHARS} 字"
            f"——超出须精简，或按 H7 拆分多事件")


def _check_markup(lines: list[str]) -> None:
    """4) Markdown / HTML 残留（ERR/WARN）：本库禁一切强调语法，含加粗。"""
    # 4) Markdown / HTML 残留检测
    #
    # **本库禁止一切 markdown 强调语法，含加粗**（H14）。`get_format_guide` 确实
    # 把 `**文字**` 列在受支持清单内、客户端也会渲染，但**「能渲染」不等于「该用」**——
    # 本库的卡一律纯文本，强调靠句式与结构承担。故判据不是官方受支持清单，
    # 而是本库这条更严的规矩：`**` / `~~` / `*斜体*` / 反引号一律 ERR。
    #
    # 曾按官方清单放行加粗，那是错的：拿外部格式事实覆盖了本库规则，
    # 还写进文档当成「不得删除正文里的加粗」的正面授权。凡此库不欲出现的语法，
    # 一律 ERR，不设 WARN 出口。
    for i, ln in enumerate(lines[1:], start=2):
        s = ln.strip()
        if not s:
            continue
        if re.match(r"^#{1,6}\s", s):
            warn(f"第 {i} 行疑似标题语法（flomo 不渲染），建议改为普通文本")
        if s.startswith(">"):
            warn(f"第 {i} 行引用语法 >（flomo 不渲染，建议改为普通文本）")
        if s.startswith("```"):
            err(f"第 {i} 行代码块 ```（flomo 不支持）")
        # 水平分隔线 `---` / `* * *` / `___`：卡面只有标签段、概念名、要点三块，
        # 分隔线在云端会被渲染成横线（`---` 存回来变成 `* * *`），既不是本库格式，
        # 还会让写后回读被判「正文不一致」——过去正是把这处差异当成「渲染差异」放行，
        # 才让带分隔线的卡一层层传下去。出现即 ERR。
        if _RULE_RE.match(s):
            err(f"第 {i} 行是水平分隔线（{s}）：卡片不用分隔线，删掉这一行，"
                f"上下要点并成同一个列表")
        if _is_table_row(s):
            warn(f"第 {i} 行疑似表格 |（flomo 不渲染，成组数字/kpi 改用列表）")
        if re.search(r"!\[[^\]]*\]\(", s):
            err(f"第 {i} 行图片语法 ![（flomo 不支持）")
        if re.search(r"\[[^\]]*\]\(https?://", s):
            warn(f"第 {i} 行 Markdown 链接 [text](url)（flomo 不渲染，建议改为纯文本 URL）")
        # 裸邮箱地址：云端会自行链接化成 `[a@b.c](mailto:a@b.c)`，**写入方无从决定**。
        # 后果不是「显示难看」（渲染后看着是链接），而是存回的正文与草稿不再逐字相同：
        # 回读比对要为此单开一条宽容（`flomo_client._AUTO_MAILTO`），任何按原文对账的
        # 检查都得跟着加特例。故宁可提示改写（如 `a(at)b.c`、去掉域名示例），
        # 保持「写进去什么、存回来什么」这条不变量。只 WARN：确有需要写明地址的卡
        # （联系邮箱本身就是要写的信息）不能因此阻塞。
        if _BARE_EMAIL.search(s):
            warn(f"第 {i} 行含裸邮箱地址（云端会存成 [地址](mailto:地址)，与草稿不再逐字相同）"
                 f"——非必要建议改写为 a(at)b.c 这类形式")
        # 加粗 `**文字**`：**本库禁止**。flomo 渲染层虽支持，但本库卡一律纯文本，
        # 强调靠句式承担。须在剔除加粗**之前**判定，否则加粗被 _strip_bold 剔掉后
        # 这一行就查不出来了。
        if _BOLD_RE.search(s):
            err(f"第 {i} 行含加粗语法 **（本库禁止任何 markdown 强调，含加粗）"
                f"——强调靠句式与结构承担，直接写纯文本")
        # 删除线 `~~`：同样禁止。
        if _DELETION_RE.search(s):
            err(f"第 {i} 行含删除线语法 ~~（本库禁止任何 markdown 强调）"
                f"——改写为纯文本")
        # 单星号斜体：加粗已由上一条独立拦下，这里只需在剔除加粗后判单星号，
        # 否则每个加粗都会被当成斜体误报。行首 `* ` 已在列表分支放行。
        # 两支并查：整段无空白的中日文斜体 + 含空格的英文斜体（后者靠纯 ASCII 词
        # 与数学记号区分），两支都只拦真正的 markdown 斜体，不碰 `f*g 与复共轭 z*`。
        if _ITALIC_RE.search(_strip_bold(s)) or _ITALIC_ASCII_RE.search(s):
            err(f"第 {i} 行含单星号斜体语法 *文字*（本库禁止任何 markdown 强调）"
                f"——改写为纯文本")
        # 粗斜体 `***文字***`：加粗剔除后残留孤立 `*`、成对条件不成立，
        # 斜体分支兜不住，须显式拦——三重星号同属禁止的强调语法。
        if _BOLD_ITALIC_RE.search(s):
            err(f"第 {i} 行含粗斜体语法 ***（本库禁止任何 markdown 强调，含三重星号）"
                f"——改写为纯文本")
        # 行内代码 `代码`：官方清单无此项，反引号会原样显示。
        if "`" in s:
            err(f"第 {i} 行含行内代码反引号（flomo 不渲染，反引号会原样显示）"
                f"——代码/命令名直接写纯文本，不要加反引号")
        # 未受支持的 inline HTML：`<mark>` `<u>` 在清单内（豁免），其余标签原样显示。
        # 尖括号单独出现属数学记号（|Im z|<d/2），故只拦**成对闭合**的标签形态。
        # 同一行多个同类标签只报一条：`<b>甲</b> 与 <i>乙</i>` 是**一处**写法错误，
        # 逐标签各报一条会把错误数放大，掩盖真正需要改的点数。
        bad_tags = _unsupported_tags_in(s)
        if bad_tags:
            err(f"第 {i} 行含 HTML 标签 <{'>, <'.join(bad_tags)}>（本库禁止任何 HTML 强调"
                f"标记，含 <mark> 与 <u>）——改写为纯文本。尖括号里的占位符也算："
                f"渲染层会把它当标签吞掉，实测 pair <origin> 写入后 <origin> 直接消失"
                f"（写入成功、回读少字），命令占位符请写成 pair origin 或 [origin]")


def _check_inline_hash(lines: list[str]) -> None:
    """4.5) 正文内 accidental #tag（ERR）：标签只写在首行，正文行内的 # 词一律判脏标签。"""
    # 4.5) 正文内 accidental #tag（flomo 会把任意 #xxx 当标签，造成脏标签）
    #      约定：标签只写在首行；正文行内的 #词 / #数字 / #( 等属意外，必须改。
    #      含 http 的行整行跳过（URL 里的 #fragment 不构成脏标签）。
    #      注意：正文里的 / 斜杠（如「Mori/Siu–Yau」「消失/刚性/估计」）是正常书写，
    #      不当作脏标签扫描；脏标签认定只针对标签段本身与正文 # 形态。
    #      判定放宽为「# 后紧跟任意非空白字符」（原实现漏掉 '#(' 形态）。
    for i, ln in enumerate(lines[1:], start=2):
        s = ln.strip()
        if not s or "http" in s:
            continue
        # 原正则只认 # 后跟 [A-Za-z0-9_中文]，漏掉 '#(' 这类形态。
        # flomo 的判定只看 # 后是否紧跟非空白字符，故放宽为 \S。
        for m in re.finditer(r"#(\S{1,40})", s):
            if m.start() == 0:
                continue  # 行首标题已在 4) 处理
            err(f"第 {i} 行正文含 '#{m.group(1)}'（flomo 会把它当标签，造成脏标签）；"
                f"数学里的球面导数等一并写作 ♯（U+266F）或改写成文字，勿用 ASCII 的 #")


def _check_placeholders(content: str) -> None:
    """5) 占位 / 生造来源风险（ERR）：example / placeholder / TODO / lorem。"""
    # 5) 占位 / 生造来源风险
    # 用 \b 词边界，避免误伤含 todo/lorem 子串的正常词（如 Mastodon、loremipsum 等）
    if re.search(r"example\.(com|org)|待补|\bplaceholder\b|\bTODO\b|\blorem\b", content, re.I):
        err("正文含 example/placeholder/TODO/lorem 占位，疑似未完成或生造内容")


def _check_status_line(lines: list[str]) -> None:
    """5.5) 旧格式状态行（WARN）：末两行 + 白名单修饰词 + 冒号式才提示，交人判断。"""
    # 5.5) 旧格式遗留检测：状态行 / 来源行（WARN 提示，不阻塞写云）
    # 卡片格式硬限：无状态行、无来源行。为避免误伤正文要点（如「电力来源：火电为主」这类
    # 主语+来源的正常论述句），仅在下列三个条件同时成立时才提示：
    #   a) 行首（允许 -/*/~/• 列表标记与 1. 序号）后紧跟「白名单修饰词 + 状态/来源/报道/出处 + 冒号」；
    #      修饰词不在白名单的一律不报（「电力来源：」是正文要点，不是卡片级来源行）。
    #   b) 该行位于卡片最后两个非空行——卡片级元信息行只可能出现在末尾，正文中间一律不报。
    #   c) 冒号后内容不超过 200 字（或含 http 链接）——冒号后是长论述的视为正文，不报。
    # 命中只判 WARN：这类行多半是数据/参考类要点，交由人工判断，不阻塞写卡。
    # 5.5) 旧格式遗留检测：状态行（WARN 提示，不阻塞写云）
    # 说明：**来源类**行（来源：/ 报道：/ 参考：…）已由 5.8) 以 ERR 硬阻断，此处不再重复提示，
    # 只保留「状态」类的 WARN——状态行（状态：/ 当前状态：/ 进展状态：）是历史卡遗留，属人工判断项。
    # 判据本身在模块级（META_STATUS_LINE_RE），与批量清状态行的脚本共用同一份正则：
    # 各写一份必然漂移——脚本按自己的宽口径删行，判据却按窄口径复查，漏删的永远不报。
    nonempty = [i for i, ln in enumerate(lines) if ln.strip()]
    last_line_no = (nonempty[-1] + 1) if nonempty else 0
    for i, ln in enumerate(lines[2:], start=3):  # 跳过首行标签段、第二行概念名称
        s = ln.strip()
        if not s:
            continue
        m = META_STATUS_LINE_RE.match(s)
        if not m:
            continue
        label = m.group(0).strip().rstrip("：:")
        if re.fullmatch(r"(?:[-*~\u2022]\s*)?(?:\d{1,2}[.、)]\s*)?"
                        r"(?:当前|进展|最新|追踪|更新|既往)?状态", label):
            err(f"第 {i} 行是卡片级状态行「{label}：」——正文只写概念本身，"
                f"不写这张卡的进度 / 评审 / 核验状态（H15）。整行删除；"
                f"确属概念属性就写成带对象的要点（如「运行状态：并网」），不要留裸状态标签")
            continue
        if i < last_line_no - 1:
            continue  # 非末尾行：视为正文要点，不报
        tail = re.split(r"[：:]", s, maxsplit=1)[-1].strip()
        if len(tail) > 200 and "http" not in tail:
            continue  # 冒号后是长论述：视为正文，不报
        warn(f"第 {i} 行疑似旧格式状态行（卡片格式硬限：无来源行、无状态行）——匹配到「{m.group(0).strip()}」；"
             f"若这是正文要点可忽略，若确为卡片级状态行请删除该行，把信息融入正文对应要点或直接省略")


def _check_ascii_subscript(lines: list[str]) -> None:
    """5.13) ASCII 下标（ERR）：`ω_F` `B_r` `O_F` 回读会被转义成反斜杠。

    flomo 把下划线按 Markdown 转义存起来，云端正文因此显示成「ω\\_F」——读者看到的是
    反斜杠，而本地草稿是干净的，逐字比对照样通过。H14 要求纯文本、公式用 Unicode，
    故正文出现「拉丁/希腊/数学字母 + 下划线 + 字」一律判错，改用 Unicode 下标或中文表述。
    """
    pat = re.compile(r"[A-Za-z0-9\u0370-\u03ff\u2200-\u22ff]_[A-Za-z0-9\u0370-\u03ff]+")
    for i, ln in enumerate(lines[2:], start=3):
        s = URL_IN_LINE.sub(" ", ln)
        m = pat.search(s)
        if not m:
            continue
        err(f"第 {i} 行含 ASCII 下标「{m.group(0)}」——云端会把下划线转义成反斜杠，"
            f"正文显示为「{m.group(0).replace('_', chr(92) + '_')}」。"
            f"公式用 Unicode 下标或写成中文（「n 的 9/4 次方」「ω 关于域 F 的值」），"
            f"不要用下划线拼下标（H14）")


# 5.14) 题库 / 试卷语境（ERR）：题目结构信息只属于载体（H35）。
# 判据只认答题语境词本身，不看去处是否提到试卷——「按字母指选项」「本题」这类
# 自指一旦出现，说明正文写的是题而不是概念。刻意不收裸「选项」「正确率」「解析」：
# 产品可选项、识别正确率、解析解都是正常概念内容，纳入会逼人改写术语。
QUIZ_CONTEXT_PATTERNS = [
    (re.compile(r"正确答案|标准答案|参考答案"), "答案口径"),
    (re.compile(r"(?:全站|答题|做题)正确率|易错项|易错选项|高频错项"), "统计口径"),
    (re.compile(r"本题|此题|该题|题干|题目问|这道题|该选项"), "题目自指"),
    (re.compile(r"选项\s*[A-Da-d](?![A-Za-z0-9])|四个选项|排除项|干扰项"), "选项指代"),
    (re.compile(r"单选题|多选题|判断题|不定项选择"), "题型标识"),
    (re.compile(r"答题(?:时间|时长|用时|速度)"), "答题过程"),
]


def _check_quiz_context(content: str) -> None:
    """5.14) 题库 / 试卷语境（ERR）：题目结构信息归载体，正文只写概念本身。"""
    labels = [label for pat, label in QUIZ_CONTEXT_PATTERNS if pat.search(content)]
    if labels:
        err("正文含题库 / 试卷语境（" + "、".join(dict.fromkeys(labels)) +
            "）：题目结构归载体，卡片只写被问到的那一个概念（H35）")


# 5.15) 干部以姓名为卡名（ERR）：干部人事素材的主体换成职务（H36）。
# 判据是两条同时成立：素材是干部人事类（正文出现通报语境，或首行标签落在干部人事簇），
# 且概念名是「姓氏起头 + 2–6 个汉字」的人名形态。在任干部与在查干部同等对待：
# 主体是职务本身，人名只在卡内「历任人员」行出现。
# 只写在读侧、不做语义推断：带职务 / 机构词的名（`某市市长`、`某局`）一律放行，
# 罪名与制度名（留置、双开、受贿）按白名单放行——它们本身就是概念，不是当事人。
UNDER_INVESTIGATION_RE = re.compile(
    r"涉嫌严重违纪违法|严重违纪违法|接受纪律审查和监察调查|接受审查调查|"
    r"被留置|被双开|开除党籍|开除公职")
# 干部人事簇：首行标签带其一即按干部素材处理，不再依赖通报语境。
# 在任干部没有「被查」字样，旧实现因此漏放——这是本条从「被查」扩到「干部」的落点。
LEADER_CADRE_TAG_TOKENS = ("人事", "干部", "反腐")
COMMON_SURNAMES = frozenset(
    "王李张刘陈杨黄赵吴周徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾肖田董袁潘于蒋蔡余杜叶程"
    "苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏付方邹熊秦白江阎薛尹段雷黎史龙陶贺顾毛郝龚邵万钱"
    "严覃武戴莫孔向汤")
ROLE_OR_ORG_TOKENS = (
    "书记", "委员", "主席", "市长", "省长", "县长", "区长", "镇长", "乡长", "主任", "局长",
    "厅长", "部长", "院长", "校长", "馆长", "所长", "站长", "社长", "队长", "组长", "庭长",
    "检察长", "法官", "董事长", "总经理", "经理", "行长", "司长", "处长", "科长", "参赞",
    "大使", "秘书", "专员", "督察", "巡视", "代表", "董事", "监事", "办公厅", "委员会",
    "政府", "法院", "检察院", "纪委", "监委", "公安", "公司", "集团", "管理局", "署", "办",
    "中心", "学校", "医院", "银行", "大学", "学院", "研究所", "研究院")
# 职务名尾词：名字带其一即按「职务卡」处理。与上面的机构词分开——机构卡（`某局`）
# 不要求标「被查」，只有职务（`…部长``…秘书长``…副省长`）才要。
ROLE_SUFFIX_TOKENS = (
    "书记", "部长", "省长", "市长", "县长", "区长", "镇长", "乡长", "主任", "局长", "厅长",
    "院长", "校长", "馆长", "所长", "站长", "社长", "队长", "组长", "庭长", "检察长",
    "秘书长", "董事长", "总经理", "经理", "行长", "司长", "处长", "科长", "参赞", "大使",
    "秘书", "专员", "督察", "委员", "主席", "代表", "董事", "监事", "总理", "总裁",
    "党组", "成员", "常委")
CONCEPT_NOT_PERSON = frozenset((
    "留置", "双开", "审查调查", "纪律审查", "监察调查", "受贿", "贪污", "渎职", "纪律处分",
    "党纪处分", "政务处分", "职务违法", "职务犯罪", "巡视", "巡察", "举报", "八项规定",
    "四风", "廉洁", "监察法", "处分条例"))


def _is_cadre_material(lines: list[str]) -> bool:
    """干部人事素材判据：正文有通报语境，或首行标签落在干部人事簇（含在任干部）。"""
    content = "\n".join(lines)
    if UNDER_INVESTIGATION_RE.search(content):
        return True
    return has_tag_token(lines[0], LEADER_CADRE_TAG_TOKENS)


def _check_under_investigation_name(lines: list[str]) -> None:
    """5.15) 干部以姓名为卡名（ERR）：干部人事素材改立职务卡（H36）。"""
    idx = concept_name_index(lines)
    if idx is None:
        return
    name = lines[idx].strip()
    if not name or not _is_cadre_material(lines):
        return
    core = re.sub(r"[（(].*?[)）]", "", name).strip()
    if core in CONCEPT_NOT_PERSON or any(t in core for t in ROLE_OR_ORG_TOKENS):
        return
    if not re.fullmatch(r"[\u4e00-\u9fff·]{2,6}", core):
        return
    if core[0] not in COMMON_SURNAMES:
        return
    err(f"概念名「{core}」是干部姓名：干部不以姓名为概念名（H36），"
        f"换成他担任的职务（如「某市市长」），卡内写这个职务的历任人员、按任期先后排列，"
        f"在任者标「在任」、被查者标「被查」；不列该人历任过哪些职务")


def _check_post_card_mark(lines: list[str]) -> None:
    """5.16) 职务卡未标任职状态（ERR）：干部人事素材里的职务卡须点出在任 / 被查（H36）。"""
    idx = concept_name_index(lines)
    if idx is None:
        return
    name = lines[idx].strip()
    content = "\n".join(lines)
    if not name or not _is_cadre_material(lines):
        return
    core = re.sub(r"[（(].*?[)）]", "", name).strip()
    if not any(t in core for t in ROLE_SUFFIX_TOKENS):
        return
    content_has = "\n".join(lines)
    if "被查" in content:
        return
    if UNDER_INVESTIGATION_RE.search(content_has):
        err(f"职务卡「{core}」没有标出被查：通报语境里，该职务的历任人员行须写明谁在任内被查（H36）")
        return
    if "在任" in content or "现任" in content:
        return
    err(f"职务卡「{core}」没有标出任职状态：干部人事素材里，该职务的历任人员行须写明"
        f"谁在任、谁任内被查（H36）")


# 5.17) 职务卡写入被查人员案情 / 履历（ERR）：职务卡只记「谁在任、谁被查」，
# 不把通报里的罪名、公诉节点与指控细节搬进来（H36：「不列该人履历」「口径停在涉嫌 / 正接受」）。
# 事故来源：INC-0014。在「山西省人大常委会副主任」卡里加了两条「涉刑记录」「指控要点」，
# 把该干部的履历与公诉指控整段搬进职务卡；旧检查只问「有没有标被查」，没查写进去的是什么。
# 两层判据都只在「职务卡 + 干部人事素材」下生效——机构卡写通报进展是正常内容，不在此列：
#   a) 要点标签本身是案情 / 履历栏目（涉刑记录、指控要点、履历…）；
#   b) 正文出现罪名、司法节点或指控细节（受贿罪、提起公诉、数额特别巨大、非法收受…）。
# 触发后同一句修法：删掉该条，在在任记录里给人名补「被查」状态与任期。
POST_CARD_CASE_LABEL = re.compile(
    r"^(?:涉刑记录|指控要点|案情|违纪事实|履历|简历|个人履历|公诉进展|审判进展)")
POST_CARD_CASE_TEXT = re.compile(
    r"(?:受贿|贪污|行贿|滥用职权|玩忽职守|徇私|巨额财产来源不明|利用影响力受贿)罪"
    r"|提起公诉|批准逮捕|作出逮捕决定|移送检察机关|审查起诉|判处|获刑|有期徒刑"
    r"|数额特别巨大|非法收受|谋取不正当利益|为他人谋取利益|职务上的便利")


def _role_card_core(lines: list[str]) -> str | None:
    """干部人事素材里的职务卡：返回去掉括号注记的概念名，不是则 None。"""
    idx = concept_name_index(lines)
    if idx is None:
        return None
    name = lines[idx].strip()
    if not name or not _is_cadre_material(lines):
        return None
    core = re.sub(r"[（(].*?[)）]", "", name).strip()
    if not any(t in core for t in ROLE_SUFFIX_TOKENS):
        return None
    return core


def _check_post_card_case_detail(lines: list[str]) -> None:
    """5.17) 职务卡写入被查人员案情 / 履历（ERR）：只记谁在任、谁被查（H36）。"""
    core = _role_card_core(lines)
    if core is None:
        return
    for ln in lines[2:]:
        s = ln.strip()
        if not s:
            continue
        body = s[2:].strip() if s.startswith(("- ", "• ")) else s
        label = re.split(r"[：:]", body, maxsplit=1)[0].strip()
        if s.startswith(("- ", "• ")) and POST_CARD_CASE_LABEL.match(label):
            err(f"职务卡「{core}」写了「{label}」栏目：职务卡只记历任人员、任期与「在任 / 被查」"
                f"状态，不列该人履历与案情细节（H36）——删掉这条，在在任记录里给人名补「被查」")
            return
        m = POST_CARD_CASE_TEXT.search(body)
        if m:
            err(f"职务卡「{core}」写了案情 / 履历细节（「{m.group(0)}」）：口径停在「涉嫌 / 正接受」，"
                f"罪名、公诉进展与涉案金额留在通报里（H36）")
            return


# 5.18) 职务卡「在任记录」缺任期（ERR）：「按任期先后排列」就要求每条人员带任期年份（H36）。
# 事故来源：INC-0014 同轮——被查者写成「岳普煜（党组成员、副主任，被查）」，没有任期，排不出先后，
# 用户当场指出「在任记录任期呢」。判据：在任 / 历任行按分号切出的每条人员，须出现四位年份。
POST_CARD_ROSTER_LABEL = re.compile(r"^(?:在任记录|历任人员|历任者|历任|任职记录|现任)")
YEAR_IN_ENTRY = re.compile(r"(?:19|20)\d{2}\s*年")


def _check_post_card_roster_years(lines: list[str]) -> None:
    """5.18) 职务卡在任记录缺任期（ERR）：每条人员须带任期年份，按任期先后排列（H36）。"""
    core = _role_card_core(lines)
    if core is None:
        return
    for ln in lines[2:]:
        s = ln.strip()
        if not s.startswith(("- ", "• ")):
            continue
        body = s[2:].strip()
        if not POST_CARD_ROSTER_LABEL.match(body):
            continue
        parts = re.split(r"[：:]", body, maxsplit=1)
        if len(parts) < 2:
            continue
        for entry in re.split(r"[；;]", parts[1]):
            entry = entry.strip()
            if entry and not YEAR_IN_ENTRY.search(entry):
                err(f"职务卡「{core}」的在任记录条目「{entry[:30]}」没有任期年份："
                    f"历任人员按任期先后排列，每条都要带任期（如「2018 年任，2023 年卸任，被查」）"
                    f"（H36）")
                return


def _check_carrier(lines: list[str]) -> None:
    """5.6) 卡片载体元信息（ERR/WARN）：截图 / 讲义 / 页码 / UP主 等取材交代，含概念名行的载体词提示。"""
    # 5.6) 卡片载体元信息检测（ERR）
    # 把"B 站数学直播截图，UP 主…""某课程讲义，定义 3"这类
    # **卡片取自什么载体**的信息写进概念卡正文（含首段括号与要点句内），与概念无关。
    # 5.5) 只认"行首白名单词 + 冒号 + 位于末两行"，括号式 / 句中式载体标注全部漏检，故补本项。
    #
    # 分四层，防止误伤：
    #   a) 材料结构词（carrier_hard）：如图 / 见图 / 上图 / 该图 / 第 N 页 / UP主 / B站 / PPT——
    #      指向的是材料的排版位置或来源账号，正常正文不会用它描述概念本身，出现即 ERR。
    #   b) 材料名（carrier_material）：截图 / 截屏 / 录屏 / 讲义 / 课件 / 板书 / 字幕 / 批注 /
    #      原图 / 配图 等。原先把它们与 a) 并列、正文一出现就 ERR，理由是「几乎只可能用于
    #      交代取材」。这个断言被真实卡证伪：截图压缩工具卡的主题就是「截图」，游戏卡的
    #      「支持简体中文界面与字幕」是本地化范围，课件生成、字幕翻译同理——判错逼着人把
    #      「字幕」改写成「文本」，等于用改写素材换取过检。
    #      现改为**正面定义**：只在「出处标注语境」下判 ERR——行内另有出处引导词
    #      （据 / 摘自 / 引自 / 来自 / 如图 / 所示 / 中可见 / 中显示），或该词落在括号注释里。
    #      无出处语境只 WARN 交人读。取舍写明：宁可漏成人工判断项，不逼人改写素材术语。
    #   c) 取材标注词（carrier_ctx）：公众号 / 视频号 / 哔哩哔哩 / 抖音 / 直播 / 课程 / 讲座 / 专栏 等，
    #      本身可能是卡片主体（如"微信公众号"是产品概念），故只在**括号式注释**里出现才 ERR。
    #      「课程」「课堂」已从本层移除：教育类卡片的正文里「（校本课程建设）」「（课堂教学）」
    #      是内容不是取材，实测把西部县中振兴卡的五条路径整条判错——逼人改教育术语换过检。
    #      真的取材语境（课程字幕 / 课堂录像）由 carrier_hard 的复合词分支兜住。
    #   d) 歧义词（carrier_weak）：视频 / 音频 / 直播 / 演讲 / 发布会 / 访谈 等，括号内出现只 WARN
    #      人工判断。"直播"原在 ctx 层，因可能是业务名词（如 "4D 直播"），降级到 weak：
    #      真载体语境（直播截图 / 直播间）必有 strong 词（截图 / UP主 / B站）兜底判 ERR，
    #      不靠 "直播" 单独阻断——专业名词不得为过检而改写。
    # 注意：本项 early-return 的字面量只针对"材料载体"（截图/讲义/课件）。
    # "报道 / 消息 / 通报 / 通报方 / 官网 / 作者"这类**事件自身的来源信息**不在此处判，
    # 而是由 5.8) 单独以 ERR 硬阻断（见 H15/H16：一切来源字样一律删除，无豁免）。
    carrier_hard = re.compile(
        r"(?<![A-Za-z/\.])[Pp][Pp][Tt](?![A-Za-z])"
        r"|[Uu][Pp]\s*主|[Bb]\s*站|bili\s*bili"
        r"|第\s*\d+(?:\s*[-–—~]\s*\d+)?\s*页|\d+\s*[-–—~]?\s*\d+\s*/\s*\d+\s*页|\d+\s*[/／]\s*\d+\s*页"
        # 「该图」指代材料的排版位置；「该图片」是普通名词（诉讼里的包装盒图片），
        # 不指材料位置。不加这个负向断言，凡正文提到「该图片」一律判错并逼人改词。
        r"|如图|见图|图中所?示|上图|下图|该图(?!片)|这张图"
        # 自指式的取材说法：即便没有「据/如图」，也明确是在交代材料位置或省略理由
        r"|见\s*(?:板书|截图|截屏|录屏|原图|配图|讲义|课件|字幕|附表|附件)"
        r"|此处从略|不再赘述"
        # 「课程字幕 / 直播录像」这类带限定语的复合词，无歧义地指材料本身
        r"|(?:课程|直播|视频|课堂|会议|讲座)\s*(?:字幕|录像|录音|回放)"
    )
    carrier_material = re.compile(
        r"截图|截屏|录屏|屏摄|讲义|课件|幻灯片|板书|字幕|批注|听课|课程记录|课程笔记|续页|原图|配图"
    )
    # 出处标注语境：出现这些词，才把「截图 / 字幕」读成「交代取材」。
    # 不收单字「见」「如」——「意见」「如果」会把整行污染成出处语境，反过来让 b) 层失效。
    # 「据」也不收裸字：`数据` / `依据` / `根据` 里都有它，实测把「可点击、截屏、控制
    # 浏览器」这类能力描述污染成取材自述（真实误报见 Cursor 卡的能力扩展一条）。
    source_hint = re.compile(
        r"(?<![依数根证占票单])据|摘自|引自|转自|节选|来自|如图|见图|所示|中可见|中显示|详见")
    carrier_ctx = re.compile(
        r"公众号|视频号|小程序|哔哩哔哩|抖音|快手|小红书|录播|讲座|订阅号|推文"
    )
    carrier_weak = re.compile(r"视频|音频|回放|演讲|发布会|访谈|播客|直播")

    def _bracket_is_enum(grp: str) -> bool:
        """括号内是不是**多项并列清单**（含顿号/分号）。

        出处标注括号里通常只有材料名（可能带页码/日期），不会用顿号串起一串
        并列项。把清单也算成「交代取材」，会把「清理旧下载、构建缓存、陈旧截屏
        等」这类**概念自身的内容**判成载体标注（实测真实误报）。
        """
        return bool(re.search(r"[、；;]", grp[1:-1]))

    def _carrier_scan(line_no: int, text: str, only_brackets: bool) -> tuple[list[str], list[str]]:
        """扫描一行，返回 (强/标注类命中列表, 歧义类命中列表)；only_brackets=True 时只查括号注释。"""
        hard: list[str] = []
        soft: list[str] = []
        if not text.strip():
            return hard, soft
        groups = BRACKET_RE.findall(text)
        if not only_brackets:
            hard += [m.group(0).strip() for m in carrier_hard.finditer(text)]
            # 材料名只有在出处语境里才算「交代取材」；否则它是概念本身（截图压缩、字幕翻译）。
            # 出处语境 = 行内有出处引导词，**或这个词本身落在某个括号注释里**。
            # 不能写成「行内只要有任何括号」——能力描述句里的括号（`（需装 Chrome 或
            # Chromium）`）与该材料名无关，却把整行判成取材自述（实测真实误报）。
            spans = [(m.span(), m.group(0)) for m in BRACKET_RE.finditer(text)]
            for m in carrier_material.finditer(text):
                in_bracket = any(
                    s <= m.start() < e and not _bracket_is_enum(g)
                    for (s, e), g in spans)
                if source_hint.search(text) or in_bracket:
                    hard.append(m.group(0).strip())
                else:
                    soft.append(m.group(0).strip())
        for grp in groups:
            hard += [m.group(0).strip() for m in carrier_ctx.finditer(grp)]
            if not only_brackets and not _bracket_is_enum(grp):
                # 括号注释本身就是交代取材的位置，括号里的材料名一律按标注判；
                # 多项并列清单除外（那是内容里的枚举，不是取材说明）
                hard += [m.group(0).strip() for m in carrier_material.finditer(grp)]
            soft += [m.group(0).strip() for m in carrier_weak.finditer(grp)]
        return list(dict.fromkeys(hard)), [w for w in dict.fromkeys(soft) if w not in hard]

    for i, ln in enumerate(lines[2:], start=3):  # 只扫正文：首行为标签段
        hard, soft = _carrier_scan(i, ln, only_brackets=False)
        if hard:
            err(f"第 {i} 行含卡片载体/来源信息「{'、'.join(hard)}」——概念卡正文只写概念本身，"
                f"禁止交代内容取自何种载体（截图 / 讲义 / 课件 / 字幕 / 板书 / 页码 / UP主 / 直播间 / 公众号 等），"
                f"无论放在首段括号、要点句内还是行首都一律禁止；请删除这类表述，"
                f"载体上没有的信息直接省略，禁止用「截图未展开」之类说法保留")
            continue  # 已判错的行不再叠加同主题提示
        for w in soft:
            warn(f"第 {i} 行含载体词「{w}」但没有出处引导词——若这是交代卡片取材来源（而非概念"
                 f"自身内容）按硬限删除；若该词就是卡片主体（如截图压缩、字幕翻译），可保留")

    # 概念名称行（第二行）不得用取材方式命名：材料结构词与材料名都提示（只 WARN，不阻塞）。
    # 平台 / 企业名（哔哩哔哩、微信公众号）作概念名合法，不在本项判定范围内。
    name_hit = [m.group(0).strip()
                for m in carrier_hard.finditer(lines[1] if len(lines) > 1 else "")]
    name_hit += [m.group(0).strip()
                 for m in carrier_material.finditer(lines[1] if len(lines) > 1 else "")]
    if name_hit:
        warn(f"第 2 行概念名称含载体词「{'、'.join(dict.fromkeys(name_hit))}」——概念名应只写概念本身，"
             f"不要用取材方式（截图 / 讲义 / 课件 等）命名")


def _check_event_source(lines: list[str]) -> None:
    """5.8) 事件来源信息（ERR）：报道方 / 通报方 / 发布方一律不得写入正文，含概念名括号内的通报方。"""
    # 5.8) 事件来源信息检测（ERR，硬阻断）——对应 SKILL H15 / H16。
    # 背景：5.5) 只在「末两行 + 冒号式 + 200 字内」才 WARN，正文首句的
    # 「据沈阳市纪委监委消息，…」「据路透社报道，…」「中央纪委国家监委网站 9 月 18 日发布」
    # 全部落在盲区；旧版更在载体检测里显式豁免"报道/消息/通报"，等于开后门。
    # 本项把「事件自身的报道方 / 通报方 / 发布方」按 H16 与材料载体同等对待，一律 ERR：
    #   卡片只陈述事件与概念本身，不署来源。违规出现在哪一行都判，不限行位与长度。
    #
    # 三层规则（从严设计，避免误伤正文里的普通词）：
    #   a) 来源引导式（source_lead）：行内任意位置，「据/根据/援引/源自 + 来源主体 + 消息/报道/
    #      通报/披露/介绍/称」或「据 + 来源主体」。来源主体限定为机构/媒体/平台后缀词，
    #      避免「据研究」「据报道」以外的普通论述被误伤——但「据报道 / 据消息」无主体也判。
    #   b) 发布/通报动作式（source_act）：「X 网站/纪委监委/… 发布（消息）」「通报称」「发文称」
    #      「官方发布渠道」「通报来源」「发布渠道」「消息来源」「转自/转载自 X」「原文链接」。
    #   c) 行首标签式（source_label）：行首（允许列表标记与序号）直接写
    #      「来源/报道/通报/发布/消息/出处/链接 + 冒号」——即 5.5) 的加强版，全行位生效。
    #
    # 豁免（避免误伤，均可解释为事件内容自身而非"交代来源"）：
    #   - URL 行整行跳过（http/https 出现即跳过，链接本身另有 4) 的 WARN 提示）。
    #   - 「据…称」后接的是**事件内容**而非来源主体时，来源主体正则不匹配即不判。
    # 来源主体：机构 / 媒体 / 平台名。三选一即匹配——
    # ① 带引号（含中英文引号、书名号、直角引号）的任意名称：「汕头纪检监察」「科创板日报」「海阳发布」
    # ② 以机构后缀结尾的连续串：纪委监委 / 监委 / 纪检监察组 / 网站 / 官网 / 公众号 / 视频号 /
    #    报社 / 通讯社 / 新闻 / 日报 / 时报 / 周报 / 网 / 社 / 部 / 厅 / 局 / 委 / 办
    # ③ 已知媒体清单（中文全称 + 常见英文站名）：路透/新华社/澎湃/The Information/NikonRumors 等
    # 反面：不为穷举名称而写死，故用结构匹配，避免「路透及多家媒体」这类变体漏检。
    # 引号内的来源主体须含**文字**（汉字或拉丁字母）：`据"1+3"政策体系` 里的引号是政策
    # 简称的引号，`据` 只是前一个词「公共数据」的尾字，旧写法把整段判成来源（实测误报）。
    # 真实来源名的形态下限是「有字」，纯数字加符号的不是名称。
    # 且首字必须是文字：报告原文的引语（「据"——三名此前健康活跃的"天线工程师」）以
    # 破折号起头，是引来的句子不是来源名，按首字非文字放行（实测 UAP 档案卡）。
    _org_quoted = (
        r"[「『“\"《](?=[\u4e00-\u9fffA-Za-z])"
        r"[^」』”\"》]{1,30}[」』”\"》]"
    )
    # 去掉书名号的那一份：只用于「主体 + 日期 + 发布/公布」句式。
    # 该句式里书名号包的多是**文书名**——「《…五年规划（…年）》8 月 18 日公布」
    # 说的是文件自身的出台时间，是内容不是来源（实测误报：港澳五年规划首段整行被拦，
    # 逼着删掉两份规划的公布日期）。报刊名作来源的形态是「据《人民日报》报道」，
    # 由 source_lead 兜住，不依赖这一支。
    _org_quoted_nobook = (
        r"[「『“\"](?=[\u4e00-\u9fffA-Za-z])"
        r"[^」』”\"]{1,30}[」』”\"]"
    )
    _org_suffix = (
        # 来源主体是名词短语，不以系动词收尾：「最大主题为新闻报道 13880」是语料主题
        # 计数，「为」把前半截变成谓语，整串不是机构名（实测情绪分析卡）。加上守卫后
        # 这类主题计数放行，而「海阳发布」「中央纪委国家监委网站」不受影响。
        r"[^，。；：\s（()）「」『』“”\"《》]{1,30}?(?<![为是])"
        r"(?:纪委监委|纪检(?:监察)?组|监委|派驻[^，。；：\s]{0,12}纪检监察组|"
        r"网站|官网|公众号|视频号|订阅号|"
        r"报社|通讯社|新闻社|日报|时报|周报|晚报|新闻网|"
        r"新闻|监察|纪委|纪检)"
    )
    # 载体后缀：专指「承载内容发布的平台/刊物」，用于无日期的「X 发布 Y」句式。
    # 不含裸「新闻/监察/纪委」——那些是机构词，单独出现时更像事件主体而非发布渠道。
    _org_carrier = (
        r"[^，。；：\s（()）「」『』“”\"《》]{1,30}?"
        r"(?:网站|官网|公众号|视频号|订阅号|"
        r"报社|通讯社|新闻社|新闻网|"
        r"日报|时报|周报|晚报)"
    )
    # 裸载体词：允许「公众号 5 月 1 日发布公告」这类无前缀写法（主体就是载体名本身）。
    _org_bare = r"(?:网站|官网|公众号|视频号|订阅号|纪委监委)"
    # 日月段：阿拉伯数字与中文数字同等认定（「9 月 18 日」/「九月十八日」/「九 月 十八 日」）。
    # 中文数字是制度类文本的常见写法，只认阿拉伯数字会造成真实漏检。
    _cnum = r"[一二三四五六七八九十〇零两]{1,4}"
    _day = r"(?:\d{1,2}|" + _cnum + r")"
    _month = r"(?:\d{1,2}|" + _cnum + r")"
    _date_part = (
        r"(?:(?:\d{1,4}|" + _cnum + r")\s*年\s*)?"
        r"\s*" + _month + r"\s*月\s*" + _day + r"\s*日"
    )
    _org_known = (
        r"(?:路透社|路透|新华社|中新社|中新网|美联社|法新社|彭博社|纽约时报|华尔街日报|金融时报|"
        r"泰晤士报|卫报|澎湃新闻|界面新闻|财新|第一财经|科创板日报|每日经济新闻|中国新闻周刊|"
        r"南方都市报|南方周末|南都晨报|内蒙古法制报|光明网|央广网|中国新闻网|人民网|央视|"
        r"人民日报|经济日报|The\s+Information|NikonRumors|TechCrunch|The\s+Verge|Ars\s+Technica|"
        r"清风中原|清风|惠州清风|汕头纪检监察|长安街知事|党建头条|安徽先锋|海阳发布|"
        r"路透及多家媒体|多家媒体|外媒|港媒|台媒)"
    )
    source_org = r"(?:" + _org_quoted + r"|" + _org_suffix + r"|" + _org_known + r")"
    source_org_nobook = r"(?:" + _org_quoted_nobook + r"|" + _org_suffix + r"|" + _org_known + r")"
    # 二、机构名与报道动词之间夹日期/「今天」「昨日」：「据路透社 9 月 18 日报道」「据彭博社 22 日报道」。
    #    同文件的 source_act 早就在认「机构 + 日期 + 发布」，source_lead 却要求二者紧邻，
    #    于是这一种最常见的写法整条漏判——本轮收口核查扫到的 9 处里有 5 处属此类，
    #    它们照样从「0 ERR」的复核底下穿了过去。
    _lead_time = r"(?:" + _date_part + r"|[今昨]天|[今昨]日)?"
    source_lead = re.compile(
        # 前置守卫：`依据《巴黎协定》` 里的「据」是「依据」的第二字，不是引导词；
        # 同理「数据」「根据」也常被误切。删除引导语时若不带这个守卫，会把
        # 「依据《巴黎协定》…」删成「依该项目…」——语义直接反转，且校验照样通过。
        r"(?<![依数根])(?:据|根据|援引|源自|转自|转载自|引自)\s*"
        r"(?:" + source_org + r")"
        r"\s*" + _lead_time + r"\s*"
        r"(?:消息|报道|通报|披露|介绍|通稿|发布|发布的消息|电)?"
    )
    # 三、媒体 / 机构描述词 + 名称 + 报道动词：「据游戏媒体 Eurogamer（9 月 16 日）报道」
    #    「据澳大利亚广播公司报道」——主体是拉丁名或「广播公司」这类描述词，既不带中文
    #    机构后缀、也不在已知名单里，上面三支（引号 / 后缀 / 名单）全部落空。同一轮的两篇
    #    素材（Eurogamer、VGC）都是以这个形状穿过校验的，属真漏洞不是清单长短。
    _org_media = (
        r"[^，。；：、\s「」『』“”\"《》]{0,10}?"
        r"(?:媒体|广播公司|电视台|通讯社|报社|杂志社|杂志|周刊|门户|网站|官网|新闻网)"
        r"[^，。；：“”\"《》]{0,30}?"
    )
    source_media = re.compile(
        r"(?<![依数根证占票单])(?:据|根据|援引|源自)\s*" + _org_media +
        r"\s*(?:消息|报道|通报|披露|介绍|通稿|发布)"
    )
    # 四、「据 + 短修饰 + 报道/消息/通报」：发展对象自身不是机构名，如「据公开军事报道」——
    #    「公开军事」是修饰语，收尾的「报道」既是动词也是名词，前四支都认不出主体是谁。
    #    修饰段用 ≤8 字且不得跨句读/不得含「此」（「据此研发…张一婷称」是承接副词，不是来源）。
    #    前置守卫须比 source_lead 更宽——「证据待其披露」里的「据」是「证据」的尾字
    #    （存量实测 1 处误报），故沿用 source_bare 那份含「证占票单」的守卫。
    source_lead_short = re.compile(
        r"(?<![依数根证占票单])(?:据|根据|援引|源自)(?!此)[^，。；：、“”\"《》（）()]{0,8}?"
        r"(?:报道|消息|通报|披露|通稿)"
    )
    source_bare = re.compile(r"(?<![依数根证占票单])(?:据|根据)\s*(?:报道|消息|通报|披露|介绍|外媒|港媒|台媒)\s*[，,：:，]?")

    # 五、无主体的匿名出处引导语：「史载」「据载」「史书载」。
    #    H15 写的是「匿名转述同样是来源」，但上面各支都要一个**来源主体**（机构/媒体名）
    #    才认得出，这类引导语没有主体可匹配，于是整套穿过校验——本轮实测：
    #    卡片正文写「史载大宴时殿前与廊下可坐三千人」，质检 0 错 0 警，回读全文才发现。
    #    判据取**词本身**而不是后面的内容：这几个词在正文里只有「交代出处」一种用法，
    #    不存在「概念自身的结构要点」这种豁免形态（对比「数据来源：」那种歧义词）。
    #    守卫 `(?![入体荷])`：`历史载入`、`典籍载体`、`史载荷载` 是构词连读，不是引导语。
    source_anon = re.compile(r"(?<![历文])(?:史载|史书载|史籍载|据载)(?![入体荷])")

    # 豁免：法条 / 党内法规 / 制度名称——「依据《中国共产党纪律处分条例》…」是处分决定的
    # 法定依据（事件自身程序要素），不是交代来源。命中即整行跳过来源检测。
    law_exempt = re.compile(
        r"《[^》]{2,60}?(?:条例|法|规定|办法|准则|意见|决定|通知|规则|章程|司法解释)》"
    )
    source_act = re.compile(
        r"(?:通报|发文)\s*称"
        r"|(?:官方)?发布(?:渠道|平台)"
        r"|(?:通报|发布)(?:来源|渠道)"
        r"|消息来源\s*[：:]"
        # 载体词里裸「渠道」不算：`通过外交渠道向相关国家驻华使馆通报` 是事件动作，
        # 不是交代来源（存量实测 1 处误报）。只有「官方/发布/通报渠道」才是来源语义。
        r"|(?:通过|由|经)[^，。；]{0,25}(?:网站|官网|公众号|平台|官方渠道|发布渠道|通报渠道)"
        r"[^，。；]{0,10}(?:发布|刊发|刊出|通报)"
        r"|(?:由|经|系由)[^，。；]{0,30}(?:纪委监委|纪检(?:监察)?组|监委|网站|官网|公众号)"
        r"[^，。；]{0,10}(?:发布|刊发|刊出|通报|披露)"
        r"|(?:原文|参考|资料|新闻|引用|来源)\s*(?:链接|地址|网址)\s*[：:]"
        # 前置边界：`旋转自由度` 里的「转自」是构词（「旋转」+「自由度」），不是转载标记。
        # 没有这个边界，「允许旋转自由度」会被判成来源并逼人删掉一个物理术语（存量实测 1 处）。
        r"|(?:(?<=[，。；：、\s（(])|^)(?:转自|转载自|引自)\s*\S"
        # 「机构主体 +（日期）+ 发布/刊发/通报」直接作主语的独立句式。旧版只认
        # 「通过/由/经 + 机构 + 发布」的介词引导式，凡机构名直接作主语即漏检
        # （「中央纪委国家监委网站 9 月 18 日发布消息」「某网站 9 月 18 日发布新规」）。
        # 两支口径均要求主体落到**来源载体特征词**上，以免误伤事件内容：
        #   - 支一（带日期）：日期是来源署时特征，主体只需是来源主体（含媒体名）；
        #   - 支二（无日期）：单独一个「X 发布 Y」太像事件本身（「该公司发布新品」），
        #     故主体必须带**载体后缀**（网站/官网/公众号/报社/通讯社/新闻社/新闻网），
        #     且动作词后须紧跟载体化宾语（消息/通报/通稿/公告/通知/报道）。
        #     「新闻报道中…」这类论述因主体是裸「新闻」+「报道」连读，不落载体后缀，放行。
        #     主体用 source_org_nobook：书名号里是文书名时不进这一支（见上方注释）。
        r"|(?:" + source_org_nobook + r"|" + _org_bare + r")"
        r"\s*" + _date_part + r"\s*"
        r"(?:发布|刊发|刊出|通报|披露|公布|发文)"
        r"|(?:" + _org_carrier + r")\s*"
        r"(?:发布|刊发|刊出|通报|披露|公布)\s*(?:消息|通报|通稿|公告|通知|报道)"
    )
    # 机构名直接作主语 + 报道/消息/通报 + 称/指出/披露：如「新华社报道称…」
    # （无「据/根据」引导的变体，source_lead / source_bare 覆盖不到，单列本项）
    source_subj = re.compile(
        r"(?:" + source_org + r")\s*"
        r"(?:报道|消息|通报|通稿|披露)"
        r"\s*(?:称|指出|提到|显示|披露|介绍|发布)?"
    )
    # 文献主语式：把「论文 / 文章 / 文献 / 研究报告 / 该研究」当作方法的执行者，
    # 与「据某媒体报道」同属交代来源，只是没写引导词，旧版整套漏检。
    # 例：`论文用抛物随机量子化构造测度`、`文章提出…`、`该研究证明…`。
    # 守卫：主语必须在句首或分句首，避免 `这篇论文研究的是…` 作为被讨论对象时被误判。
    source_agent = re.compile(
        r"(?<![\u4e00-\u9fff])"
        r"(?:(?:该|这|本|此)(?:篇|项)?)?"
        r"(?:论文|文章|文献|本文|研究报告|研究|作者团队|研究团队)"
        r"\s*(?:采用|使用|用|提出|证明|构造|建立|给出|发现|认为|指出|研究|报道|称"
        r"|补出|推出|得到|回答|解决)"
    )
    # 日期 + 载体：`某机构 + 年月日 + 的论文 + 谓语`——主语被「日期 + 的论文」
    # 拆成了定语，source_agent 的「论文 + 谓语」接不上（中间隔着日期）。日期加载体名
    # 是署名形态而不是事件时间：事件只说「某日发布」，不会把自己的载体写成主语。
    # 故只认「日期 + 的 + 论文/预印本/报告/文章」，不认单独的日期。
    source_attrib_date = re.compile(
        r"20\d{2}\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?\s*的\s*"
        r"(?:论文|预印本|手稿|报告|研究文章|文章)"
    )
    source_label = re.compile(
        r"^\s*(?:[-*~\u2022]\s*)?(?:\d{1,2}[.、)]\s*)?"
        r"(?:来源|报道|通报|发布|消息|出处|链接|作者|机构|参考|资料)"
        r"(?:主体|方|来源|渠道|机构|部门|单位|信息|时间)?\s*[：:]"
    )
    # 行内裸标签（不带「链接/地址/网址」后缀）：歧义，只 WARN。
    # 「数据来源：Contracts Finder…」是交代出处（该删），但「工业来源：制浆造纸副产物」
    # 「模型来源：由 exporter.py 转换」「典型温度参考：宇宙微波背景辐射约 2.7 K」
    # 「盘点四类来源：Ollama manifest…」是概念自身的结构要点（删了就是删内容）。
    # 词表分不开这两种，故此前一律判 ERR 会逼人删内容——存量实测 34 处误报。
    bare_label = re.compile(r"(?:原文|参考|资料|新闻|引用|来源|出处)\s*(?:链接|地址|网址)?\s*[：:]")

    for i, ln in enumerate(lines[2:], start=3):  # 正文从第 3 行起（跳过标签段与概念名）
        s = ln.strip()
        if not s:
            continue
        # URL 不参与来源判定（链接本身另有 4) 的 WARN），但**不得因此整行放过**：
        # 「来源: https://…」「参考链接：https://…」去掉 URL 后仍是一条来源行。
        # 旧实现是 `"http" in s → skip`，于是带链接的来源行在「来源行 ERR」与
        # 「Markdown 链接 WARN」之间同时漏网（存量卡实测）。
        s = URL_IN_LINE.sub(" ", s).strip()
        if not s:
            continue
        hit = None
        for probe in (source_lead, source_bare, source_subj, source_act,
                      source_media, source_lead_short, source_anon, source_agent,
                      source_attrib_date):
            m = probe.search(s)
            if not m:
                continue
            cand = m.group(0).strip()
            # 法规豁免：命中的引导语实际引导的是法条名（「据《中国共产党纪律处分条例》」），
            # 属处分决定的法定依据，不是交代来源；以及「依据《…》」式行整体跳过。
            tail_after_lead = re.sub(r"^(?:据|根据|援引|源自|转自|转载自|引自)\s*", "", cand)
            if law_exempt.fullmatch(tail_after_lead):
                continue
            hit = cand
            break
        if hit is None:
            m = source_label.match(s)
            if m:
                hit = m.group(0).strip()
        if hit:
            err(f"第 {i} 行含事件来源信息「{hit}」——卡片只陈述事件与概念本身，不署来源"
                f"（H15/H16：事件自身的报道方 / 通报方 / 发布方，与截图、讲义等材料载体同等对待，"
                f"一律不得写入正文，无豁免位置）。请删除该来源表述，事件内容本身保留；"
                f"来源性要点整条删除，禁止改写成句子形式并入正文变相保留")
        else:
            bl = bare_label.search(s)
            if bl and not source_label.match(s):
                warn(f"第 {i} 行含行内「{bl.group(0).strip()}」——前面那个词是内容还是来源标注须人读："
                     f"交代出处（数据来源 / 参考链接 / 资料来源）按 H15 删除；"
                     f"概念自身的结构（工业来源 / 模型来源 / 典型温度参考）保留，不要为过检删掉。"
                     f"若确属结构标签，改写成带对象的标签（「起点是换掉刘海」），不要换成"
                     f"「最早的样子」这类空泛承接词——空标签见本组第 8) 项，同样会提示")

    # 分数区间开闭检查：`s 取 3/4 到 1` 这类写法会丢失端点开闭，
    # 把来源里的「大于 3/4 且不大于 1」读成含 3/4 的闭区间。
    # 只在同时出现分数与范围类词时判，避免误伤年份、价格等普通区间。
    range_frac = re.compile(
        r"(?:取|从)\s*[^，。；：]{0,10}?\d+\s*/\s*\d+\s*到\s*\d+"
    )
    range_words = re.compile(r"指数|范围|区间|参数|阈值|端点")
    for i, ln in enumerate(lines[2:], start=3):
        s = ln.strip()
        if not s:
            continue
        m = range_frac.search(s)
        if m and range_words.search(s):
            err(f"第 {i} 行用「{m.group(0).strip()}」写分数区间——端点开闭丢失。"
                f"必须按原文写成「大于 X 且不大于 Y」（或对应的开闭组合），"
                f"不得用「X 到 Y」概括；原文只给出定性范围时不得自行补端点（H13）")

    # 概念名称行（第 2 行）同样禁来源：捕获「XXX（江苏“风腐一体”通报）」
    # 「XXX（中央纪委国家监委通报）」这类把通报方写进概念名的形态（H16）。
    # 概念名行号由 concept_name_index 统一给出（兼容本地草稿无空行与云端回读有空格行两种形态）。
    name_idx = concept_name_index(lines)
    if name_idx is not None:
        name_line = lines[name_idx].strip()
        # 概念名位上是空行或「要点：」这类条目名 → 整卡没有概念名。
        # 这类卡此前一路过检：`concept_name_index` 给出行号，各条判据只读内容不判「像不像名字」，
        # 于是「第二行是 要点：」的卡在库里存了半年（存量实测 2 张，已补名）。
        # 正面定义：概念名是名词短语，不会以冒号结尾，也不会是空串。
        if not name_line or name_line.rstrip().endswith(("：", ":")):
            err(f"第 {name_idx + 1} 行不是概念名（是空行 / 条目名 / 以冒号结尾的引导语）——"
                f"概念名要写概括主题的名词短语，删掉「要点：」这类小标题并按概念命名（H14）")
        nm = source_lead.search(name_line) or source_bare.search(name_line)
        if not nm:
            for grp in BRACKET_RE.findall(name_line):
                inner = grp.strip("（）()").strip()
                if not inner:
                    continue
                # 括号内是来源主体（中央纪委国家监委 / 济南纪委监委 …）。
                # 命中串必须自带机构/媒体/通报特征，否则引号里随便一段话都会被当成来源——
                # 存量实测 3 处误报：`（"十四五"成效与"十五五"思路）`、`（谷歌称"表现得当"）`、
                # `（腾讯研究院《AI破晓》研究）` 都被判成「概念名含来源」，逼人删掉概念说明。
                mm = re.search(source_org, inner)
                if mm and re.search(
                        r"(?:纪委监委|纪监|监委|网站|官网|公众号|视频号|订阅号|报社|通讯社|新闻社"
                        r"|日报|时报|周报|晚报|新闻网|新闻|通报|报道|消息|披露|公布|发布)", mm.group(0)):
                    nm = mm
                    break
                # 括号内以来源类词结尾（广西通报 / 江苏“风腐一体”通报 / 媒体披露 …）
                # 概念名括号只应写概念补充说明，出现这类词即视为标注通报方/来源。
                if re.search(r"(?:通报|报道|消息|披露|公布|发布|来源)$", inner):
                    nm = re.match(r".*", inner)
                    break
        if nm:
            err(f"第 {name_idx + 1} 行概念名称含来源/通报方「{nm.group(0).strip()}」——"
                f"概念名只写概念或事件本身，禁止在括号或任何位置标注报道方 / 通报方（H16）。"
                f"请删除括号内来源后只留概念名")


# 括号署名与时效快照（5.11 / 5.12）。
# 真实漏检：一张长卡通篇带「（2026-09 新智元）」「（SemiAnalysis测算）」「社区工具 NerfTrack 估算」
# 「知乎用户 … 复编译通过」，质检 0 错——5.6 只认载体词，5.8 只认带机构后缀或已知媒体清单的
# 来源主体，「括号里一个日期加一个短名」两头都不落。另一类是同源的「过期信息」：把发布当月的
# 状态写成常态（「当前版本拒绝…」「计划今年年底…」），读者无法判断这句话哪年成立。
_MEDIA_NAME = re.compile(
    r"(?:新智元|机器之心|智东西|雷峰网|虎嗅|钛媒体|量子位|InfoQ|少数派|差评|爱范儿|"
    r"SemiAnalysis|TestingCatalog|Hacker\s*News|Reddit|Twitter|推特|雪球|掘金)"
)
# 「量子位」「知乎」在别处有实义（超导量子位、知乎专栏），裸词不判；只判括号内与
# 「用户 / 网友 / 专栏」这类明确指人的形态。
_MEDIA_PERSON = re.compile(
    r"(?:量子位|知乎|微博|Reddit|Hacker\s*News)\s*(?:用户|网友|答主|博主|专栏|帖子)"
)
# 括号内以日期起头：一个年月加一个短名，后面还跟着「某机构 发布」也算署名（两处都判）。
_DATE_PREFIX = re.compile(
    r"^\s*20\d{2}\s*[-–—./年]\s*(?:\d{1,2}\s*月?)?\s*"
    r"(?:[-–—./]?\s*\d{1,2}\s*日?)?\s*[，,\s]*"
)
# 日期后面跟着的若是动作 / 版本描述，那是内容里的时点，不是署名。
# 日期后面跟着任职动作（「某年任」「某年卸任」）说的是任期时点，
# 不是「日期 + 名称」署名——职务卡的在任记录原样写任期，不能逼人改成别的写法。
# 单字「任」加负向断言：后面紧跟汉字（任正非…）就不是动作，仍按署名判。
_DATE_REMAINDER_OK = re.compile(
    r"^(?:发布|上线|推出|生效|实施|修订|改版|版|赛季|财年|起|至今|以来|之前|之后|前后"
    r"|出任|任职|当选|卸任|离任|调任|转任|接任|履新|不再担任|届满"
    r"|被查|在任|现任"
    r"|任(?![A-Za-z0-9\u4e00-\u9fff]))"
)
# 任期区间（`某年—某年，被查`）后接任职状态，属在任记录内容。
_DATE_RANGE_STATUS = re.compile(r"^20\d{2}.*[—–~至到-].*20\d{2}.*[，,]\s*(?:被查|在任|现任)\s*$")
_ATTRIB_TAIL = re.compile(r"(?:测算|估算|统计|分析|披露|挖出|整理|盘点|实测)$")


def _check_bracket_signature(lines: list[str]) -> None:
    """5.11) 括号署名（ERR）：括号里写谁报道、谁测算、谁实测，一律不写。

    H15 判据不变，此处只补形态：来源主体的形态不止「某社 / 某网站 / 某公众号」，
    还有「日期 + 媒体名」「机构名 + 测算」这两种括号署名，旧正则全放行。
    """
    for i, ln in enumerate(lines[2:], start=3):
        if not ln.strip() or URL_IN_LINE.search(ln):
            continue
        bracket_hit = False
        for grp in BRACKET_RE.findall(ln):
            inner = grp.strip("（）()").strip()
            if not inner:
                continue
            hit = _MEDIA_NAME.search(inner)
            if hit:
                err(f"第 {i} 行括号内是媒体/机构署名「{grp.strip()}」——卡片只写概念与事实本身，"
                    f"不写在括号里标注谁报道、谁整理（H15）。删掉括号内的署名，只留时点或内容")
                bracket_hit = True
                continue
            if _MEDIA_PERSON.search(inner):
                err(f"第 {i} 行括号内是平台署名「{grp.strip()}」——不交代内容取自哪个平台/哪位用户，"
                    f"改写为「有独立复现」「社区实测」即可（H15）")
                bracket_hit = True
                continue
            # 年区间（`（2026—2030年）`）是内容里的时间跨度，不是署名。
            if re.search(r"20\d{2}\s*年?\s*[-–—~至到]\s*20\d{2}\s*年?", inner):
                continue
            # 任期区间后接「被查 / 在任」是职务卡在任记录，不是署名。
            if _DATE_RANGE_STATUS.match(inner):
                continue
            m = _DATE_PREFIX.match(inner)
            if m and m.end() < len(inner):
                rest = inner[m.end():].strip()
                _content_time = re.search(
                    r"(?:中报|年报|半年报|季报|财报|口径|上半年|下半年|全年"
                    r"|前三季度|亿元|毛利率|营收|净利|同比|环比|披露|爆款)", rest)
                if (rest and not _DATE_REMAINDER_OK.match(rest)
                        and not _content_time and len(rest) <= 14):
                    err(f"第 {i} 行括号内是「日期 + 名称」署名「{grp.strip()}」——"
                        f"只保留时点（年月），名称删掉（H15）")
                    bracket_hit = True
                    continue
            if _ATTRIB_TAIL.search(inner) and len(inner) <= 16 and not re.search(r"20\d{2}", inner):
                err(f"第 {i} 行括号内写测算 / 统计的执行者「{grp.strip()}」——"
                    f"改写为方法本身（如「按标准 API 价折算的测算」），不署执行机构（H15）")
                bracket_hit = True
                continue
        # 行内（非括号）的同类形态：媒体名 + 动作词、平台用户、首字母大写工具名 + 估算。
        # 一行只报一次：同一处署名常同时命中三条正则，报三遍会让人以为有三处问题。
        if bracket_hit:
            continue
        inline = (re.search(
            r"(?:新智元|机器之心|智东西|SemiAnalysis|TestingCatalog|Hacker\s*News)"
            r"\s*(?:测算|估算|统计|披露|挖出|整理|盘点|报道|发现)", ln)
            or _MEDIA_PERSON.search(ln)
            or re.search(r"(?<![A-Za-z])[A-Z][A-Za-z0-9]{2,}\s*(?:估算|测算|统计)", ln))
        if inline:
            err(f"第 {i} 行以「{inline.group(0)}」交代出处——卡片不写谁测算、谁披露、哪个平台"
                f"的用户复现（H15），只写方法与结论")


_REL_HARD = re.compile(
    r"(?:目前|当前|如今|现在)\s*(?:已|仍|尚|还)"
    r"|(?:目前|当前|如今|现在)(?:的)?(?:版本|政策|规定|排名|得分)"
    r"|最新(?:版本|数据|进展|消息)"
)
_REL_SOFT = re.compile(
    r"(?:今年|本年|本月|下月|上月|本季度|近期|近日|本周|上周|昨天|昨日|今天)"
)
# 否定态 / 计划态表述：写着「还没发布」，下个月就可能被推翻（H32）。
_STALE_PRED = re.compile(r"(?:尚未|未官宣|未发布|未上线|尚未推出|还没发布)")
# 时点前缀被当成保留旧状态的挡箭牌：括号里写个发布年月，后面照旧挂着旧排名。
# 补时点只解决「读者不知道哪年」，不解决「这条已经不是现状」——状态型事实只写最新值（H31）。
_STALE_KEEP = re.compile(
    r"(?:发布时|[当][时]|彼时)[^。；\n]{0,40}?(?:排名|分数|价格|额度|档位|仅剩|落后|持平)"
)
_YEAR_IN = re.compile(r"20\d{2}\s*年")
_SENT_SPLIT = re.compile(r"[。；;！!？?\n]")


def _check_relative_time(lines: list[str]) -> None:
    """5.12) 时效快照（ERR）：把某月状态写成常态的句子必须带绝对时点。

    卡片会被反复读到几年后。写「当前版本拒绝生成漏洞利用代码」，读者无从知道这是发布当月的
    状态还是今天的状态——这不是措辞问题，是把会过期的判断伪装成不会过期的事实。
    """
    # 整卡已经判错时不再叠加时效提示：门已经关上，再加一条措辞建议只是噪音。
    current_errs = _errors()
    if current_errs:
        return
    # 已判错的行同样跳过。
    flagged = {int(m.group(1)) for e in current_errs if (m := re.match(r"^第 (\d+) 行", e))}
    for i, ln in enumerate(lines[2:], start=3):
        if not ln.strip() or i in flagged:
            continue
        for sent in _SENT_SPLIT.split(ln):
            if not sent.strip():
                continue
            hm = _REL_HARD.search(sent)
            if hm and not _YEAR_IN.search(sent) and "截至" not in sent:
                err(f"第 {i} 行「{hm.group(0)}」把某时点的状态写成现状，且整句没有年份——"
                    f"补绝对时点（「截至 20XX 年 X 月」或「发布时」），否则这张卡过几个月就是错的")
                continue
            sm = _REL_SOFT.search(sent)
            if sm and not _YEAR_IN.search(sent) and "截至" not in sent and "发布时" not in sent:
                warn(f"第 {i} 行「{sm.group(0)}」是相对时间词，整句没有年份——"
                     f"读者过几个月无法判断它指哪一年，改写为绝对时点")
            km = _STALE_KEEP.search(sent)
            if km:
                warn(f"第 {i} 行用「{km.group(0)[:24]}」把旧状态留在正文——时点前缀只说明哪年的值，"
                     f"不说明它今天还成立；价格 / 排名 / 额度 / 档位这类状态型事实只写最新值，"
                     f"历史值并入「演进」并写明已被谁取代（H31）")
            pm = _STALE_PRED.search(sent)
            if pm and not _YEAR_IN.search(sent) and "截至" not in sent:
                warn(f"第 {i} 行「{pm.group(0)}」是否定态表述且没有时点——这种句子下个月就可能被推翻，"
                     f"补「截至 20XX 年 X 月」，覆写本卡时逐条核对它是否已经发生（H32）")


def _check_template_echo(content: str, lines: list[str]) -> None:
    """5.7) 模板前缀回显（ERR）：「结论先行」等 SKILL 条目名不得回显进正文。"""
    # 5.7) 模板前缀回显检测（ERR）
    # 「结论先行：」是 SKILL H14 的条目名（写给执行者的格式指令），被原样回显即成为卡片内容；
    # 占位/载体/来源行检测无法覆盖这类「模板指令词回显」，故单列本项。
    #
    # 两层规则（从严设计，防误伤）：
    #   a) 「结论先行」四字连写：正文任意位置出现即 ERR。该词组是 SKILL 条目名，知识内容
    #      几乎不可能合法使用（确需表达时写「结论先于」「先给结论」）。无位置/标点豁免。
    #   b) SKILL 点名的首段行首前缀「一句话核心结论：」「一句话结论：」：ERR。
    #      仅匹配行首（允许 -/*/• 列表标记与 1. 序号前缀）+ 紧跟冒号的形态。
    #      注意「核心结论：」不带「一句话」时**不判错**——它是既有合规卡常见的要点小标题
    #      （如 #AI/训练规划 卡「核心结论：Paul Graham 称…」），判错会误伤历史卡。
    echo_prefix_re = re.compile(
        r"^\s*(?:[-*~\u2022]\s*)?(?:\d{1,2}[.、)]\s*)?"
        r"(?:一句话核心结论|一句话结论)\s*[：:]"
    )
    if "结论先行" in content:
        for i, ln in enumerate(lines[1:], start=2):
            if "结论先行" in ln:
                err(f"第 {i} 行正文含「结论先行」——这是 SKILL H14 的条目名（写给执行者的指令），"
                    f"不是卡片内容；结论必须直接作为正文首段第一句，不加任何引导词。"
                    f"请删除该字面前缀再写云")
    for i, ln in enumerate(lines[1:], start=2):
        m = echo_prefix_re.match(ln.strip())
        if m:
            err(f"第 {i} 行正文以模板前缀「{m.group(0).strip()}」开头——模板指令不得回显进卡片，"
                f"结论直接写成正文第一句即可")


def _check_concept_slice(lines: list[str]) -> None:
    """5.8) 概念名切片限定（ERR/WARN）：概念名须标识对象本身；谓语动作只提示不阻断。"""
    # 5.8) 概念名不得带**切片限定**（H6b）
    # 签名（首行标签 + 第二行概念名）是幂等查重与闸门凭证的共同依据。
    # 概念名须标识**对象本身**，不得标识对象的某个**切片**——时间、版本、阶段号、
    # 代次、轮次、地域语种、事件动作都是同一类切片，判据不看单词本身，看**是否
    # 可剥离的限定结构**（切片能独立剥离，对象名不能）。
    #
    # 识别走 memo_util.slice_qualifiers（与存量取证脚本同源）：切片识别若有两套
    # 正则，改一侧会让另一侧静默失配，而失配只表现为「统计数字对不上」，很难察觉。
    # 概念名行号由 concept_name_index 统一给出（与 5.6 来源检测共用同一实现）。
    #
    # 谓语动作**只提示不阻断**：判据是 H6b 的要求（换个时点 / 版本还成立吗），
    # 靠「紧邻成分是类别词还是专名」区分，属专名识别，正则做不对。判不了就不判，
    # 只把可疑处报出来由人定——硬判会把误拦从术语挪到事件名上，挪不掉。
    cname_idx = concept_name_index(lines)
    if cname_idx is not None:
        # 概念名须是**名词短语**（H14），写成整句即失去签名作用：分句标点（逗号 / 句号 /
        # 分号 / 问叹号）只在成句时出现，名词短语里没有。实测存量卡有把整个定义句
        # 抄进概念名行的（「X 是研究…的分支，核心是用…」），切片与谓语检测都放过了。
        # 整行被书名号 / 引号包裹时，标点属**作品名本身**（《Repent, Harlequin! Said the
        # Ticktockman》）。判 ERR 会逼人改书名，故先认出这种包裹形态再判分句。
        _wrapped_title = re.fullmatch(
            r"《[^》]+》|「[^」]+」|“[^”]+”|\"[^\"]+\"", lines[cname_idx].strip())

        def _strip_balanced_math(text: str) -> str:
            """去掉成对括号内的内容，只保留括号外的文字。

            数学概念名里的逗号常是记号的一部分：`(δ,R)-消失条件` 的逗号在圆括号内，
            `H^{s,p} 内估计` 的逗号在花括号内。它们不是分句标点，按整句判 ERR 会逼人
            改掉学术名词（H6b 要求概念名取对象的稳定指称，不能为过检重命名）。
            只忽略**成对括号内部**的标点；括号外的逗号仍按分句处理。
            """
            pairs = (("(", ")"), ("（", "）"), ("{", "}"), ("[", "]"), ("【", "】"))
            prev = None
            while prev != text:
                prev = text
                for left, right in pairs:
                    text = re.sub(
                        re.escape(left) + r"[^" + re.escape(left + right) + r"]*" + re.escape(right),
                        "", text)
            return text

        _cname_for_punct = _strip_balanced_math(lines[cname_idx])
        clause_punct = [] if _wrapped_title else [
            p for p in "，。；！？,;" if p in _cname_for_punct]
        if clause_punct:
            err(f"第 {cname_idx + 1} 行概念名称含分句标点「{''.join(clause_punct)}」——"
                f"概念名是概括主题的名词短语，不是整句（H14）；整句放进概念名会让签名、"
                f"幂等查重与闸门凭证同时失去稳定指称。请把概念名改成名词短语，"
                f"原句移入正文首段")
        # 书名号整体包裹时，里面的年份/版本号属**作品名本身**（《智能世界 2035》），
        # 与标点同理：判 ERR 会逼人改书名。
        hits = [] if _wrapped_title else slice_qualifiers(lines[cname_idx].strip())
        if hits:
            # 切片与谓语处置相反：切片是**形态**问题（可剥离的限定结构），判 ERR；
            # 谓语是**语义**问题（说的是东西还是事），判 WARN 交人。
            hard = [(k, v) for k, v in hits if k != "谓语动作"]
            soft = [v for k, v in hits if k == "谓语动作"]
            if hard:
                detail = "、".join(f"{k}「{v}」" for k, v in hard)
                err(f"第 {cname_idx + 1} 行概念名称含切片限定（{detail}）——"
                    f"概念名须标识**对象本身**，不标识对象的某个切片。"
                    f"时间、版本、代次、批次、轮次、地域语种、事件动作都是同一类切片，"
                    f"不是特例。取该对象的稳定指称作概念名，切片信息写进正文要点（H6b）")
            if soft:
                detail = "、".join(f"「{v}」" for v in dict.fromkeys(soft))
                warn(f"第 {cname_idx + 1} 行概念名称含动词 {detail}——请按 H6b 的要求"
                     f"判它是对象名还是事件名，最省事的自查是：**换个时点 / 版本，"
                     f"这个名称还成立吗**。`睡眠呼吸暂停` 换个年份仍是同一病症名（对象），"
                     f"`塔塔父子上市` 只在那一刻成立（事件）。是事件就取对象名作概念名、"
                     f"动作移入正文；是术语则按 H13 不得为过检改写，不改。")


def _check_concept_roundup(lines: list[str]) -> None:
    """5.9) 概念名是清单 / 汇总口径（ERR）：一张卡只装一个对象（H7）。

    周报、速递、盘点这类材料的正文天然是多条目并列，整体写成一张卡就退化成清单：
    它回答不了「这是什么」，检索不到其中任何一个对象，日后再也无法合并——只能退场
    重来。此前一张「社区模型速递」就是这样落的卡，落完还想原地改写成其中一个模型，
    等于拿一张卡顶替另一个对象（H9）。
    判据只看**概念名**（`memo_util.roundup_hits`，与切片检测分开）：正文里出现多款
    产品属常态（对比、竞品、配套数据集），按条目数判会把合规卡整片误拦，误拦比漏检
    更危险（SKILL 附录「概念名的机械检查」）。
    """
    cname_idx = concept_name_index(lines)
    if cname_idx is None:
        return
    hits = roundup_hits(lines[cname_idx].strip())
    if not hits:
        return
    detail = "、".join(f"{k}「{v}」" for k, v in hits)
    err(f"第 {cname_idx + 1} 行概念名是清单 / 汇总口径（{detail}）——"
        f"这类材料的主体是「一批对象」，不是某一个对象，写成一张卡就成了汇编卡（H7）。"
        f"按 H6c 把文中有名字的对象逐个列出、各自建卡，汇总卡不建；"
        f"概念名取其中某个对象的稳定指称")


def _check_abstract_dep(lines: list[str]) -> None:
    """6) 预印本摘要依赖（WARN）：以摘要为唯一依据的措辞，提示回查是否漏抓正文。"""
    # 6) 预印本摘要依赖（WARN 提示，不阻塞写云）
    # 预印本卡须基于正文写作（SKILL 流程第 1 步「预印本正文优先」）：只抓 arXiv /abs/ 之类摘要页，
    # 要点会停留在摘要泛述。此处仅在正文出现"以摘要为唯一依据"的措辞时提示，回查是否漏抓正文；
    # 正文级陈述不会命中，故不阻塞写卡。
    abstract_dep = re.compile(
        r"(?:据|根据|依据|按|援引)\s*摘\s*要"
        r"|摘\s*要\s*(?:称|显示|指出|提到|中|里|仅|只|如下|表明|介绍)"
    )
    for i, ln in enumerate(lines[1:], start=2):
        s = ln.strip()
        if not s:
            continue
        hit = abstract_dep.search(s)
        if hit:
            warn(f"第 {i} 行出现以摘要为唯一依据的表述「{hit.group(0)}」——预印本卡须基于正文写作"
                 f"（见 SKILL 流程第 1 步「预印本正文优先」），请回查是否漏抓 /html/ 或 PDF 正文；"
                 f"若该句确为正文级陈述可忽略")


def _check_deixis(lines: list[str]) -> None:
    """7) 材料指示词（WARN）：本文 / 文中 / 作者指出 这类措辞让卡片脱离材料后无处可指。"""
    # 7) 材料指示词（WARN 提示，不阻塞写云）
    # 「本文主定理如下」「文中指出」「作者自陈的边界」这类措辞把「哪一篇 / 谁说的」当成信息，
    # 而卡片脱离材料后没有「本篇」可指——违反 H15（不署来源、不署作者）。上一张卡就是
    # 人工通读才发现的，脚本此前完全静默，故补提示。
    # 为什么不升 ERR（与 6) 摘要依赖同级）：
    #   ① 同属「交代取材方式」这一类的措辞，同类须同待遇，不能一项提示一项硬拦；
    #   ② 判据落在「措辞形态」而非「语义指向」：「原文与译文逐句对照」里的「原文」是
    #      讨论对象本身（翻译类卡片），机器分不出它是指材料还是指文本，硬拦要误伤。
    # 因此只提示，由写卡人一眼判掉。作者一侧收紧为「作者 + 言说动词」：
    # 裸「作者」是合法概念（作者身份、共同作者），只有把「谁说的」当依据才是违规。
    deixis = re.compile(
        r"本文|文中|该文|原文|本篇|这篇|该篇"
        r"|作者\s*(?:指出|认为|表示|提出|写道|坦言|强调|声称|自陈|介绍|总结)"
    )
    for i, ln in enumerate(lines[1:], start=2):
        s = ln.strip()
        if not s:
            continue
        hit = deixis.search(s)
        if hit:
            warn(f"第 {i} 行出现材料指示词「{hit.group(0)}」——卡片离开原文后没有「本篇」可指，"
                 f"「谁说的」也不构成信息（H15）。请改写成陈述本身（「定理给出…」「边界是…」）；"
                 f"若这里说的是文本对照关系（原文与译文）可忽略")


def _check_bullet_label(lines: list[str]) -> None:
    """8) 要点标签不含对象（WARN）：剥掉承接词后不剩对象的空标签提示。"""
    # 8) 要点标签不含对象（WARN 提示，不阻塞写云）——对应 H14「要点标签」。
    # 由来（实测）：一张卡为躲开 5.8) 的行内「来源：」提示，把标签从「手机上的来源」
    # 改成「最早的样子」——检查过了，标签却不含任何对象，读者看不出这条要点讲什么。
    # 这说明该管的不是某些词，而是「标签里没有对象」这个缺陷本身。
    # 判据是**剥掉承接词后还剩什么**，不设禁用词表：
    #   「最早的样子」→ 剥「样子」「的」「最早」→ 空 → 提示；
    #   「市场现状」→ 剥「现状」→ 「市场」→ 仍有对象 → 不提示。
    # 只提示不阻断：机器判得出「空」，判不出「好不好」；标签该长什么样由写卡人定。
    _label_tail = ("样子", "模样", "情况", "现状", "说明", "描述", "信息", "内容",
                   "部分", "方面", "介绍", "概述", "简介", "概览", "备注", "补充",
                   "其他", "其它", "详情", "细节", "特点", "背景")
    _label_head = ("最早", "最初", "起初", "一开始", "原来", "本来", "后来", "之后",
                   "如今", "现在", "目前", "此前", "这次", "本次", "主要")
    bullet_label = re.compile(
        r"^\s*(?:[-*~\u2022]|\d{1,2}[.、)])\s+(?P<label>[^：:]{1,12})[：:]")
    for i, ln in enumerate(lines[2:], start=3):
        s = ln.strip()
        if not s or "http" in s:
            continue
        m = bullet_label.match(s)
        if not m:
            continue
        raw = m.group("label").strip()
        if not raw:
            continue
        rest = raw
        changed = True
        while changed and rest:
            changed = False
            for t in _label_tail:
                if rest.endswith(t):
                    rest = rest[:-len(t)]
                    changed = True
                    break
            for h in _label_head:
                if rest.startswith(h):
                    rest = rest[len(h):]
                    changed = True
                    break
            # 「的」只在剥完仍留得下两个字时才剥：否则「目的」「标的」这类真名词会被
            # 削成独字并误判成空标签（实测回归用例「目的：把每次变更历史载入…」）。
            if rest.endswith("的") and len(rest) > 2:
                rest = rest[:-1]
                changed = True
        if len(rest.strip()) < 2:
            warn(f"第 {i} 行要点标签「{raw}」剥掉承接词后不剩对象——标签要让人不看正文就知道"
                 f"这条讲什么（H14）。这类空标签多半是为绕开某条提示而临时换上的："
                 f"改法是把标签写成能独立说明内容的名词短语（「起点是换掉刘海」「光路」"
                 f"「为什么消失」），而不是换一个同样空泛的词。用词不设禁用清单，写清是什么即可")


def _check_case_detail(lines: list[str]) -> None:
    """9) 概念卡不搬个案情节、不排法规清单（H12a）。

    由来：案例、处分决定一类的材料，最省事的写法是整段搬进卡面——违纪行为逐条列、
    配套处理与涉案财物去向照抄、出处法规排成一串。读者从那一段里学不到概念本身，
    只学到这一个案子怎么走的。

    本条只判两件机器判得出的事：
      ③ 正文用「依据：」罗列 ≥2 部法规名 → ERR，出处由检索留痕承担；
      ④ 正文把个案情节（配套处理、涉案财物去向、审批流程）搬成通用规则 → ERR。
    人名、头衔、品牌名一律不是本条的判据，写卡也不做任何脱敏。
    """
    body = "\n".join(ln for ln in lines if ln.strip())
    # ③ 法规名罗列：概念卡的正文写制度内容，不把出处法规排成清单
    laws = sorted(set(re.findall(r"《[^》]{2,40}》", body)))
    if re.search(r"依据[:：]", body) and len(laws) >= 2:
        err(f"正文用「依据：」罗列了 {len(laws)} 部法规名称（{'、'.join(laws[:3])}）——"
            f"概念卡的正文写的是这个概念本身的制度内容（定义、位置、后果、边界），"
            f"不是出处清单：出处由检索留痕（search_url / in_body）承担，正文不排法规名；"
            f"确有必要引用一条时只引那一条，且要写出它规定了什么，不堆名字")
    # ④ 个案情节搬成通用规则：处分之外的配套处理、涉案财物去向、具体审批流程
    case_bits = re.findall(
        r"构成严重职务违法并涉嫌犯罪|所涉财物一并移送|收缴违纪违法所得|取消其退休待遇|"
        r"纪委监委立案审查调查|纪委常委会会议研究并报同级党委批准", body)
    if len(case_bits) >= 2:
        err(f"正文把个案情节当概念的通用规则写（命中「{'、'.join(case_bits[:3])}」）——"
            f"处分决定里的配套处理、涉案财物去向、具体审批流程属于该案怎么走，"
            f"不是这个概念的构成；概念卡只写制度层内容（种类与序列、法定后果、审慎要求、边界），"
            f"个案情节一条都不搬")


def check(content: str | None) -> None:
    """单卡静态自检入口：只做编排——按编号顺序调用各项检查。

    顺序即报告顺序：各项直接向 ERR / WARN 追加，调用次序决定使用者看到的条目
    次序（「内容坏了」先于「格式对不对」）。新增检查项在此登记调用，判据本体
    与编号注释一起写在对应的 _check_* 函数里。
    """
    if not content or not content.strip():
        err("正文为空，无法写入")
        return
    # CRLF / CR 归一化：不归一化时 \r 会留在行尾，影响行首行尾判定
    content = content.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    lines = content.split("\n")

    _check_truncation(content)            # 0) 截断占位符
    _check_tool_echo(content)             # 0b) 工具回包混入
    _check_tag_line(lines)                # 1) 首行标签段
    _check_tag_gap(lines)                  # 1b) 标签段后多空行
    _check_concept_layout(lines)          # 2) 概念名结构
    _check_heading_block(lines)           # 2b) 缺「要点：」引导行
    _check_bullet_break(lines)            # 2c) 要点未换行（粘成一行的长句）
    _check_body_length(content, lines)    # 3) 正文与字数上限
    _check_markup(lines)                  # 4) Markdown / HTML 残留
    _check_inline_hash(lines)             # 4.5) 正文脏标签
    _check_placeholders(content)          # 5) 占位词
    _check_status_line(lines)             # 5.5) 旧格式状态行
    _check_ascii_subscript(lines)         # 5.13) ASCII 下标（云端转义）
    _check_carrier(lines)                 # 5.6) 载体元信息
    _check_quiz_context(content)          # 5.14) 题库 / 试卷语境
    _check_under_investigation_name(lines)  # 5.15) 被查干部以姓名为卡名
    _check_post_card_mark(lines)          # 5.16) 职务卡未标被查
    _check_post_card_case_detail(lines)   # 5.17) 职务卡写入被查人员案情 / 履历
    _check_post_card_roster_years(lines)  # 5.18) 职务卡在任记录缺任期
    _check_event_source(lines)            # 5.8) 事件来源信息
    _check_bracket_signature(lines)       # 5.11) 括号署名
    _check_template_echo(content, lines)  # 5.7) 模板前缀回显
    _check_concept_slice(lines)           # 5.8) 概念名切片限定
    _check_concept_roundup(lines)         # 5.9) 清单 / 汇总口径的概念名
    _check_relative_time(lines)           # 5.12) 时效快照
    _check_abstract_dep(lines)            # 6) 摘要依赖
    _check_deixis(lines)                  # 7) 材料指示词
    _check_bullet_label(lines)            # 8) 空要点标签
    _check_case_detail(lines)             # 9) 概念卡不搬个案情节、不排法规清单（H12a）


def _signature_of(content: str) -> dict[str, str] | None:
    """签名（委托 memo_util.memo_signature，返回 dict，与 sop_gate 同源）。"""
    return memo_signature(content)


def _no_gate_authorized(content: str) -> bool:
    """凭证里是否带 sop_gate.py --allow-no-gate 的降级授权标记。

    授权与凭证同源（同签名、同正文指纹），因此不可被"另写一份凭证"绕过；
    凭证缺失/损坏时返回 False，走正常闸门校验路径（并报缺凭证）。
    """
    sig = _signature_of(content)
    if not sig:
        return False
    gate_path = GATE_DIR / f"{signature_key(sig)}.json"
    if not gate_path.exists():
        return False
    try:
        gate = json.loads(gate_path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError:
        return False
    if gate.get("no_gate_authorized") is not True:
        return False
    # 授权必须锚在同一份正文上，防止"给 A 卡授权的凭证"拿来给 B 卡降级
    return gate.get("body_hash") == body_hash(content)


def check_gate(content: str) -> None:
    """流程闸门校验：凭证是否真的覆盖了②验证与④标签核对，且与当前卡一致。

    这是"漏做 SOP 步骤"事故（卡写对了但流程没走）的机械兜底——
    此前 validate_memo.py 只查文本格式，对"步骤没做"完全无感。
    凭证由 scripts/sop_gate.py 生成，落在 .sop_gate/<sig_key>.json。
    无凭证 / 凭证过期 / 签名不匹配 / 术语验证缺失 / 标签核对缺失，一律判 ERR 阻断写云。

    ⑤查重与⑧复盘的现查结果同样落进凭证，但**这里只核对它们随凭证存在**：
    命中候选是否同一事件属语义判断，机器不据此放行或阻断（边界写进 human_judgment）。
    """
    sig = _signature_of(content)
    if not sig:
        # 不得静默 return：签名取不到时凭证文件名无从计算，若放行即等于
        # 「结构不合规」顺便豁免了整套 SOP 闸门，形成静默绕过路径。
        err("卡片签名取不到（首行须为标签段、第二行须为不以 # 开头的概念名称），"
            "无法核对 SOP 流程闸门凭证——请先修正卡片结构")
        return
    sig_key = signature_key(sig)
    gate_path = GATE_DIR / f"{sig_key}.json"
    if not gate_path.exists():
        err(f"缺少 SOP 流程闸门凭证（{GATE_DIR.name}/{sig_key}.json）——"
            f"说明第 ②验证 / ④标签树核对 / ⑤查重两路 / ⑧复盘三路 至少一步没跑。"
            f"先执行 scripts/sop_gate.py 再写云（见 SKILL「流程」各阻塞项）")
        return
    try:
        gate = json.loads(gate_path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as e:
        err(f"SOP 闸门凭证非法 JSON（{gate_path.name}）：{e}")
        return
    if gate.get("signature") is not None:
        gs = gate["signature"]
        if (gs.get("tagline"), gs.get("concept")) != (sig["tagline"], sig["concept"]):
            err(f"SOP 闸门凭证签名与当前卡片不符（凭证针对「{gs.get('concept')}」，"
                f"当前卡是「{sig['concept']}」）——凭证被复用或卡已改动，须重跑 sop_gate.py")
    # 正文指纹：杜绝"先跑闸门、后改正文"绕过（签名只锚卡片标识，锚不住正文改动）
    if gate.get("body_hash"):
        if gate["body_hash"] != body_hash(content):
            err("SOP 闸门凭证的正文指纹与当前卡片不符——闸门跑完后正文又被改过，"
                "须重跑 scripts/sop_gate.py 再写云")
    else:
        err("SOP 闸门凭证缺少正文指纹（body_hash）——凭证格式过旧，须重跑 sop_gate.py")
    # 过期：**取不到过期时间不等于永不过期**。此前只判 `isinstance(exp, int) and exp < now`，
    # 于是把 expires_at 删掉（或写成字符串）就得到一份永不失效的凭证——与 body_hash
    # 缺字段即阻断的处置不对称，实际开出一条绕过 6 小时时效的路径。凭证是我们自己生成的
    # 产物（sop_gate 必写该字段），缺字段只可能是旧格式或被改过，一律按「须重跑」处理。
    exp = gate.get("expires_at")
    if exp is None:
        err("SOP 闸门凭证缺少过期时间（expires_at）——凭证格式过旧，无法确认现查时效，"
            "须重跑 scripts/sop_gate.py")
    elif not isinstance(exp, int) or isinstance(exp, bool):
        err(f"SOP 闸门凭证的过期时间不是整数时间戳（expires_at={exp!r}）——"
            f"凭证被改过，须重跑 scripts/sop_gate.py")
    elif exp < int(time.time()):
        err("SOP 闸门凭证已过期——须重新执行 scripts/sop_gate.py 现查")
    web = gate.get("web") or {}
    if not web.get("web_skipped") and not web.get("searched"):
        err("SOP 闸门凭证显示第 ② 步验证（网络搜索）未执行——术语卡必须现查后再写云")
    # ④ 标签存在性核对的留痕。缺这一段的凭证只可能是旧版本产物或被改过：
    # 没有它，「标签在树里」与「标签根本不存在、本卡要新建簇」在凭证里长得
    # 一模一样，而后者恰恰是错字/近义簇的入口。
    if gate.get("tag_check") is None:
        err("SOP 闸门凭证缺少第 ④ 步标签核对（tag_check）——凭证格式过旧或被改过，"
            "须重跑 scripts/sop_gate.py 再写云")


def _content_from_json(obj: object) -> str:
    """从 JSON 对象抽取 content，兼容 flomo_client 请求体与 JSON-RPC 信封。"""
    if not isinstance(obj, dict):
        return ""
    if isinstance(obj.get("content"), str):
        return obj["content"]
    args = (obj.get("params") or {}).get("arguments")
    if isinstance(args, dict) and isinstance(args.get("content"), str):
        return args["content"]
    args = obj.get("arguments")
    if isinstance(args, dict) and isinstance(args.get("content"), str):
        return args["content"]
    return ""


def read_text(path: str) -> str:
    """读文件；utf-8-sig 去 BOM。若是 JSON（以 { 开头）则尝试抽取 content。

    注意：validate 与 flomo_client.py 必须共用同一份请求体文件——flomo_client.py
    以 `--file xx.json` 直接发送文件内容为 arguments，故此处必须优先识别顶层 content，
    否则会出现「校验通过的是空串、发送的是正文」或反之的错位。
    """
    raw = Path(path).read_text(encoding="utf-8-sig")
    if raw.lstrip().startswith("{"):
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            return raw
        c = _content_from_json(obj)
        if c:
            return c
    return raw


def load_content(argv: list[str]) -> str:
    """从参数列表取卡片正文。

    兼容两种入参：`main()` 传的是已剥掉脚本名的参数（`["--file", p]`），
    回归测试传的是完整 `sys.argv`（`["validate_memo.py", "--file", p]`）。

    判据曾用「首元素是否存在的文件路径」，但该判据在 CWD 恰为 `scripts/`
    时会失效——`Path("validate_memo.py").exists()` 为真，脚本名被当成输入文件，
    于是把整个脚本源码读成了卡片正文（回归测试从 `scripts/` 目录运行时必现）。
    改为按**脚本名后缀**判定：首元素不以 `-` 开头且以 `.py` 结尾即为脚本名。
    """
    if not argv:
        raise IndexError("缺少输入路径")
    if not argv[0].startswith("-") and argv[0].endswith(".py"):
        argv = argv[1:]
    if not argv:
        raise IndexError("缺少输入路径")
    arg = argv[0]
    if arg in ("--create", "--file", "--content"):
        if len(argv) < 2:
            raise IndexError(f"{arg} 需要一个参数（文件路径或正文内容）")
        return read_text(argv[1]) if arg != "--content" else argv[1]
    return read_text(arg)


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        return 2
    # ERR/WARN 是模块级列表：主流程入口统一清空，避免同进程多次调用时
    # 上一轮的判错污染本轮退出码（测试里连着调 main() 会踩到）。
    ERR.clear()
    WARN.clear()
    argv = sys.argv[1:]
    no_gate = False
    if "--no-gate" in argv:
        no_gate = True
        argv = [a for a in argv if a != "--no-gate"]
    try:
        content = load_content(argv)
    except (IndexError, FileNotFoundError, json.JSONDecodeError) as e:
        sys.stderr.write(f"读取输入失败：{e}\n")
        return 2
    check(content)
    # 流程闸门降级（--no-gate）不再是无条件开关：须凭证里带 sop_gate.py --allow-no-gate 的
    # 授权标记才生效，否则照常判 ERR。避免"谁加个参数谁就绕过整套 SOP"。
    if no_gate and _no_gate_authorized(content):
        _gate_err, _gate_warn = ERR[:], WARN[:]
        ERR.clear()
        WARN.clear()
        check_gate(content)
        for m in ERR:
            warn(f"（闸门·未阻断）{m}")
        ERR[:] = _gate_err
        WARN[:] = _gate_warn + WARN
    else:
        if no_gate:
            err("使用了 --no-gate 但该项降级未经授权——凭证中缺少 sop_gate.py "
                "--allow-no-gate 的授权标记。降级仅限批量处理历史卡，且须由 sop_gate.py "
                "携理由生成凭证；常规写卡请直接跑 sop_gate.py 走完整闸门")
        check_gate(content)
    # 去重：同一问题可能被多条规则命中，重复提示无信息增量（dict 保序）
    for m in dict.fromkeys(ERR):
        print("ERR :", m)
    for m in dict.fromkeys(WARN):
        print("WARN:", m)
    print(f"结果：{len(ERR)} 错 / {len(WARN)} 警，合计 {len(ERR) + len(WARN)} 条提示")
    return 1 if ERR else 0


if __name__ == "__main__":
    sys.exit(main())
