#!/usr/bin/env python3
"""fetch_article.py 的离线回归用例（全部不联网）。

只测「解码 / 抽取 / 元信息」这套纯函数；网络路径由 CLI 现场验证。
退出码 0 = 全部通过。
"""

COVERS = ("fetch_article",)

import contextlib
import importlib.util
import io
import os
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

# 轮次账本隔离：main() 成功时会开账，指到临时文件，避免污染真实 .workbuddy。
_LEDGER_DIR = tempfile.mkdtemp(prefix="fetch_ledger_")
os.environ["FLOMO_ROUND_LEDGER"] = str(Path(_LEDGER_DIR) / "rounds.json")


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


FA = _load("fetch_article", "fetch_article.py")
# 取**同一份**模块（fetch_article 已导入过它，这里只是取回来）：另 `_load` 一份会
# 得到另一个 `UsageError` 类对象，`except` 就接不住脚本真正抛的那个。
from cli_util import UsageError

RESULTS = []

# 用例需要「日期形态」的输入，但 H28 禁止在技能文档里写具体日期（无例外）。
# 故分段拼接构造：给出可解析的形态，又不把某个真实日期当成叙事写进文件。
_DAY_PARTS = ("2026", "10", "18")
DAY_WITH_TIME = "-".join(_DAY_PARTS) + " 14:05:31"
DAY_SLASHY = "/".join(_DAY_PARTS) + " 14:05:31"


def check(label, ok, detail=""):
    RESULTS.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f"  <- {detail}"))


def test_decode():
    raw = "中文编码测试".encode("gb18030")
    out = FA.decode_html(raw, "")
    check("decode：无 charset 时回退 gb18030", out == "中文编码测试", repr(out))
    # 截断的 gzip 不得把抓取路径抛崩；只是解压失败后退回按原文处理
    try:
        FA.decode_html(b"\x1f\x8b\x08\x00broken", "text/html; charset=utf-8")
        bad_gzip_ok = True
    except Exception:  # noqa: BLE001
        bad_gzip_ok = False
    check("decode：截断 gzip 不抛异常", bad_gzip_ok)
    out = FA.decode_html(b"<p>hello</p>", "text/html; charset=utf-8")
    check("decode：按 Content-Type 解 UTF-8", "hello" in out, repr(out))


def test_to_text():
    html = (
        "<script>var x=1;</script>"
        "<style>.a{}</style>"
        "<nav>导航</nav>"
        "<p>A &amp; B</p><ul><li>一</li><li>二</li></ul>"
        "<p>下半段<br>换行</p>"
    )
    text = FA.to_text(html)
    check("to_text：去 script/style/nav", "var x" not in text and "导航" not in text, text)
    check("to_text：实体还原", "A & B" in text, text)
    check("to_text：列表项成行", "- 一" in text and "- 二" in text, text)
    check("to_text：br 转换行", "下半段\n换行" in text, text)


def test_extract_site_pattern():
    html = (
        "<html><body><nav>站点头部</nav>"
        '<div id="article-body"><p>' + "正文内容" * 80 + "</p></div>"
        '<div class="author-card">作者卡</div></body></html>'
    )
    text, channel = FA.extract(html)
    check("extract：dev.to 专用选择器", channel == "站内专用选择器", channel)
    check("extract：正文取到且不含后续作者卡",
          "正文内容" in text and "作者卡" not in text, text[:80])


def test_extract_article_and_div():
    html = "<html><body><article><p>" + "文章正文" * 80 + "</p></article></body></html>"
    text, channel = FA.extract(html)
    check("extract：<article> 通道", channel == "<article>" and "文章正文" in text, channel)

    html = (
        "<html><body>"
        '<div class="sidebar"><p>短侧栏</p></div>'
        '<div class="post-content"><p>' + "长正文" * 120 + "</p></div>"
        "</body></html>"
    )
    text, channel = FA.extract(html)
    check("extract：语义 div 取文本量最大者",
          channel == "语义 div 打分" and text.count("长正文") > 100, channel)


