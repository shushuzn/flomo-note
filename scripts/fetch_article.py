#!/usr/bin/env python3
"""fetch_article.py — 抓取网页并抽成纯文本正文文件（写卡流程第 1 步的抓取通道）。

为什么要有它：写卡每轮第一步都是「抓网页 → 抽正文 → 读回」。此前这步靠 curl 加临时
正则，站内结构一变、临时路径写错就要反复重试，而抽出来的文本干不干净没人把关。
本脚本把「取网页、判编码、去导航与脚本、抽正文、落文件」收敛到一处，并把抽检结果
（标题 / 发布日期 / 字符数 / 输出路径）打成短结论。

**抓回仍须读回全文**：本脚本只负责把文本落到文件，不替调用方阅读——流程第 1 步的
「抓回即读回」纪律不变，脚本末尾会打印下一步该读哪个文件。

**首尾噪音裁掉，且裁了会说**：开头连续的元信息行（面包屑 / 标题行 / 日期 / 来源 /
作者 / 责编 / 评论）与结尾的推荐位、相关文章、APP 下载、声明块，在落文件前裁掉；
裁了几行、从哪句起、长度从多少变到多少，都打进 `[裁剪]` 行——不静默截断。
`--min-chars` 只在抽取阶段判定，裁剪不会把合格页误判成失败页。

**抽了一半也会说**：字数过短只是失败的一种形态，右界提前收束时正文会在某个小节
末尾戛然而止，看起来像自然收尾。故抽取后拿页面自带的小节标题对一遍：正文里有、
页面里没有的标题会打成 `[告警]`，指明断在哪个章节之后——`[告警]` 不改抽取结果，
只提醒先核对原文再动笔。

**发布日期多一条兜底**：meta / `<time>` 取不到时，从正文的日期行里取（中文站常把
发布时间单独成行、页面却不给 meta），并标明来源是「页面 meta」还是「正文兜底」。

**两条出网通道，默认自动回退**：沙箱注入的代理端口**每次会话重新分配**，写死端口
必然过期；而环境变量里的代理有时对新会话还没更新，于是「抓取失败」有一半其实是
「拿旧端口去连」。故 `fetch()` 默认 `--via auto`：先按环境代理（含 `NO_PROXY`）取，
失败就清空 `ProxyHandler` 直连重试，并**打印实际走通的那条**——不用再手写 `-x 端口`
去试。两条都不通才报错，且把两条原因一起报出来。

用法：
  python scripts/fetch_article.py <url> [--out PATH] [--min-chars N] [--timeout N]
  python scripts/fetch_article.py <url> --via direct        # 强制直连（绕开环境代理）
  python scripts/fetch_article.py <url> --via proxy         # 强制走环境代理（不回落）
  python scripts/fetch_article.py <url> --print          # 额外把正文打到 stdout（短文用）
  python scripts/fetch_article.py --resume-backlog        # 按跨轮待建清单继续上一轮素材
  python scripts/fetch_article.py --drop-backlog "对象,…" # 从跨轮待建清单移除指定对象

退出码：
  0  抽取成功（已写文件）
  1  网络 / HTTP 失败（两条通道都失败时报两条原因），或响应不是 HTML
  2  抽取结果过短（多半是 JS 渲染页或反爬页），须换通道（webfetch / 镜像 / 预印本通道）
"""
from __future__ import annotations

import gzip
import html as html_mod
import io
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import net_util
import round_ledger
from cli_util import Opt, UsageError, cli_entry, force_utf8, parse_options

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MIN_CHARS = 300
# gzip 响应解压上限：压缩包本身已受 16MB 响应上限约束，解压后再设一道防线。
MAX_GZIP_BYTES = 24 * 1024 * 1024

_OPTS = [
    Opt("--out", "out", default=None),
    Opt("--min-chars", "min_chars", "int", low=1, default=DEFAULT_MIN_CHARS),
    Opt("--timeout", "timeout", "float", low=1, default=30.0),
    Opt("--via", "via", default="auto"),
    Opt("--no-server", "no_server", "flag"),
    Opt("--print", "echo", "flag"),
    Opt("--batch", "batch", "flag"),
    Opt("--no-ledger", "no_ledger", "flag"),
    Opt("--from-file", "from_file", default=None),
    Opt("--slug", "slug", default=""),
    Opt("--resume-backlog", "resume_backlog", "flag"),
    Opt("--drop-backlog", "drop_backlog", default=""),
]

# 站内专用抽取器。
# dev.to 的正文在 `<div id="article-body">`。旧写法以 `</div>\s*<div` 作右界，
# 理由是「用平衡扫描反而会把整页吞进来」——但真正的坑在另一边：正文里只要出现
# 相邻两个 div（代码高亮块就是三层 div 套按钮 svg），那个边界就被当成容器结尾，
# 后半个正文整段丢掉，且截断处落在代码块末尾，看起来像正常结束。WordPress 那篇
# 因此只留下一半（Step 4 之后全丢）。现改为「定位起始标签 + 配平到容器结束」。
WECHAT_BODY_CHANNEL = "微信正文容器"
_WECHAT_BODY_ANCHOR = re.compile(r'<div[^>]*\bid=["\']js_content["\'][^>]*>', re.S | re.I)
_WECHAT_HEAD_NOISE = re.compile(r"^(?:在小说阅读器读本章|去阅读|在公众号小说中沉浸阅读)$")
_WECHAT_TAIL_NOISE = re.compile(
    r"^(?:预览时标签不可点|不喜欢|微信扫一扫.*|关注该公众号|知道了|使用小程序|"
    r"继续滑动看下一个|向上滑动看下一个)$"
)
_PUNCT_ONLY = re.compile(r"^[，。：；、,.!?！？\s]+$")

_SITE_ANCHORS = [
    re.compile(r'<div[^>]*\bid=["\']article-body["\'][^>]*>', re.S | re.I),
]
# 兜底右界规则：仅在配平块吞进了评论区（容器内出现评论节点）时使用——
# 宁可截断，也不把评论区当正文。
_SITE_PATTERNS = [
    re.compile(r'<div[^>]*\bid=["\']article-body["\'][^>]*>(.*?)</div>\s*<div', re.S | re.I),
]
_COMMENT_NODE = re.compile(
    r'id=["\']comments["\']|class=["\'][^"\']*\bcomment-list\b', re.I
)

_REMOVE_BLOCKS = re.compile(
    r"<(script|style|noscript|svg|nav|footer|aside|header|form|iframe|template|button)"
    r"\b[^>]*>.*?</\1>",
    re.S | re.I,
)
_BLOCK_END = re.compile(
    r"</(?:p|div|section|article|main|h[1-6]|li|ul|ol|blockquote|pre|tr|table|figure|figcaption)>",
    re.I,
)
_BR = re.compile(r"<br\s*/?>", re.I)
_LI = re.compile(r"<li\b[^>]*>", re.I)
_CELL = re.compile(r"</t[dh]>", re.I)
_TAG = re.compile(r"<[^>]+>")
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
_H1 = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S | re.I)
_META_TIME = re.compile(
    r'<meta[^>]+(?:property|name)=["\']'
    r"(?:article:published_time|pubdate|publish-date|publish_date|date)"
    r'["\'][^>]*content=["\']([^"\']+)',
    re.I,
)
_META_TIME_REV = re.compile(
    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']'
    r"(?:article:published_time|pubdate|publish-date|publish_date|date)"
    r'["\']',
    re.I,
)
_TIME_TAG = re.compile(r"<time\b[^>]*\bdatetime=[\"']([^\"']+)", re.I)
_CANDIDATE_DIV = re.compile(
    r'<div[^>]*\b(?:class|id)=["\'][^"\']*'
    r"(?:article|content|post|entry|detail|main-text|body-text|left_zw|paragraph)"
    r'[^"\']*["\'][^>]*>',
    re.I,
)
_ARTICLE = re.compile(r"<article\b[^>]*>(.*?)</article>", re.S | re.I)
_MAIN = re.compile(r"<main\b[^>]*>(.*?)</main>", re.S | re.I)

# ── 首尾噪音 ────────────────────────────────────────────────────────────────
# 实测（IT之家一条手机资讯）：抽出的正文同时带着开头一串元信息（面包屑、标题、日期、
# 来源、作者、责编、「评论：」）和结尾的「下载 APP / 相关文章 / 关键词」及六条无关
# 标题。前者会让人误把站内导航当正文读，后者能整段污染提炼——两条都必须在落文件前
# 裁掉，且**裁剪必须可见**（打印裁掉多少、从哪行起），不做静默截断。
_LEAD_LABEL = re.compile(
    r"^(?:来源|作者|责编|编辑|审核|评论|发布时间|发布日期|时间|日期|字号)\s*[：:]", re.I
)
_PURE_DATE = re.compile(
    r"^\d{4}[/-]\d{1,2}[/-]\d{1,2}(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$"
)
_TAIL_MARKERS = re.compile(
    r"^(?:下载.{0,24}(?:APP|App|app).*"
    r"|相关(?:文章|阅读|推荐|链接|资讯|新闻)"
    r"|推荐阅读|热门推荐|延伸阅读|猜你喜欢|相关产品"
    r"|关键词\s*[：:]|责任编辑\s*[：:]|责编\s*[：:]"
    r"|(?:免责)?声明\s*[：:]|版权声明.*|转载请注明.*|本文来自.*)$"
)
_TEXT_DATE = re.compile(
    r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})(?:[ T]+(\d{1,2}:\d{2}(?::\d{2})?))?"
)


def is_sogou_wechat_link(url: str) -> bool:
    """搜狗微信结果给的是 `/link?url=...` 跳转页，不是微信正文页。"""
    parsed = urllib.parse.urlsplit(url or "")
    return (parsed.netloc.lower() == "weixin.sogou.com"
            and parsed.path.rstrip("/") == "/link")


def is_wechat_article_url(url: str) -> bool:
    """是否微信公众号文章直链。"""
    return urllib.parse.urlsplit(url or "").netloc.lower() == "mp.weixin.qq.com"


def strip_wechat_chrome(text: str) -> str:
    """清掉微信整页兜底时带出的阅读器壳、按钮与底部互动条。

    仅用于没命中 `js_content` 容器、走到整页兜底的微信文章；命中容器时
    容器本身已经是正文，不做这层清洗，免得误删正文里单独成行的词。
    """
    kept: list[str] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if _WECHAT_TAIL_NOISE.match(line):
            break
        if _WECHAT_HEAD_NOISE.match(line) or _PUNCT_ONLY.fullmatch(line):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def is_wechat_captcha(html: str) -> bool:
    """识别微信「环境异常 / 去验证」页。

    搜狗微信结果点进去先到 `weixin.sogou.com/link`，再跳
    `mp.weixin.qq.com/s?src=11&...` 的签名链；该链在无微信登录态时会被
    `wappoc_appmsgcaptcha` 拦下。这个页面可能仍返回 200，若不单独识别，
    只会表现为「抽取仅 0 字符」，把「需要过一次验证」误报成普通反爬。
    """
    head = html[:8000]
    return "环境异常" in head and ("wappoc_appmsgcaptcha" in head or "去验证" in head
                                  or "poc_token" in head)


def _title_core(title: str) -> str:
    """标题去掉站点后缀（`xxx - IT之家` / `xxx | 站点` / `xxx_站点`）。"""
    core = re.split(r"\s+[-–—_|｜]\s+", title or "")[0]
    return core.strip()