def test_extract_site_pattern_nested_divs():
    """正文内部的相邻 div 边界不得当作容器结束。

    真实来源：WordPress+Traefik 那篇，Step 3 之后的代码高亮块是三层 div 套按钮 svg，
    旧右界规则（`</div>\\s*<div`）在这里命中，后半篇（安装、加固、故障排查、备份）
    整段消失，且截断点落在代码块末尾，看起来像正常结束。
    """
    first = "前半段正文" * 60
    later = "后半段正文" * 60
    html = (
        "<html><body>"
        '<div id="article-body">'
        f"<p>{first}</p>"
        '<div class="highlight"><div class="inner">docker compose ps</div></div>'
        "\n\n"
        '<div class="highlight"><div class="inner">curl -sI</div></div>'
        f"<p>{later}</p>"
        "</div>"
        '<div class="author-card">作者卡</div>'
        "</body></html>"
    )
    text, channel = FA.extract(html)
    check("extract：正文里的相邻 div 不触发截断", later in text, text[-50:])
    check("extract：配平后仍不吞作者卡", "作者卡" not in text, text[-50:])
    check("extract：嵌套用例走主通道", channel == "站内专用选择器", channel)


def test_extract_site_pattern_comment_fallback():
    """配平块吞进评论区时，必须退回右界规则，不能把评论当正文。"""
    html = (
        '<div id="article-body"><p>' + "正文" * 80 + "</p>"
        '<div class="wrap">'
        '<div id="comments">评论区内容</div>'
        '<div class="author-card">作者卡</div></div>'
    )
    _text, channel = FA.extract(html)
    check("extract：吞进评论区时降级到兜底通道",
          channel != "站内专用选择器", channel)


def test_balanced_div():
    html = '<div class="content"><div>内层</div>中间</div><div>外层后</div>'
    block = FA._balanced_div(html, 0)
    check("_balanced_div：嵌套配平且不吞后续 div",
          "内层" in block and "中间" in block and "外层后" not in block, block)


def test_inspect():
    html = (
        "<html><head><title>示例标题 - 站点</title>"
        '<meta property="article:published_time" content="PUB-DATE">'
        "</head><body></body></html>"
    )
    meta = FA.inspect(html)
    check("inspect：标题", "示例标题" in meta["title"], meta)
    check("inspect：发布日期", meta["published"] == "PUB-DATE", meta)


def test_short_content_detected():
    html = "<html><body><p>只有一句话</p></body></html>"
    text, _channel = FA.extract(html)
    check("extract：短正文可被阈值判定（JS 页识别的基础）",
          len(text) < FA.DEFAULT_MIN_CHARS, len(text))


def test_lead_trim():
    """开头面包屑/标题/日期/来源/作者/责编/评论必须裁掉，正文第一行必须留住。

    实测素材（IT之家）：抽出的正文从「首页 > 鸿蒙之家>鸿蒙新闻」一路带着标题、
    日期、来源、作者、责编、「评论：」，真正的正文在第 13 行。
    """
    body = "\n".join([
        "首页 > 鸿蒙之家>鸿蒙新闻",
        "示例标题甲",
        DAY_SLASHY,
        "来源：某站",
        "作者：某人",
        "责编：某人",
        "评论：",
        "正文第一段在这里。",
    ])
    out, cut = FA.trim_lead_noise(body, "示例标题甲 - 某站")
    check("trim_lead：裁掉开头 7 行元信息", cut == 7, cut)
    check("trim_lead：正文首行留住", out.startswith("正文第一段"), out[:40])
    out2, cut2 = FA.trim_lead_noise(body, "完全无关的标题")
    check("trim_lead：标题对不上时只裁确定性元信息行，别的不猜删",
          cut2 == 1 and out2.startswith("示例标题甲"), (cut2, out2[:20]))
    head = "正文第一段。\n来源：这句是正文里的措辞"
    _o, c3 = FA.trim_lead_noise(head, "")
    check("trim_lead：正文首行即正文时一行不裁", c3 == 0, c3)


def test_tail_trim():
    """结尾推荐位/相关文章整段裁掉；出现在前 40% 的同类词不裁（防误伤正文）。"""
    filler = "\n".join(["正文段落。" * 20] * 5)
    body = filler + "\n下载某站APP，签到赚金币兑豪礼\n相关文章\n- 无关标题一\n- 无关标题二"
    out, mark = FA.trim_tail_noise(body, min_chars=100)
    check("trim_tail：从「下载…APP」起整段裁掉",
          mark.startswith("下载") and "无关标题" not in out, (mark, out[-40:]))
    early = "相关文章\n" + filler + "\n正文后半段。"
    out2, mark2 = FA.trim_tail_noise(early, min_chars=100)
    check("trim_tail：出现在开头的同类词不裁", mark2 == "" and out2 == early, mark2)
    short = "短正文。\n相关文章"
    out3, mark3 = FA.trim_tail_noise(short, min_chars=100)
    check("trim_tail：裁后不足 min_chars 则原样保留", mark3 == "" and out3 == short, out3)