def trim_lead_noise(text: str, title: str = "") -> tuple[str, int]:
    """裁掉开头连续的元信息行（面包屑 / 标题行 / 日期 / 来源作者责编 / 评论）。

    只从第一行起连续裁、最多看 15 行，遇到第一行正文即停——不按关键词全文删，
    否则正文里出现「来源」二字的句子会被误伤。返回 (正文, 裁掉的行数)。
    """
    lines = text.split("\n")
    core = _title_core(title)
    idx = 0
    limit = min(len(lines), 15)
    while idx < limit:
        s = lines[idx].strip()
        if not s:
            idx += 1
            continue
        is_meta = bool(
            _LEAD_LABEL.match(s)
            or _PURE_DATE.match(s)
            or (core and (s == core or (len(s) >= 12 and core.startswith(s))))
            or (len(s) <= 40 and (s.startswith("首页") or s.count(">") + s.count("›") >= 2))
        )
        if not is_meta:
            break
        idx += 1
    return "\n".join(lines[idx:]).strip(), idx


def trim_tail_noise(text: str, min_chars: int = DEFAULT_MIN_CHARS) -> tuple[str, str]:
    """裁掉结尾的推荐位 / 相关文章 / APP 下载 / 声明块。

    只在命中行的位置已过全文 40% 时裁（导航型「相关阅读」也可能出现在开头），
    且裁后长度不得低于 `min_chars`——两条护栏都过才动，否则原样返回。
    返回 (正文, 命中标记行)；未裁时标记为空串。
    """
    lines = text.split("\n")
    filled = [i for i, ln in enumerate(lines) if ln.strip()]
    if not filled:
        return text, ""
    for pos, i in enumerate(filled):
        if pos < 0.4 * len(filled):
            continue
        if _TAIL_MARKERS.match(lines[i].strip()):
            kept = "\n".join(lines[:i]).strip()
            if len(kept) >= min_chars:
                return kept, lines[i].strip()
            return text, ""
    return text, ""


def find_published_in_text(text: str) -> str:
    """正文里兜底找发布日期（页面无 meta / <time> 时用）。

    先认「整行就是一个日期」的行（多数中文站把发布时间单独成行），再退到前 3 行
    里出现的日期。都找不到返回空串——宁可报未取到，也不猜。
    """
    lines = [ln.strip() for ln in text.split("\n")[:15] if ln.strip()]
    for line in lines:
        if _PURE_DATE.match(line):
            m = _TEXT_DATE.search(line)
            if m:
                return _fmt_date(m)
    for line in lines[:3]:
        m = _TEXT_DATE.search(line)
        if m:
            return _fmt_date(m)
    return ""


def _fmt_date(m: re.Match) -> str:
    day = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return f"{day} {m.group(4)}" if m.group(4) else day


def decode_html(body: bytes, content_type: str = "") -> str:
    """按 Content-Type → <meta charset> → utf-8 → gb18030 的顺序解码。

    顺序不能反过来：先试 meta 会把 UTF-8 页里的 `charset=gb2312` 误信
    （cnBeta 一类老站常见），整页中文变乱码，且乱码文本还能"抽得出"正文。
    """
    if body[:2] == b"\x1f\x8b":  # 少数服务器无视 Accept-Encoding: identity
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(body)) as gz:
                unpacked = gz.read(MAX_GZIP_BYTES + 1)
            if len(unpacked) > MAX_GZIP_BYTES:
                raise ValueError(f"gzip 解压后超过上限 {MAX_GZIP_BYTES} 字节")
            body = unpacked
        except (OSError, EOFError):
            # 截断/损坏的 gzip 不能直接抛 EOFError 让抓取崩掉；退回按原文解码，
            # 正文抽取判定会把它当成无效内容处理。
            pass
    m = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    if m:
        try:
            return body.decode(m.group(1), "replace")
        except LookupError:
            pass
    head = body[:4096].decode("ascii", "ignore")
    m = re.search(r"<meta[^>]+charset=[\"']?([\w-]+)", head, re.I)
    if m:
        try:
            return body.decode(m.group(1), "replace")
        except LookupError:
            pass
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return body.decode("gb18030", "replace")


def to_text(fragment: str) -> str:
    """HTML 片段 → 可读纯文本。块级标签转换行，列表项加 `- `，实体还原。"""
    if not fragment:
        return ""
    text = _REMOVE_BLOCKS.sub(" ", fragment)
    text = _LI.sub("\n- ", text)
    text = _BR.sub("\n", text)
    text = _CELL.sub(" ", text)
    text = _BLOCK_END.sub("\n", text)
    text = _TAG.sub("", text)
    text = html_mod.unescape(text)
    return _normalize(text)


def _normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    blank = False
    for line in text.split("\n"):
        line = re.sub(r"[ \t\u3000]+", " ", line).strip()
        if line:
            out.append(line)
            blank = False
        elif out and not blank:
            out.append("")
            blank = True
    return "\n".join(out).strip()


def _balanced_div(html: str, start: int) -> str:
    """从 `<div` 起点做深度平衡扫描，返回该 div 的完整外层片段。

    正则无法配平嵌套 div，而"取到下一个 </div>"会把正文切成前半截。
    扫描上限 2 MB，防异常页面把复杂度拖爆。
    """
    token = re.compile(r"<div\b|</div>", re.I)
    depth = 0
    for m in token.finditer(html, start, start + 2_000_000):
        if m.group(0).lower().startswith("</"):
            depth -= 1
            if depth == 0:
                return html[start:m.end()]
        else:
            depth += 1
    return html[start:]


def extract(html: str) -> tuple[str, str]:
    """抽取正文，返回 (正文, 通道说明)。

    通道顺序：微信正文容器 → 站内专用 → <article> → <main> → 含正文语义的
    div 里文本量最大者 → 整页。每次取块都按「文本量」和 `min_chars` 取舍，
    避免抽到只有一句导语的侧栏。
    """
    m = _WECHAT_BODY_ANCHOR.search(html)
    if m:
        block = _balanced_div(html, m.start())
        text = to_text(block)
        if text:
            return text, WECHAT_BODY_CHANNEL
    for anchor in _SITE_ANCHORS:
        m = anchor.search(html)
        if m:
            block = _balanced_div(html, m.start())
            if not _COMMENT_NODE.search(block):
                text = to_text(block)
                if text:
                    return text, "站内专用选择器"
            break
    for pattern in _SITE_PATTERNS:
        m = pattern.search(html)
        if m:
            text = to_text(m.group(1))
            if text:
                return text, "站内专用选择器（右界兜底）"
    for label, pattern in (("<article>", _ARTICLE), ("<main>", _MAIN)):
        m = pattern.search(html)
        if m:
            text = to_text(m.group(1))
            if len(text) >= DEFAULT_MIN_CHARS:
                return text, label
    best = ("", "")
    for m in _CANDIDATE_DIV.finditer(html):
        block = _balanced_div(html, m.start())
        text = to_text(block)
        if len(text) > len(best[0]):
            best = (text, "语义 div 打分")
    if len(best[0]) >= DEFAULT_MIN_CHARS:
        return best
    return to_text(html), "整页兜底"


_HEADING = re.compile(r"<h([23])\b[^>]*>(.*?)</h\1>", re.S | re.I)
_NOISE_BLOCK = re.compile(r"<(nav|aside|footer|header)\b.*?</\1>", re.S | re.I)
GAP_SHOW = 3


def page_headings(page: str) -> list[str]:
    """页面的二、三级标题（先剔掉导航、侧栏、页眉页脚里的那些）。"""
    cleaned = _NOISE_BLOCK.sub(" ", page or "")
    out: list[str] = []
    for m in _HEADING.finditer(cleaned):
        text = re.sub(r"\s+", " ", to_text(m.group(2))).strip()
        # 太短（「目录」「更多」）与纯数字（页码、年份）没有鉴别力，混进来只会
        # 制造「缺标题」的假警报。
        if len(text) < 4 or text.replace(" ", "").isdigit():
            continue
        out.append(text)
    return out


def heading_gap(page: str, text: str) -> dict:
    """正文是否在某个章节处就断了，返回缺掉的标题（分「结尾截断 / 中间缺失」）。

    只在能定位断点时给结论：正文里一个标题都没出现、或标题全在正文里，都返回
    `{}`——无从判断时不猜。

    【为什么要有它】抽取失败的形态不止「短到触发阈值」，还有「抽到了、但只抽到
    一半」：右界提前收束会让正文在某个小节末尾戛然而止，断口处的文字读起来像是
    自然收尾，字数也未必触发下限，于是按残缺正文起草、事后才发现后半篇没抽到。
    章节标题是页面现成的骨相：页面里有、正文里没有，就是内容丢了。

    **只作告警、不作判据**：标题可能只出现在导航或推荐位里，也可能本就属于被裁掉
    的附录块，故宁可多报一句让人核对，不据此改动抽取结果。

    调用方须传**裁剪前**的抽取结果：页尾推荐位的标题会被 `trim_tail_noise` 有意
    裁掉，拿裁后正文来比，会把刚裁掉的标题当成截断证据（IT之家「相关文章」即此
    形态）。这里只回答抽取阶段有没有少拿内容。
    """
    headings = page_headings(page)
    if not headings:
        return {}
    flat = re.sub(r"\s+", "", text or "").lower()

    def seen(h: str) -> bool:
        return re.sub(r"\s+", "", h).lower() in flat

    marks = [seen(h) for h in headings]
    if all(marks) or not any(marks):
        return {}
    last = max(i for i, ok in enumerate(marks) if ok)
    return {
        "last_seen": headings[last],
        "missing_tail": [h for h, ok in
                        zip(headings[last + 1:], marks[last + 1:], strict=True) if not ok],
        "missing_before": [h for h, ok in
                         zip(headings[:last], marks[:last], strict=True) if not ok],
    }


def _fmt_titles(items: list[str]) -> str:
    shown = "「" + "」「".join(items[:GAP_SHOW]) + "」"
    if len(items) > GAP_SHOW:
        shown += f"，另 {len(items) - GAP_SHOW} 个"
    return shown


def gap_warnings(gap: dict) -> list[str]:
    """把 `heading_gap` 的结果翻成给人看的告警行（空结果即无告警）。

    单独成函数是为了能离线断言文案：告警只在真的截断时出现，那次出现就是唯一
    一次提醒人的机会，措辞与顺序不能靠下次撞上才验证。
    """
    lines = []
    miss = gap.get("missing_tail") or []
    if miss:
        lines.append(
            f"[告警] 正文止于章节《{gap.get('last_seen', '')}》，其后 {len(miss)} 个"
            f"章节标题未出现在正文里：{_fmt_titles(miss)}——疑似抽取被截断，"
            "先核对页面原文再提炼，别按残缺正文写卡"
        )
    miss_before = gap.get("missing_before") or []
    if miss_before:
        lines.append(
            f"[提请注意] 另有 {len(miss_before)} 个章节标题在正文中找不到（不在结尾处）："
            f"{_fmt_titles(miss_before)}——多来自导航或推荐位，核对后自行判断"
        )
    return lines


def _first(pattern: re.Pattern, html: str) -> str:
    m = pattern.search(html)
    if not m:
        return ""
    return _normalize(html_mod.unescape(_TAG.sub("", m.group(1))))