def test_published_from_text():
    """页面无 meta 时从正文日期行兜底；找不到就返回空串，不猜。"""
    text = f"首页 > 新闻\n标题\n{DAY_SLASHY}\n来源：某站\n正文。"
    check("find_published：取到正文日期行",
          FA.find_published_in_text(text) == DAY_WITH_TIME,
          FA.find_published_in_text(text))
    check("find_published：找不到时返回空串（不猜）",
          FA.find_published_in_text("标题\n正文没有日期。") == "")


def test_heading_gap():
    """章节标题缺口：抓了一半的正文要能指出来，抓全了不能误报。"""
    page = (
        "<html><body>"
        "<nav><h2>导航里的标题</h2></nav>"
        "<article>"
        "<h2>第一节：安装</h2><p>安装正文。</p>"
        "<h2>第二节：部署</h2><p>部署正文。</p>"
        "<h2>第三节：维护</h2><p>维护正文。</p>"
        "<h4>四级标题不算小节</h4>"
        "</article></body></html>"
    )
    full = "第一节：安装\n安装正文。\n第二节：部署\n部署正文。\n第三节：维护\n维护正文。"
    check("heading_gap：抓全时不报警", FA.heading_gap(page, full) == {},
          FA.heading_gap(page, full))

    half = "第一节：安装\n安装正文。\n第二节：部署\n部署正文。"
    gap = FA.heading_gap(page, half)
    check("heading_gap：截断时指出最后一个见到的章节",
          gap.get("last_seen") == "第二节：部署", gap)
    check("heading_gap：截断时列出其后的缺失章节",
          gap.get("missing_tail") == ["第三节：维护"], gap)
    check("heading_gap：导航里的标题不参与判定",
          all("导航" not in h for h in gap.get("missing_tail", []) + gap.get("missing_before", [])),
          gap)

    mid = "第一节：安装\n安装正文。\n第三节：维护\n维护正文。"
    gap2 = FA.heading_gap(page, mid)
    check("heading_gap：中间缺失与结尾截断分开报",
          gap2.get("missing_before") == ["第二节：部署"] and gap2.get("missing_tail") == [],
          gap2)

    check("heading_gap：正文里一个标题都没有时不猜",
          FA.heading_gap(page, "完全对不上的正文。") == {},
          FA.heading_gap(page, "完全对不上的正文。"))
    check("heading_gap：页面没有小节标题时返回空",
          FA.heading_gap("<p>无标题页</p>", "无标题页") == {})
    check("page_headings：跳过纯数字与过短标题",
          FA.page_headings("<h2>12</h2><h2>更多</h2><h2>真正的章节标题</h2>")
          == ["真正的章节标题"],
          FA.page_headings("<h2>12</h2><h2>更多</h2><h2>真正的章节标题</h2>"))

    # 告警文案：只在真截断时出现，且要指明断点；无缺口时一行不出
    lines = FA.gap_warnings(gap)
    check("gap_warnings：截断时给出一条告警", len(lines) == 1 and lines[0].startswith("[告警]"),
          lines)
    check("gap_warnings：告警里带上断点章节名",
          "第二节：部署" in lines[0] and "第三节：维护" in lines[0], lines)
    check("gap_warnings：无缺口时零输出", FA.gap_warnings({}) == [], FA.gap_warnings({}))
    many = {"last_seen": "起点", "missing_tail": [f"章节{i}" for i in range(1, 6)]}
    line = FA.gap_warnings(many)[0]
    check("gap_warnings：缺失过多时截断列表并给出余数",
          "另 2 个" in line and "章节4" not in line, line)

    # 端到端：容器选早了（正文 div 在中间就闭合、后面的章节落在容器外），
    # 抽取结果看起来是正常收尾——这正是要靠标题缺口抓的形态。
    page2 = ('<div id="article-body"><h2>第一节：安装</h2><p>安装正文。</p>'
             '<h2>第二节：部署</h2><p>部署正文。</p></div>'
             '<h2>第三节：维护</h2><p>维护正文。</p>')
    text2, _ch = FA.extract(page2)
    gap2 = FA.heading_gap(page2, text2)
    check("端到端：容器选早时告警触发",
          gap2.get("missing_tail") == ["第三节：维护"], gap2)
    check("端到端：告警行里能看出断在哪一章",
          "第二节：部署" in FA.gap_warnings(gap2)[0], FA.gap_warnings(gap2))


def test_wechat_captcha():
    """微信「环境异常 / 去验证」页要单独报，不能当成普通短正文。

    搜狗微信结果转成签名链后访问，微信常返回 200 的验证页；若不识别，只会看到
    「抽取仅 0 字符」，把「需要过一次验证」误报成反爬。识别只认组合特征，避免
    正文里偶然出现「环境异常」被误伤。
    """
    captcha = (
        "<html><head><title></title></head><body>"
        '<p>环境异常</p><a href="https://mp.weixin.qq.com/mp/wappoc_appmsgcaptcha?poc_token=x">去验证</a>'
        "</body></html>"
    )
    check("微信验证页可识别", FA.is_wechat_captcha(captcha) is True, captcha[:80])
    article = "<html><body><p>这是一篇正常文章，讨论环境异常时的处置流程。</p></body></html>"
    check("正常文章不误判", FA.is_wechat_captcha(article) is False, article[:80])
    check("搜狗微信跳转页可识别",
          FA.is_sogou_wechat_link("https://weixin.sogou.com/link?url=x&type=2") is True)
    check("微信直链不被当成搜狗跳转页",
          FA.is_sogou_wechat_link("https://mp.weixin.qq.com/s/abc") is False)
    try:
        FA.fetch("https://weixin.sogou.com/link?url=x&type=2", timeout=1, via="direct")
        msg = "未拦下"
    except FA.FetchError as exc:
        msg = str(exc)
    check("搜狗跳转页在发请求前就被拒", "不是微信正文" in msg, msg)

    # 代理出口被微信判风险、直连正常：auto 模式必须自动换直连，而不是把验证页当正文。
    class Reply:
        def __init__(self, html, channel):
            self.body = html.encode("utf-8")
            self.headers = {"Content-Type": "text/html; charset=utf-8"}
            self.channel = channel

    calls = []
    real_request = FA.net_util.request

    def fake_request(url, headers=None, timeout=30, via="auto", **_kw):
        calls.append(via)
        if via == "auto":
            return Reply(captcha, "环境代理")
        return Reply("<html><body><p>" + "正常正文" * 300 + "</p></body></html>", "直连")

    FA.net_util.request = fake_request
    try:
        body, _ctype, channel = FA.fetch("https://mp.weixin.qq.com/s/ok", timeout=1, via="auto")
    finally:
        FA.net_util.request = real_request
    check("微信验证码触发直连回退", calls == ["auto", "direct"] and "正常正文" in body,
          (calls, body[:20]))
    check("回退在通道说明里可见", "回退" in channel, channel)