def inspect(html: str) -> dict[str, str]:
    """抽取页面元信息（标题 / 发布日期）。只用于打印，不进卡片。"""
    title = _first(_TITLE, html) or _first(_H1, html)
    published = ""
    for pattern in (_META_TIME, _META_TIME_REV):
        m = pattern.search(html)
        if m:
            published = m.group(1).strip()
            break
    if not published:
        m = _TIME_TAG.search(html)
        if m:
            published = m.group(1).strip()
    return {"title": title, "published": published}


def _slug(url: str) -> str:
    path = re.sub(r"[?#].*$", "", url).rstrip("/")
    last = path.rsplit("/", 1)[-1] or "page"
    last = re.sub(r"[^A-Za-z0-9_-]+", "-", last).strip("-")
    return (last or "page")[:48]


_ARXIV_ABS = re.compile(
    r"https?://(?:www\.)?arxiv\.org/abs/([0-9]{4}\.[0-9]{4,5})(?:v\d+)?"
)


def arxiv_fulltext_url(url: str) -> str | None:
    """arXiv abs 页 → HTML 全文页。只有新版论文有 HTML，取不到时由调用方回退。"""
    m = _ARXIV_ABS.fullmatch(url.strip())
    if not m:
        return None
    return f"https://arxiv.org/html/{m.group(1)}"


class FetchError(Exception):
    """所有通道都没取到页面。消息里带每条通道各自的原因。"""


def fetch(url: str, timeout: float = 30.0, via: str = "auto",
          allow_server: bool = True) -> tuple[str, str, str]:
    """下载页面，返回 (html, content_type, 通道说明)。只发 GET，不改任何远端状态。

    通道（`via`）：
      auto   先环境代理，失败再直连；两次都失败才抛 `FetchError`，两条原因一起带上
      proxy  只走环境代理（`NO_PROXY` 仍然生效），失败即抛
      direct 只直连（空 `ProxyHandler`，完全不读 `*_proxy`）

    通道选择与错误分类都在 `net_util`（与写云、连通体检共用一份实现）：代理端口
    每次会话重新分配，抄下来的必然过期，故一律现读、不做「猜端口」的判断。

    **「跳过」不写成「通过」**：auto 回退成功时，通道说明里附上原代理的失败原因，
    读日志的人能看出失败出在代理侧，而不是以为代理正常。HTTP 错误码单列——403/404
    说明请求已到达服务器、通道是通的，此时回退直连只会把真实原因埋掉。
    """
    if via not in net_util.VIA_CHOICES:
        raise UsageError(f"--via 只能是 {'/'.join(net_util.VIA_CHOICES)}，收到 {via!r}")
    if is_sogou_wechat_link(url):
        raise FetchError(
            "搜狗微信结果链接是 /link 跳转页，不是微信正文；"
            "请改用 mp.weixin.qq.com/s/ 直链"
        )
    headers = {
        "User-Agent": net_util.user_agent(),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "identity",
    }
    try:
        reply = net_util.request(url, headers=headers, timeout=timeout, via=via)
    except urllib.error.HTTPError as exc:
        # 服务器已响应：通道没问题，再换通道只会掩盖真实原因。
        # 但 403/429 是按出口 IP 拦的典型形态——这类错误换 UA、换参数都没用，
        # 只能换出口。本机若配了远端通道，就在这一支上试一次（见 server_fetch）。
        if allow_server and exc.code in (403, 429):
            return _via_server(url, timeout, f"HTTP {exc.code}")
        raise FetchError(
            f"HTTP {exc.code}（服务器已响应，不是通道问题）"
        ) from exc
    except net_util.ResponseTooLarge as exc:
        raise FetchError(f"页面响应过大：{exc}") from exc
    except net_util.TransportError as exc:
        # 本机出网整条断掉（代理隧道 504、直连 Network unreachable）时，403 分支永远
        # 走不到，远端通道就成了摆设——实测纽约时报这一篇正是这种形态：代理 CONNECT
        # 504、直连不可达，此前直接判死，等于自备的第三通道形同不存在。
        if allow_server and via == "auto":
            return _via_server(url, timeout, f"本机出网不可用（{exc}）")
        raise FetchError(str(exc)) from exc
    ctype = reply.headers.get("Content-Type", "")
    try:
        text = decode_html(reply.body, ctype)
    except ValueError as exc:
        raise FetchError(f"页面解码失败：{exc}") from exc
    if is_wechat_captcha(text):
        # 微信会按出口 IP 判风险：环境代理偶尔拿到验证码页，同一 URL 直连却正常。
        # auto 模式因此再直连一次；proxy/direct 是用户显式指定，不擅自换出口。
        if via == "auto":
            try:
                reply = net_util.request(url, headers=headers, timeout=timeout, via="direct")
            except urllib.error.HTTPError as exc:
                raise FetchError(
                    f"微信验证码（回退直连时 HTTP {exc.code}）"
                ) from exc
            except net_util.ResponseTooLarge as exc:
                raise FetchError(f"微信验证码（回退直连响应过大：{exc}）") from exc
            except net_util.TransportError as exc:
                raise FetchError(f"微信验证码（回退直连失败：{exc}）") from exc
            ctype = reply.headers.get("Content-Type", "")
            try:
                text = decode_html(reply.body, ctype)
            except ValueError as exc:
                raise FetchError(f"微信验证码回退直连后解码失败：{exc}") from exc
            if is_wechat_captcha(text):
                raise FetchError(
                    "微信文章被验证码拦截：直连仍需验证；请改用 mp.weixin.qq.com/s/ 直链，"
                    "或在浏览器里过一次验证后重试"
                )
            return text, ctype, reply.channel + "（代理验证码→直连回退）"
        raise FetchError(
            "微信文章被验证码拦截：请改用 mp.weixin.qq.com/s/ 直链，"
            "或改用 --via auto 让脚本换出口，或在浏览器里过一次验证后重试"
        )
    return text, ctype, reply.channel