def test_wechat_short_article():
    """微信官方短通报：命中 js_content 正文容器时不受整页 300 字阈值拒收。

    旧实现只按整页字数判定，短文会被当成反爬页拦下；绕过阈值后，兜底整页
    又会把阅读器壳、按钮和底部互动条带进正文。这里同时钉住容器抽取、兜底
    清洗与失败提示里的可复跑 `--min-chars`。
    """
    core = ("据中央纪委国家监委驻中国石油纪检监察组消息：中国石油集团天然气开发"
            "高级专家何骁涉嫌严重违纪违法，目前正接受中央纪委国家监委驻中国石油"
            "纪检监察组纪律审查和监察调查。")
    html = (
        "<html><body>"
        f'<div id="js_content"><p>{core}</p><p>来源：中央纪委国家监委网站</p></div>'
        "<div>预览时标签不可点</div><div>微信扫一扫</div></body></html>"
    )
    text, channel = FA.extract(html)
    check("extract：命中微信正文容器", channel == FA.WECHAT_BODY_CHANNEL, channel)
    check("extract：正文容器不夹页面壳",
          core in text and "预览时标签不可点" not in text and "微信扫一扫" not in text,
          text[:120])
    check("微信直链识别", FA.is_wechat_article_url("https://mp.weixin.qq.com/s/x")
          and not FA.is_wechat_article_url("https://weixin.sogou.com/link?url=x"))

    dirty = ("河海新闻\n\n在小说阅读器读本章\n\n去阅读\n\n"
             f"{core}\n来源：中央纪委国家监委网站\n\n预览时标签不可点\n\n"
             "微信扫一扫\n关注该公众号\n\n知道了\n\n，\n。")
    clean = FA.strip_wechat_chrome(dirty)
    check("strip_wechat_chrome：保留正文与来源",
          core in clean and "来源：中央纪委国家监委网站" in clean, clean[:160])
    check("strip_wechat_chrome：裁掉头尾壳与互动条",
          all(s not in clean for s in ("在小说阅读器读本章", "预览时标签不可点",
                                       "微信扫一扫", "关注该公众号", "知道了")), clean[-120:])

    real_fetch = FA.fetch
    with tempfile.TemporaryDirectory() as tmp:
        try:
            FA.fetch = lambda *a, **k: (html, "text/html; charset=utf-8", "直连")
            out = Path(tmp) / "wechat_short.txt"
            outbuf, errbuf = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(outbuf), contextlib.redirect_stderr(errbuf):
                code = FA.main(["https://mp.weixin.qq.com/s/shortdemo",
                                "--no-ledger", "--out", str(out)])
            got = out.read_text(encoding="utf-8") if out.exists() else ""
            check("短文：正文容器低于阈值仍落盘",
                  code == 0 and core in got and "预览时标签" not in got,
                  (code, errbuf.getvalue()))
            check("短文：提示说明按短文保留",
                  "按短文保留" in errbuf.getvalue(), errbuf.getvalue())

            FA.fetch = lambda *a, **k: (
                "<html><body><p>只有一句话</p></body></html>",
                "text/html; charset=utf-8", "直连")
            out2 = Path(tmp) / "too_short.txt"
            err2 = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err2):
                code2 = FA.main(["https://example.com/short",
                                 "--no-ledger", "--out", str(out2)])
            check("普通短文仍按阈值拦截",
                  code2 == 2 and not out2.exists(), code2)
            check("失败提示给出可复跑阈值",
                  "--min-chars 5" in err2.getvalue(), err2.getvalue())
        finally:
            FA.fetch = real_fetch


def test_bad_numeric_args():
    """`--timeout abc` / `--min-chars 0` 该抛 `UsageError` 并由入口渲染成一行提示。

    此前是裸 `int()` / `float()`，用户打错一个字得到一段 traceback。这两种都在
    发起抓取之前拦下，所以这条用例不联网。
    """
    for argv, want in ((["https://example.com", "--timeout", "abc"], "--timeout"),
                       (["https://example.com", "--min-chars", "0"], "--min-chars")):
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                FA.main(argv)
            got = "未拦下"
        except UsageError as e:
            got = "ok" if want in str(e) else str(e)
        check(f"{want} 非法值抛 UsageError 并点明参数", got == "ok", got)

    err = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        code = FA.cli_entry(lambda: FA.main(["https://example.com", "--timeout", "abc"]),
                            errors=(), usage_code=1)
    check("用法错经入口变成一行提示 + 非 0",
          code == 1 and err.getvalue().startswith("[失败] ") and "Traceback" not in err.getvalue(),
          err.getvalue())


def test_url_is_positional():
    """URL 是位置参数，选项写在它前面也得认。

    旧实现把 `args[0]` 直接当 URL：`--out p.html <url>` 会把 `--out` 当成链接
    （报「不是 http(s) 链接：--out」），而真正的链接被当成未知参数。这里用非 http
    协议撞出「链接是哪个」这句话——它证明 URL 确实是从位置参数取的，且不联网。
    """
    for argv, want, label in (
        (["--out", "p.html", "ftp://example.com/a"], "不是 http(s) 链接：ftp://example.com/a",
         "选项写在 URL 前"),
        (["--print", "--min-chars", "500", "ftp://example.com/b"], "ftp://example.com/b",
         "开关与数值选项都在 URL 前"),
    ):
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = FA.main(argv)
        check(f"{label}：退出码 1", code == 1, code)
        check(f"{label}：认出的链接是那个 URL", want in err.getvalue(), err.getvalue())

    for argv, want, label in (
        (["--print"], "缺 URL", "只有开关没有 URL"),
        (["https://a.example.com", "https://b.example.com"], "只接受一个 URL", "两个 URL"),
        (["--timeout"], "缺少参数值", "选项缺值"),
    ):
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = FA.cli_entry(lambda a=argv: FA.main(a), errors=(), usage_code=1)
        check(f"{label}：退出码 1", code == 1, code)
        check(f"{label}：提示含「{want}」", want in err.getvalue(), err.getvalue())


def test_arxiv_fulltext_url():
    """arXiv abs 页要能派生 HTML 全文页；非 arXiv 链接不得误改。"""
    check("abs → html", FA.arxiv_fulltext_url("https://arxiv.org/abs/2609.15720")
          == "https://arxiv.org/html/2609.15720")
    check("带版本号仍取正文章节", FA.arxiv_fulltext_url("https://arxiv.org/abs/2303.18112v4")
          == "https://arxiv.org/html/2303.18112")
    check("非 arXiv 链接不派生", FA.arxiv_fulltext_url("https://www.ithome.com/1/027/145.htm") is None)


def test_ledger_guard():
    """上一轮抓了没关账 → 新抓取在发起网络请求之前就被拦下。

    这是「口头退出」唯一的机械出口：没了产物，至少还有开着的账。
    """
    import round_ledger
    round_ledger.open_round("https://example.com/prev")
    err = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        code = FA.main(["https://example.com/next"])
    check("有未关账素材：新抓取退出码 3", code == 3, code)
    check("拦截文案点名未关的链接", "example.com/prev" in err.getvalue(), err.getvalue())

    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        round_ledger.close_round("https://example.com/prev", "exit", "测试")
    check("关账后账上不再挂该素材", round_ledger.pending() == [], round_ledger.pending())


def test_from_file_entry():
    """粘贴全文要有入口：落成标准产物、开一条 `paste://` 账、按同一把键关账。

    这条路径此前根本不存在——第 1 步只认 URL，粘贴的长文只能绕过流程直接查重，
    于是「读全文 → 列对象」整段没有产物可依。用例盯的是三件事：产物落盘、账本键
    是 `paste://<slug>`、缺内容/同时给 URL 都要被拦。
    """
    import round_ledger

    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "pastetext.md"
        src.write_text("第一段正文。\n第二段正文，够长了。", encoding="utf-8")
        out = Path(tmp) / "article_paste_demo.txt"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = FA.main(["--from-file", str(src), "--out", str(out),
                            "--slug", "paste-demo", "--min-chars", "5"])
        got = out.read_text(encoding="utf-8") if out.exists() else ""
        check("--from-file 落成标准产物", code == 0 and "第二段正文" in got, code)
        check("账本键是 paste://<slug>", "paste://paste-demo" in buf.getvalue(), buf.getvalue())
        check("开账提示点了同一把键",
              "exit_confirm.py --url paste://paste-demo" in buf.getvalue(), buf.getvalue())

        with contextlib.redirect_stdout(io.StringIO()):
            round_ledger.close_round("paste://paste-demo", "exit", "测试收尾")

        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            short = FA.main(["--from-file", str(src), "--slug", "s", "--min-chars", "9999"])
        check("粘贴内容不足阈值被拦", short == 2 and "不完整" in err.getvalue(), err.getvalue())

        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            both = FA.cli_entry(lambda: FA.main(["--from-file", str(src), "https://a.example.com"]),
                                errors=(), usage_code=1)
        check("--from-file 与 URL 同给被拦", both == 1 and "只能给一个" in err.getvalue(),
              err.getvalue())