def _remote_channel_state(server_fetch) -> str:
    """把「远端通道为何没取到」分成三档：未配置 / 配置有误 / 已配置但未取到。"""
    try:
        cfg = server_fetch.load_config()
    except server_fetch.ServerFetchError:
        return "配置有误"
    return "未配置" if cfg is None else "已配置但未取到"


def _via_server(url: str, timeout: float, why: str) -> tuple[str, str, str]:
    """走远端服务器再取一次；取不到就抛 `FetchError`，把两段原因都带上。

    刻意不在 `auto` 通道里静默回退：远端取回的是**阅读器排版后的正文**，与 HTML
    抽取结果不是同一种东西，调用方需要知道这次不是原页，否则「页面有、正文没有」
    这类章节缺口的判据会失真。
    """
    import server_fetch

    try:
        text, kind, channel = server_fetch.fetch(url, timeout)
    except server_fetch.ServerFetchError as exc:
        # 不许把「没配」说成「取不到」：容器复位会抹掉 .workbuddy/remote_fetch.json
        # （它在 gitignore 里），此时通道根本没存在过，日志得能看出是哪一种。
        why_not = _remote_channel_state(server_fetch)
        raise FetchError(f"{why}；远端通道{why_not}：{exc}") from exc
    ctype = "text/html" if kind == "html" else "text/markdown; server"
    return text, ctype, f"{channel}（本机{why}）"


def _print_backlog_reminder() -> None:
    msg = round_ledger.backlog_block_message()
    if msg:
        print(msg)


def ingest_paste(src: Path, ns: dict) -> int:
    """把已粘贴的全文落成标准抓取产物。

    粘贴长文没有 URL，此前只能绕过第 1 步：不落盘、不开账，于是「读全文 → 列对象」
    整段没有产物可依，模型顺手就拿标题词去查重。这里给它一个与网页抓取同形的结果：
    `_tmp/article_<slug>.txt` 加一条以 `paste://<slug>` 为键的账——后续 exit_confirm
    与 report_check 照旧按这个键取 id，不必为「粘贴」单开一套分支。

    不做首尾裁剪：那套规则是给网页噪音（导航、推荐位、APP 下载块）写的，对人工
    粘贴的正文误裁大于收益。
    """
    if not src.exists():
        print(f"[失败] 文件不存在：{src}", file=sys.stderr)
        return 1
    text = src.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").strip()
    if len(text) < ns["min_chars"]:
        print(f"[失败] 只有 {len(text)} 字符（阈值 {ns['min_chars']}）——"
              "粘贴内容不完整，不能当全文", file=sys.stderr)
        return 2

    slug = ns["slug"] or _slug(src.stem)
    key = f"paste://{slug}"
    tmp_dir = PROJECT_ROOT / "_tmp"
    if ns["out"]:
        out = Path(ns["out"])
    elif src.parent.resolve() == tmp_dir.resolve():
        out = src
    else:
        out = tmp_dir / f"article_{slug}.txt"

    ledger_on = not ns["no_ledger"]
    blocked = "" if (ns["batch"] or not ledger_on) else round_ledger.pending_block_message()
    if blocked:
        print(f"[拦截] {blocked}", file=sys.stderr)
        return 3

    if out.resolve() != src.resolve():
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")

    print(f"[来源] 粘贴全文，无 URL；账本键 {key}")
    print(f"[正文] {len(text)} 字符")
    print(f"[文件] {out}")
    if ledger_on:
        round_ledger.open_round(key, str(out))
        print(f"[关账] 本轮已开账：建卡或退出后跑 exit_confirm.py --url {key} 关闭，"
              "否则下次抓取被拦")
        if ns.get("resume_name"):
            done_arg = ns.get("resume_done") or ns["resume_name"]
            print(f"[续作] 本轮继续待建对象：{ns['resume_name']}——"
                  f"关账时加 --done \"{done_arg}\"")
        _print_backlog_reminder()
    resume_names_paste = ns.get("resume_names")
    if resume_names_paste:
        round_ledger.mark_backlog_attempt(list(resume_names_paste))
    print(f"[下一步] 读回全文：Read {out}（流程第 1 步纪律，未读回不得提炼）")
    if ns["echo"]:
        print("--- 正文 ---")
        print(text)
    return 0


def _backlog_source_error(src: str, items: list[dict]) -> str:
    """检查待建组来源是否还能续作；可用返回空串，否则返回原因。"""
    if src.startswith("paste://"):
        article = next((it.get("article") for it in items if it.get("article")), "") or ""
        if not article:
            return "原粘贴正文不存在：（未记路径）"
        path = Path(article)
        if not path.is_file():
            return f"原粘贴正文不存在或不是普通文件：{article}"
        try:
            with path.open("rb") as fh:
                if not fh.read(1):
                    return f"原粘贴正文为空：{article}"
        except OSError as exc:
            return f"原粘贴正文不可读：{article}（{exc}）"
        return ""
    if src.startswith(("http://", "https://")):
        return ""
    return f"没有可用的来源：{src or '（未记来源）'}"


def _drop_backlog(raw: str) -> int:
    """从跨轮待建清单移除指定对象（名称以逗号分隔），无效来源可据此清理。"""
    names = [x.strip() for x in raw.replace("，", ",").split(",") if x.strip()]
    if not names:
        raise UsageError("--drop-backlog 须给出要移除的对象名称（多个用逗号分隔）")
    removed = round_ledger.remove_backlog(names)
    unknown = [n for n in names if n not in removed]
    if removed:
        print(f"[待建] 已从跨轮清单移除 {len(removed)} 个：{'、'.join(removed)}")
    if unknown:
        print(f"[提示] --drop-backlog 中这些不在清单：{'、'.join(unknown)}")
    remaining = round_ledger.peek_backlog()
    if remaining:
        print(round_ledger.backlog_block_message())
    return 0 if removed and not unknown else 1