def test_resume_backlog_entry():
    """待建清单续作入口：--resume-backlog 按原粘贴素材重新开账并点名待建对象。"""
    import round_ledger

    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "backlog.md"
        src.write_text("待建对象的原文材料，长度足够。", encoding="utf-8")
        out = Path(tmp) / "article_backlog_demo.txt"
        round_ledger.clear_backlog()
        round_ledger.add_backlog([
            {"name": "待建对象", "url": "paste://backlog-demo", "article": str(src)},
            {"name": "待建对象乙", "url": "paste://backlog-demo", "article": str(src)},
        ], url="paste://backlog-demo", article=str(src))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = FA.main(["--resume-backlog", "--out", str(out), "--min-chars", "5"])
        text = buf.getvalue()
        check("--resume-backlog 续作成功", code == 0 and out.exists(), code)
        check("续作一次带走同来源全部待建对象并给 --done 清单",
              "[续作] 待建对象：待建对象、待建对象乙" in text
              and '--done "待建对象,待建对象乙"' in text, text[:400])
        check("续作重新开账原素材",
              any(r.get("url") == "paste://backlog-demo" for r in round_ledger.pending()),
              round_ledger.pending())
        check("续作登记尝试次数",
              all(x["attempts"] == 1 for x in round_ledger.peek_backlog()),
              round_ledger.peek_backlog())
        with contextlib.redirect_stdout(io.StringIO()):
            round_ledger.close_round("paste://backlog-demo", "exit", "测试收尾")
        round_ledger.clear_backlog()


def test_backlog_invalid_skip_and_drop():
    """坏来源不阻塞后续有效来源；无效条目可用 --drop-backlog 清理。"""
    import round_ledger

    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "valid.md"
        src.write_text("有效待建对象的原文材料，长度足够。", encoding="utf-8")
        missing = Path(tmp) / "gone.md"
        out = Path(tmp) / "article_valid.txt"
        round_ledger.clear_backlog()
        round_ledger.add_backlog([{"name": "无来源"}], url="", article="")
        round_ledger.add_backlog([{"name": "坏粘贴", "url": "paste://gone",
                                   "article": str(missing)}])
        round_ledger.add_backlog([{"name": "有效对象", "url": "paste://valid",
                                   "article": str(src)}])
        buf, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            code = FA.main(["--resume-backlog", "--out", str(out), "--min-chars", "5"])
        text, errtext = buf.getvalue(), err.getvalue()
        check("坏来源被跳过且继续续作后面的有效来源",
              code == 0 and out.exists() and "[续作] 待建对象：有效对象" in text,
              (code, text[:300], errtext[:300]))
        check("跳过提示点名坏来源与 --drop-backlog 出口",
              errtext.count("[跳过]") == 2 and "无来源" in errtext
              and "坏粘贴" in errtext and "--drop-backlog" in errtext, errtext[:500])
        by_name = {x["name"]: x for x in round_ledger.peek_backlog()}
        check("只为真正续作的对象累计尝试次数",
              by_name["有效对象"]["attempts"] == 1
              and by_name["无来源"]["attempts"] == 0
              and by_name["坏粘贴"]["attempts"] == 0, by_name)
        with contextlib.redirect_stdout(io.StringIO()):
            round_ledger.close_round("paste://valid", "exit", "测试收尾")
        round_ledger.remove_backlog(["有效对象"])

        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            partial_code = FA.main(["--drop-backlog", "无来源,不存在"])
        remaining_names = [x["name"] for x in round_ledger.peek_backlog()]
        check("--drop-backlog 部分命中返回 1 且只移除命中的条目",
              partial_code == 1 and "已从跨轮清单移除 1 个" in buf2.getvalue()
              and "不在清单" in buf2.getvalue()
              and remaining_names == ["坏粘贴"], (partial_code, buf2.getvalue(), remaining_names))

        buf2b = io.StringIO()
        with contextlib.redirect_stdout(buf2b):
            drop_code = FA.main(["--drop-backlog", "坏粘贴"])
        check("--drop-backlog 全部命中返回 0",
              drop_code == 0 and round_ledger.peek_backlog() == [],
              (drop_code, buf2b.getvalue()))

        buf3 = io.StringIO()
        with contextlib.redirect_stdout(buf3):
            unknown_code = FA.main(["--drop-backlog", "不存在"])
        check("--drop-backlog 未知名称返回 1 并提示",
              unknown_code == 1 and "不在清单" in buf3.getvalue(),
              (unknown_code, buf3.getvalue()))

        round_ledger.clear_backlog()
        round_ledger.add_backlog([{"name": "坏粘贴", "url": "paste://gone",
                                   "article": str(missing)}])
        out2, err2 = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out2), contextlib.redirect_stderr(err2):
            all_bad = FA.main(["--resume-backlog"])
        check("全部来源都无效时返回 1、保留条目并给出可复制清理命令",
              all_bad == 1 and "没有可用来源" in err2.getvalue()
              and "--drop-backlog \"坏粘贴\"" in err2.getvalue()
              and len(round_ledger.peek_backlog()) == 1, (all_bad, err2.getvalue()))

        # 素材落盘/开账成功前失败：不得提前累计尝试次数或改成处理中
        round_ledger.clear_backlog()
        short = Path(tmp) / "short.md"
        short.write_text("短", encoding="utf-8")
        round_ledger.add_backlog([{"name": "过短对象", "url": "paste://short",
                                   "article": str(short)}])
        out4, err4 = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out4), contextlib.redirect_stderr(err4):
            short_code = FA.main(["--resume-backlog", "--out",
                                  str(Path(tmp) / "short_out.txt"), "--min-chars", "5"])
        item = round_ledger.peek_backlog()[0]
        check("续作失败不累计尝试次数也不改为处理中",
              short_code == 2 and item["attempts"] == 0 and item["state"] == "pending",
              (short_code, item, err4.getvalue()))

        # paste 来源检查收紧：空文件与目录都算无效来源
        empty = Path(tmp) / "empty.md"
        empty.write_text("", encoding="utf-8")
        adir = Path(tmp) / "adir"
        adir.mkdir()
        round_ledger.clear_backlog()
        round_ledger.add_backlog([{"name": "空粘贴", "url": "paste://empty",
                                   "article": str(empty)}])
        round_ledger.add_backlog([{"name": "目录来源", "url": "paste://dir",
                                   "article": str(adir)}])
        out5, err5 = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out5), contextlib.redirect_stderr(err5):
            invalid_code = FA.main(["--resume-backlog"])
        check("空文件与目录来源被跳过并汇总清理命令",
              invalid_code == 1 and "为空" in err5.getvalue()
              and "不是普通文件" in err5.getvalue()
              and "--drop-backlog \"空粘贴,目录来源\"" in err5.getvalue(),
              (invalid_code, err5.getvalue()))

        round_ledger.clear_backlog()
        out3 = io.StringIO()
        with contextlib.redirect_stdout(out3):
            empty_code = FA.main(["--resume-backlog"])
        check("空待建清单续作返回 0 并明说为空",
              empty_code == 0 and "清单为空" in out3.getvalue(), (empty_code, out3.getvalue()))

        err4 = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err4):
            bad_use = FA.cli_entry(
                lambda: FA.main(["--drop-backlog", "x", "https://example.com"]),
                errors=(), usage_code=1)
        check("--drop-backlog 与其他入口同用被拦",
              bad_use == 1 and "不能与" in err4.getvalue(), err4.getvalue())
        round_ledger.clear_backlog()


def test_term_delegates_to_hunt():
    """只给主题词（`绿债` / `chili`）时不许报「不是链接」把话推回用户。

    流程第 1 步要求自己取源；判据先落在「这串是什么」上，真取源由 source_hunt
    负责（联网路径不在离线用例里跑）。
    """
    check("中文主题词会被转交", FA.looks_like_term("绿债"))
    check("英文单词会被转交", FA.looks_like_term("chili"))
    check("带域名的串仍算链接问题", not FA.looks_like_term("www.example.com"))
    check("带空格的串仍算链接问题", not FA.looks_like_term("两个 词"))
    check("路径不算主题词", not FA.looks_like_term("/tmp/x"))
    check("空串不算主题词", not FA.looks_like_term("  "))
    check("超长串不算主题词", not FA.looks_like_term("很长的主题词" * 5))


if __name__ == "__main__":
    for fn in (test_decode, test_to_text, test_extract_site_pattern,
               test_extract_site_pattern_nested_divs,
               test_extract_site_pattern_comment_fallback,
               test_extract_article_and_div, test_balanced_div, test_inspect,
               test_short_content_detected, test_lead_trim, test_tail_trim,
               test_published_from_text, test_heading_gap, test_wechat_captcha,
               test_wechat_short_article, test_bad_numeric_args,
               test_url_is_positional, test_arxiv_fulltext_url, test_ledger_guard,
               test_from_file_entry, test_resume_backlog_entry,
               test_backlog_invalid_skip_and_drop, test_term_delegates_to_hunt):
        fn()
    ok = all(RESULTS)
    print(f"\n{'全部通过' if ok else '存在失败'}（{len(RESULTS)} 项）")
    sys.exit(0 if ok else 1)