def looks_like_term(text: str) -> bool:
    """判断位置参数是「主题词」还是写错的链接。

    只认单段、无空白、无路径分隔符、无点号的短词（`绿债` / `chili`）；
    `www.x.com`、`a b`、`/tmp/x` 这类仍是链接问题，不能被当成主题词放过去。
    """
    t = (text or "").strip()
    if not t or len(t) > 20:
        return False
    return not any(ch in t for ch in (" ", "\t", "/", "\\", ".", ":", "?", "&"))


def delegate_hunt(term: str) -> int:
    """转给 source_hunt 取源并开账；返回它的退出码。"""
    import subprocess

    hunter = Path(__file__).with_name("source_hunt.py")
    proc = subprocess.run([sys.executable, str(hunter), term], cwd=str(PROJECT_ROOT))
    return proc.returncode


def main(argv: list[str] | None = None) -> int:
    force_utf8()
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    # URL 是位置参数，选项可在它前后（旧实现把 args[0] 直接当 URL，
    # `--out p.html <url>` 会把 `--out` 当链接、报「不是 http(s) 链接：--out」）。
    ns, pos = parse_options(args, _OPTS, positional_ok=True)
    if ns["drop_backlog"]:
        if pos or ns["from_file"] or ns["resume_backlog"]:
            raise UsageError("--drop-backlog 不能与 URL / --from-file / --resume-backlog 同用")
        return _drop_backlog(ns["drop_backlog"])
    resume_name = ""
    resume_done = ""
    resume_names: list[str] = []
    if ns["resume_backlog"]:
        if pos or ns["from_file"]:
            raise UsageError("--resume-backlog 与位置参数 URL / --from-file 只能给一个")
        groups = round_ledger.backlog_groups()
        if not groups:
            print("[待建] 跨轮待建清单为空，没有可续作的对象")
            return 0
        chosen: tuple[str, list[dict]] | None = None
        bad_all_names: list[str] = []
        for src, items in groups:
            why = _backlog_source_error(src, items)
            if why:
                bad_names = ",".join(it["name"] for it in items)
                bad_all_names.extend(it["name"] for it in items)
                print(f"[跳过] 待建对象「{'、'.join(it['name'] for it in items)}」{why}——"
                      f"保留在清单；不用时加 --drop-backlog \"{bad_names}\" 移出",
                      file=sys.stderr)
                continue
            chosen = (src, items)
            break
        if chosen is None:
            print("[失败] 跨轮待建清单里没有可用来源的待建对象：修复来源或先 --drop-backlog 移出无效条目",
                  file=sys.stderr)
            if bad_all_names:
                joined = ",".join(bad_all_names)
                print(f"[清理] 可移出全部无效条目：python scripts/fetch_article.py "
                      f"--drop-backlog \"{joined}\"", file=sys.stderr)
            return 1
        src, items = chosen
        names = [it["name"] for it in items]
        resume_name = "、".join(names)
        resume_done = ",".join(names)
        resume_names = names
        print(f"[续作] 待建对象：{resume_name}（来源：{src or '未记'}）")
        if src.startswith("paste://"):
            article = next((it.get("article") for it in items if it.get("article")), "") or ""
            ns["from_file"] = article
            ns["slug"] = src[len("paste://"):] or ns["slug"]
            ns["resume_name"] = resume_name
            ns["resume_done"] = resume_done
            ns["resume_names"] = names
        else:
            pos = [src]
    if ns["from_file"]:
        # 粘贴全文与网页抓取是两条入口，同时给会让人以为「抓了又贴了」，判不清以哪份为准
        if pos:
            raise UsageError("--from-file 与位置参数 URL 只能给一个")
        return ingest_paste(Path(ns["from_file"]), ns)
    if not pos:
        raise UsageError("缺 URL：python scripts/fetch_article.py <url> [选项]；"
                         "粘贴全文用 --from-file <文件>")
    if len(pos) > 1:
        raise UsageError(f"只接受一个 URL，多给了 {len(pos) - 1} 个：{' '.join(pos[1:])}")
    url = pos[0]
    out = Path(ns["out"]) if ns["out"] else None
    min_chars = ns["min_chars"]
    timeout = ns["timeout"]
    via = ns["via"]
    allow_server = not ns["no_server"]
    echo = ns["echo"]
    if not url.lower().startswith(("http://", "https://")):
        # 只给主题词时，流程第 1 步（SKILL「只给主题词时禁索要链接」）要求自己去
        # 检索取源。此前这里报「不是 http(s) 链接」退出，执行者顺手就把话推回用户，
        # 于是词已经说明要写什么、流程却原地空转——转交给 source_hunt 取源。
        if looks_like_term(url):
            print(f"[转交] 不是链接，按主题词自行取源：{url}")
            return delegate_hunt(url)
        print(f"[失败] 不是 http(s) 链接：{url}", file=sys.stderr)
        return 1

    # 开账纪律：上一轮若「抓了没关」（既没建卡，也没跑 exit_confirm），
    # 先关掉再抓新的。同一批多链接由用户一次给出时用 --batch 显式放行。
    ledger_on = not ns["no_ledger"]
    blocked = "" if (ns["batch"] or not ledger_on) else round_ledger.pending_block_message()
    if blocked:
        print(f"[拦截] {blocked}", file=sys.stderr)
        return 3

    original_url = url
    full_note = ""
    full_ok = False
    full_url = arxiv_fulltext_url(url)
    if full_url:
        try:
            f_page, f_ctype, f_net = fetch(full_url, min(timeout, 12.0), via, allow_server)
            f_body, _f_channel = extract(f_page)
            if "html" in (f_ctype or "").lower() and len(f_body) >= min_chars:
                page, content_type, net_channel = f_page, f_ctype, f_net
                url = full_url
                full_note = "arXiv HTML 全文"
                full_ok = True
                print(f"[全文] 已取 arXiv HTML 全文：{full_url}")
            else:
                full_note = "arXiv HTML 无有效正文，回退摘要页（摘要级）"
                print(f"[全文] {full_note}", file=sys.stderr)
        except FetchError as exc:
            full_note = f"arXiv HTML 不可用（{exc}），回退摘要页（摘要级）"
            print(f"[全文] {full_note}", file=sys.stderr)
    if not full_ok:
        try:
            page, content_type, net_channel = fetch(url, timeout, via, allow_server)
        except FetchError as exc:
            print(f"[失败] 抓取未完成：{exc}", file=sys.stderr)
            return 1
    server_text = "markdown" in (content_type or "").lower()
    if not server_text and "html" not in (content_type or "").lower() \
            and "<html" not in page[:2000].lower():
        print(f"[失败] 响应不是 HTML（Content-Type: {content_type}）", file=sys.stderr)
        return 1

    if server_text:
        # 远端阅读器给的是已经排好版的正文，没有再抽一遍的余地；
        # 但「不是原页」这件事要显式打出来，别让读日志的人以为抽取成功了。
        body, channel = page, "远端阅读器正文（非原页）"
        # 这个 dict 与 `inspect()` 同形即可；别塞未使用的键——多一个 `list` 值会把
        # 整个 dict 的值类型推成 Sequence，下游取标题那步就不再是 str。
        meta = {"title": "", "published": ""}
        print("[提示] 本轮正文来自远端阅读器排版稿，页面级标题/章节缺口判据不适用",
              file=sys.stderr)
    else:
        body, channel = extract(page)
        meta = inspect(page)
        if channel != WECHAT_BODY_CHANNEL and is_wechat_article_url(original_url):
            body = strip_wechat_chrome(body)
    short_wechat = channel == WECHAT_BODY_CHANNEL and len(body.strip()) >= 20
    if len(body) < min_chars and not short_wechat:
        print(
            f"[失败] 抽取仅 {len(body)} 字符（阈值 {min_chars}，通道：{channel}）——"
            "多半是 JS 渲染页或反爬页，改走 webfetch / 镜像 / 预印本通道",
            file=sys.stderr,
        )
        if body:
            print(f"[提示] 若确认已是完整正文（如官方短通报），可加 "
                  f"--min-chars {len(body)} 重跑", file=sys.stderr)
            print(f"[预览] {body[:200]}", file=sys.stderr)
        return 2
    if short_wechat and len(body) < min_chars:
        print(f"[短文] 微信正文容器 {len(body)} 字符（低于阈值 {min_chars}），"
              "按短文保留", file=sys.stderr)

    # 发布日兜底：meta / <time> 都没有时，从正文的日期行取（裁剪会删掉该行，故先取）。
    pub_src = "页面 meta"
    if not meta["published"]:
        found = find_published_in_text(body)
        if found:
            meta["published"], pub_src = found, "正文兜底"
    # 章节缺口要在**裁剪前**的抽取结果上判：`trim_tail_noise` 有意裁掉页尾的
    # 推荐位 / 相关文章 / APP 下载块，拿裁后正文去比整页标题，会把刚裁掉的
    # 那些标题当成「页面有、正文没有」的截断证据，报出假警报（IT之家 598 / 596
    # 的「相关文章」即此形态）。裁剪是另一条已单独打印的动作，这里只问抽取阶段
    # 有没有少拿内容；真截断时缺失的标题在裁剪前也不在正文里，告警照旧会出。
    extracted = body
    raw_len = len(body)
    body, lead_cut = trim_lead_noise(body, meta["title"])
    body, tail_cut = trim_tail_noise(body, min_chars)

    if out is None:
        out = PROJECT_ROOT / "_tmp" / f"article_{_slug(url)}.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(body, encoding="utf-8")

    print(f"[抓取] {original_url}")
    print(f"[出网] {net_channel}")
    print(f"[标题] {meta['title'] or '(未取到)'}")
    print(f"[发布] {meta['published'] or '(未取到)'}"
          + (f"（{pub_src}）" if meta["published"] else ""))
    print(f"[正文] {len(body)} 字符（通道：{channel}）")
    if full_note:
        print(f"[全文] {full_note}")
    if lead_cut or tail_cut:
        cuts = []
        if lead_cut:
            cuts.append(f"开头 {lead_cut} 行元信息")
        if tail_cut:
            cuts.append(f"结尾「{tail_cut[:18]}」起")
        print(f"[裁剪] 原 {raw_len} 字符 → {len(body)}：{'、'.join(cuts)}")
    else:
        print("[裁剪] 无首尾噪音（原样保留）")
    gap = {} if server_text else heading_gap(page, extracted)
    for line in gap_warnings(gap):
        print(line)
    print(f"[文件] {out}")
    if ledger_on:
        round_ledger.open_round(original_url, str(out))
        print("[关账] 本轮已开账：建卡或退出后跑 exit_confirm.py --url 关闭，否则下次抓取被拦")
        if resume_name:
            print(f"[续作] 本轮继续待建对象：{resume_name}——"
                  f"关账时加 --done \"{resume_done or resume_name}\"")
        _print_backlog_reminder()
    if resume_names:
        round_ledger.mark_backlog_attempt(resume_names)
    print(f"[下一步] 读回全文：Read {out}（流程第 1 步纪律，未读回不得提炼）")
    if echo:
        print("--- 正文 ---")
        print(body)
    return 0


if __name__ == "__main__":
    # 用法错（参数写成非数字等）由入口渲染：`main` 里不再各写一份报错文案。
    sys.exit(cli_entry(main, errors=(), usage_code=1, load=True))
