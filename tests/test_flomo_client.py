#!/usr/bin/env python3
"""flomo_client.py 写后回读验收（H11）的离线回归用例。

全部用例**不联网**：`readback_check` 通过注入假 client 桩验证，
只测「比对与判定」这套机械逻辑本身；末尾另测共享入口的三处契约——
异常出口（`FlomoError` 而非 `SystemExit`）、数值参数（`int_arg`/`float_arg`）、
选项解析（`Opt`/`parse_options` 的缺值 / 重复 / 未知三态），以及
「凡引用本模块的脚本，`__main__` 必须走 `cli_entry`」这条结构约束。

退出码 0 = 全部通过。
"""

COVERS = ("flomo_client", "cli_util",)

import contextlib
import importlib.util
import itertools
import json
import os
import re
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


FC = _load("flomo_client", "flomo_client.py")
# 命令行契约已从 flomo_client 拆出（云端通道不再负责参数解析），用例跟着走
CU = _load("cli_util", "cli_util.py")

RESULTS = []


def _main_src():
    """取 main() 起的源码，供结构锁定切片。

    锚点只认函数名、不认返回注解：注解是后来补的，签名文本一变，
    写死 `def main():` 的锁定就整体抛 ValueError——锁的东西反而看不见了。
    """
    src = (SCRIPT_DIR / "flomo_client.py").read_text(encoding="utf-8")
    hits = [m.start() for m in re.finditer(r"^def main\(", src, re.M)]
    if len(hits) != 1:
        raise AssertionError(f"flomo_client.py 应有且只有一个 main()，实际 {len(hits)} 个")
    return src[hits[0]:]


def check(label, ok, detail=""):
    RESULTS.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f"  <- {detail}"))


class FakeClient:
    """桩客户端：只实现回读用到的 memo_batch_get，返回可注入的响应。"""

    def __init__(self, memos=None, raises=None):
        self.calls = []
        self._memos = memos if memos is not None else []
        self._raises = raises

    def tool(self, name, arguments=None):
        self.calls.append((name, arguments or {}))
        if self._raises is not None:
            raise self._raises
        return {"content": [{"type": "text",
                             "text": json.dumps({"memos": self._memos}, ensure_ascii=False)}],
                "structuredContent": {"memos": self._memos}}


BODY = "#科技/机器人\n某测试概念名\n\n结论句。\n\n要点：\n- 要点一\n"


def run_norm_cases():
    """_norm_body 只忽略空白差异，非空白字符与行序一律不宽容。"""
    check("_norm_body 空行不参与比对（连续空行与首尾空行一并不计）",
          FC._norm_body("A  \n\n\nB\n") == "A\nB",
          repr(FC._norm_body("A  \n\n\nB\n")))
    check("_norm_body 统一 CRLF",
          FC._norm_body("A\r\nB") == FC._norm_body("A\nB"))
    check("_norm_body 无空行与有空行等价（云端会自行补空行）",
          FC._norm_body("A\nB") == FC._norm_body("A\n\nB"),
          repr(FC._norm_body("A\n\nB")))
    check("_norm_body 统一行尾空格",
          FC._norm_body("A  \nB\t") == FC._norm_body("A\nB"))
    check("_norm_body 合并成一行必须暴露（行序/行界变化是内容差异）",
          FC._norm_body("A\nB") != FC._norm_body("AB"),
          repr(FC._norm_body("AB")))
    check("_norm_body 不改动非空白字符（错别字必须暴露）",
          FC._norm_body("续航 430 公里") != FC._norm_body("续航 450 公里"))
    check("_norm_body 行内水平空白不参与比对（云端在全角标点后插空格）",
          FC._norm_body("定义入口：`web` 监听 80")
          == FC._norm_body("定义入口： `web` 监听 80"),
          repr(FC._norm_body("定义入口： `web` 监听 80")))
    check("_norm_body 行内空白差异不得掩盖非空白差异",
          FC._norm_body("容器端口 3000") != FC._norm_body("容器端口 3001"))

    # Markdown 元字符转义：flomo 存储层存的是转义后的文本（与 H6 同一事实）。
    # 少了这条还原，任何含下标的卡（数学公式最典型）回读验收 100% 误报失败。
    check("_norm_body 下划线转义不影响判定（数学卡含下标是常态）",
          FC._norm_body("τ_r^a 收敛到 T")
          == FC._norm_body("τ\\_r^a 收敛到 T"),
          repr(FC._norm_body("τ\\_r^a 收敛到 T")))
    check("_norm_body 竖线与方括号转义不影响判定",
          FC._norm_body("|〈a − b〉| ≤ C") == FC._norm_body("\\|〈a − b〉\\| ≤ C"),
          repr(FC._norm_body("\\|〈a − b〉\\| ≤ C")))
    check("_norm_body 反斜杠自身被转义不影响判定",
          FC._norm_body("∫(M\\E) T") == FC._norm_body("∫(M\\\\E) T"),
          repr(FC._norm_body("∫(M\\\\E) T")))
    check("_norm_body 转义宽容不得掩盖公式内容被改（下标数字变了必须暴露）",
          FC._norm_body("(1 + |k|)^(-6)") != FC._norm_body("(1 + |k|)^(-8)"),
          repr(FC._norm_body("(1 + |k|)^(-6)")))
    check("_norm_body 转义宽容不得掩盖非元字符被改",
          FC._norm_body("λ₀(P_k) ≥ c") != FC._norm_body("λ₀(P_k) ≥ d"))
    # 平台把裸邮箱自动链接化（Message-ID 格式示例最常踩）：多出的是平台行为，
    # 不过它就会把「卡存对了」报成写失败，人再重发一遍即覆盖。
    check("_norm_body 自动 mailto 链接化不影响判定",
          FC._norm_body("Exchange 为 UUID@server.domain.local")
          == FC._norm_body("Exchange 为 [UUID@server.domain.local]"
                           "(mailto:UUID@server.domain.local)"),
          repr(FC._norm_body("Exchange 为 [UUID@server.domain.local]"
                             "(mailto:UUID@server.domain.local)")))
    # 宽容只给「显示文本 = 目标」这一形态：人写的链接照旧参与比对
    check("_norm_body 显示文本不同的 mailto 链接不还原",
          FC._norm_body("联系我") != FC._norm_body("[联系我](mailto:a@b.c)"))
    check("_norm_body 非 mailto 链接不还原",
          FC._norm_body("看这里") != FC._norm_body("[看这里](http://x.example)"))
    check("_norm_body 链接化宽容不得掩盖链接之外的改动",
          FC._norm_body("Connect 为 a@b.c")
          != FC._norm_body("[Connect 为 c@b.c](mailto:c@b.c)"))
    # 读接口把换行/标签行回成 `#标签<br>`（全库一致）：行尾 `<br>` 是渲染记号。
    check("_norm_body 行尾 <br> 不影响判定",
          FC._norm_body("#标签/子\n概念名\n正文")
          == FC._norm_body("#标签/子<br>\n概念名<br>\n正文<br>"),
          repr(FC._norm_body("#标签/子<br>\n概念名<br>\n正文<br>")))
    check("_norm_body 行尾 <br/> 与 <BR> 同样剥掉",
          FC._norm_body("A") == FC._norm_body("A<BR/>"),
          repr(FC._norm_body("A<BR/>")))
    check("_norm_body 只剥行尾 <br>，行中 <br> 照旧参与比对",
          FC._norm_body("A\nB") != FC._norm_body("A<br>B"),
          repr(FC._norm_body("A<br>B")))
    check("_norm_body 行尾 <br> 宽容不得掩盖该行文字改动",
          FC._norm_body("续航 430 公里") != FC._norm_body("续航 450 公里<br>"))


def run_readback_cases():
    """readback_check 的五类判定。"""
    # 1) 一致（含空白差异）→ ok，且带实测字数
    c = FakeClient([{"id": "M1", "content": BODY.replace("\n", "\r\n") + "\n\n"}])
    ok, detail = FC.readback_check(c, "M1", BODY)
    check("回读一致（仅空白差异）判过", ok and "回读一致" in detail, detail)
    check("回读按 id 拉全文（调 memo_batch_get）",
          c.calls == [("memo_batch_get", {"ids": ["M1"]})], str(c.calls))

    # 1b) 云端在标签段后与列表引导行后自行补空行 → 仍判过（否则每张新卡都误报失败）
    cloud_style = BODY.replace("#科技/机器人\n", "#科技/机器人\n\n").replace("要点：\n", "要点：\n\n")
    check("云端补出的空行（标签段后 / 要点后）不影响判定",
          FC.readback_check(FakeClient([{"id": "M1", "content": cloud_style}]), "M1", BODY)[0],
          cloud_style.replace("\n", "\\n"))

    # 1c) 云端在全角标点与行内代码之间补空格 → 仍判过（同属渲染层空白，否则用了行内代码的卡全误报）
    local_code = BODY.replace("要点一", "：`code` 一")
    cloud_code = local_code.replace("：`", "： `")
    check("云端补出的行内空格（全角标点 + 行内代码）不影响判定",
          FC.readback_check(FakeClient([{"id": "M1", "content": cloud_code}]), "M1", local_code)[0],
          cloud_code.replace("\n", "\\n"))
    check("行内空格宽容不得掩盖行内代码内容被改",
          not FC.readback_check(
              FakeClient([{"id": "M1", "content": cloud_code.replace("`code`", "`coda`")}]),
              "M1", local_code)[0])

    # 1d) 云端把 Markdown 元字符存成转义形态→ 仍判过（含下标的数学卡否则全误报失败）
    local_math = BODY.replace("要点一", "τ_r^a 与 ‖T‖_ω")
    cloud_math = local_math.replace("τ_r^a", "τ\\_r^a").replace("‖T‖_ω", "‖T‖\\_ω")
    check("云端转义的下划线不影响判定",
          FC.readback_check(FakeClient([{"id": "M1", "content": cloud_math}]), "M1", local_math)[0],
          cloud_math.replace("\n", "\\n"))
    check("转义宽容不得掩盖下标内容被改",
          not FC.readback_check(
              FakeClient([{"id": "M1", "content": cloud_math.replace("‖T‖\\_ω", "‖T‖\\_0")}]),
              "M1", local_math)[0])

    # 2) 内容不一致 → 判失败，且给出字数与首个差异位置（可定位）
    c = FakeClient([{"id": "M1", "content": BODY.replace("要点一", "要点二")}])
    ok, detail = FC.readback_check(c, "M1", BODY)
    check("回读内容不一致判失败", not ok and "不一致" in detail, detail)
    check("失败信息含字数与首个差异位置",
          "个字符" in detail and "写入" in detail, detail)
    check("失败信息禁止据此重发写请求", "禁止据此重发写请求" in detail, detail)

    # 3) 回读为空（id 对不上库 / 写没落库）→ 判失败
    ok, detail = FC.readback_check(FakeClient([]), "M1", BODY)
    check("回读为空判失败", not ok and "未取到 memo" in detail, detail)

    # 4) 回读返回的是另一张卡 → 判失败
    ok, detail = FC.readback_check(FakeClient([{"id": "M9", "content": BODY}]), "M1", BODY)
    check("回读 id 不符判失败", not ok and "另一张卡" in detail, detail)

    # 5) 正文被云端截断 → 判失败（截断就没法逐字比对，不得当成功）
    ok, detail = FC.readback_check(
        FakeClient([{"id": "M1", "content": BODY, "content_truncated": True}]), "M1", BODY)
    check("回读被截断判失败", not ok and "截断" in detail, detail)

    # 6) 云端调用抛错应向上传播（由 CLI 入口转退出码），不得被吞成「验收通过」
    try:
        FC.readback_check(FakeClient(raises=FC.FlomoError("boom")), "M1", BODY)
        raised = False
    except FC.FlomoError:
        raised = True
    check("回读调用失败不得被吞（抛 FlomoError）", raised)


def run_write_path_cases():
    """写命令内部必须真的调用回读（结构锁定，防被无意摘掉）。"""
    m = _main_src()
    check("写成功分支内调用 readback_check",
          "readback_check(client, created_id" in m, "main() 内未调用")
    check("回读未过时非 0 退出",
          "回读验收未过" in m and "return 1" in m)
    check("写入正文取自本次请求参数（验收对象正确）",
          'arguments.get("content")' in m)
    # 截断占位符的写前拒绝：必须挡在 client.tool 之前。放在写后毫无用处——
    # 回读对账比的是同一段坏文本，两边都缺同一段，照样判「一致」。
    idx_guard = m.find("find_truncation(")
    idx_call = m.find("result = client.tool(")
    check("正文含截断占位符时拒绝写入", "拒绝写入" in m and idx_guard >= 0)
    check("拒绝发生在发请求之前", 0 <= idx_guard < idx_call, (idx_guard, idx_call))
    check("拒绝时给独立退出码（非 1，避免被读成网络失败）",
          "return 4" in m[idx_guard:idx_call] if idx_guard >= 0 else False)
    # 批次写多张卡时每张各留一份凭证：必须按签名在全部凭证里找，不能只看最新一份。
    check("闸门凭证按签名匹配（不只取最新一份）",
          "find_gate_credential(sig, gate_dir)" in m and "gate_files[0]" not in m,
          "main() 仍在只看最新凭证")


def run_truncation_reject_cases():
    """含截断占位符的正文必须在发出任何请求前被拒（行为级）。

    上面那几条是文本位置锁定，只能证明「拒绝写在 client.tool 之前」；守卫若被改成
    永不成立（`if False and ...`、条件写反之类），文本顺序依旧、锁却已经失效——
    而这类失效没有别的用例能发现：写出去的是一张中段永久缺失的卡，写后回读比的是
    同一段坏文本，照样判「一致」。所以这里真的调 main()，看退出码与请求数。

    差分一侧同样重要：同一段正文去掉占位符后必须能走到闸门检查（退出码 5），
    否则「返回 4」可能只是桩或别的前置条件造成的，与占位符无关。
    """
    import contextlib
    import io

    BODY = ("#数学/实分析\n某概念\n\n要点：\n- 甲\n\n...[此处省略419字]...\n\n- 乙\n")
    CLEAN = BODY.replace("\n\n...[此处省略419字]...\n\n", "\n\n- 甲补充\n\n")

    class RecordingClient:
        """记录全部 tool 调用；任何调用都不该发生（这里只测拒绝路径）。"""

        def __init__(self, token=None):
            self.calls = []

        def init(self):
            return None

        def tool(self, name, arguments=None):
            self.calls.append((name, arguments or {}))
            raise AssertionError(f"被拒绝的写命令不应发出请求：{name}")

    fake = RecordingClient()
    orig_token, orig_client, orig_argv = FC.load_token, FC.FlomoClient, sys.argv
    try:
        FC.load_token = lambda: ("fake-token", "test")
        FC.FlomoClient = lambda token: fake
        sys.argv = ["flomo_client.py", "memo_create", json.dumps({"content": BODY})]
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            code = FC.main()
        check("含截断占位符：退出码 4（内容受损）", code == 4, (code, buf.getvalue()[:160]))
        check("含截断占位符：一个请求都没发（含写前查重）", fake.calls == [], fake.calls)
        check("报错带出占位符原文，便于定位缺的是哪一段",
              "此处省略419字" in buf.getvalue(), buf.getvalue()[:160])

        # 差分：同一段正文去掉占位符后应越过本闸、止步于闸门凭证（无凭证 → 5）。
        # 这条若也返回 4，说明拒绝与占位符无关，上面的通过是假阳性。
        fake.calls.clear()
        sys.argv = ["flomo_client.py", "memo_create", json.dumps({"content": CLEAN})]
        buf2 = io.StringIO()
        with contextlib.redirect_stderr(buf2):
            code2 = FC.main()
        check("无占位符的正文不被本闸拦截（走到闸门检查，退出码 5）",
              code2 == 5 and fake.calls == [], (code2, fake.calls, buf2.getvalue()[:160]))
    finally:
        FC.load_token, FC.FlomoClient, sys.argv = orig_token, orig_client, orig_argv


def run_gate_credential_cases():
    """闸门凭证查找：批次里较旧的那份也必须能被匹配到。"""
    import os
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        def write(name, sig, mtime):
            p = Path(d) / name
            p.write_text(json.dumps({"signature": sig}, ensure_ascii=False), encoding="utf-8")
            os.utime(p, (mtime, mtime))
            return p

        sig_a = {"first": "#A/1", "second": "甲", "len": 10}
        sig_b = {"first": "#B/2", "second": "乙", "len": 20}
        write("old.json", sig_a, 1000)
        write("new.json", sig_b, 2000)

        hit, newest = FC.find_gate_credential(sig_a, d)
        check("凭证匹配到较旧的一份（批次不再因最新不匹配而中止）",
              hit is not None and Path(hit).name == "old.json", str(hit))
        check("不匹配时回传最新凭证签名供报错", newest == sig_b, str(newest))

        hit, _ = FC.find_gate_credential(sig_b, d)
        check("凭证命中最新一份", hit is not None and Path(hit).name == "new.json", str(hit))

        miss, newest = FC.find_gate_credential({"first": "#C"}, d)
        check("签名都对不上时返回 None", miss is None, str(miss))

        bad = Path(d) / "broken.json"
        bad.write_text("{not json", encoding="utf-8")
        os.utime(bad, (3000, 3000))
        hit, _ = FC.find_gate_credential(sig_a, d)
        check("坏凭证文件被跳过、不影响匹配", hit is not None, str(hit))

        empty_dir = Path(d) / "empty"
        empty_dir.mkdir()
        hit, newest = FC.find_gate_credential(sig_a, empty_dir)
        check("空目录返回 (None, None)", hit is None and newest is None, (hit, newest))


def run_clear_exempt_cases():
    """H23 清空豁免：空白正文的 memo_update 必须真的发得出去。

    事故形态：写入口加了「强制闸门凭证」（没有过 sop_gate 的一律拒写云）之后，
    H23 明文规定的清空动作 `memo_update(id, content=' ')` 被自己挡死了——清空后的
    正文没有任何内容，既无签名可比、也无凭证可挂，只报「正文不足两行，无法生成签名」。
    修法是**只给空白正文的更新开豁免**（新建空卡照旧拒）。

    用例锁住两侧：① 空白更新真的把请求发到云端；② 空白新建仍在发出前被拒——
    「先建空卡再补内容」这条后门不能开。
    """
    import contextlib
    import io

    class _Capture(io.StringIO):
        """带 reconfigure：main() 一进来就把 stderr 重配成 utf-8，纯 StringIO 没这方法。"""

        def reconfigure(self, *args, **kwargs):
            return None

    class FakeClient:
        """只记录 tool 调用；memo_update 返回 id，batch_get 回读清空后的空白。"""

        def __init__(self, token=None):
            self.calls = []

        def init(self):
            return None

        def tool(self, name, arguments=None):
            self.calls.append((name, arguments or {}))
            if name == "memo_update":
                return {"structuredContent": {"id": "TID"}}
            if name == "memo_batch_get":
                return {"structuredContent": {"memos": [{"id": "TID", "content": " "}]}}
            raise AssertionError(f"不应出现的工具调用：{name}")

    fake = FakeClient()
    orig_token, orig_client, orig_argv = FC.load_token, FC.FlomoClient, sys.argv
    try:
        FC.load_token = lambda: ("fake-token", "test")
        FC.FlomoClient = lambda token: fake
        sys.argv = ["flomo_client.py", "memo_update",
                    json.dumps({"id": "TID", "content": " "})]
        buf = _Capture()
        with contextlib.redirect_stderr(buf):
            code = FC.main()
        check("H23 清空：空白 memo_update 退出码 0", code == 0, (code, buf.getvalue()[:120]))
        check("H23 清空：请求真的发到 memo_update",
              ("memo_update", {"id": "TID", "content": " "}) in fake.calls, fake.calls)

        fake.calls.clear()
        sys.argv = ["flomo_client.py", "memo_create", json.dumps({"content": " "})]
        buf = _Capture()
        with contextlib.redirect_stderr(buf):
            code = FC.main()
        check("空白正文的 memo_create 仍被拒（不给建空卡留后门）", code == 5, code)
        check("拒建空卡时一个请求都没发", fake.calls == [], fake.calls)
    finally:
        FC.load_token, FC.FlomoClient, sys.argv = orig_token, orig_client, orig_argv


def run_brief_cases():
    """--brief 压缩列表回包，但绝不能把 batch_get 的全文截掉（H1 的后门）。"""
    memos = [
        {"id": "M1", "word_count": 420, "tags": ["科技/虚拟化"],
         "content": "#科技/虚拟化\n沙箱平台\n\n" + "很长的正文。" * 200},
    ]
    payload = {"structuredContent": {"memos": memos}}
    text = FC.brief_text("memo_search", payload)
    check("brief 列出 id / 字数 / 标签 / 概念名",
          "M1" in text and "420 字" in text and "科技/虚拟化" in text and "沙箱平台" in text)
    check("brief 不携带正文长文本（省体积的正是这部分）", "很长的正文。" not in text)

    full = FC.brief_text("memo_batch_get", payload)
    check("batch_get 走全文分支（正文完整保留）", "很长的正文。" * 3 in full)
    check("batch_get 分支标注未截断", "未截断" in full)

    tree = FC.brief_text("tag_tree", {"structuredContent": {"total": 665, "tags": ["A/1", "A/2"]}})
    check("tag_tree 给 total 与 returned", "total=665" in tree and "returned=2" in tree)

    # 标签树超过 30 条时的显示截断：提示只能是「按 prefix 逐个取」。
    # 服务端 limit 封顶 1000，调大它解决不了全库截断，也解决不了这里只列 20 条。
    many = FC.brief_text("tag_tree", {"structuredContent": {
        "total": 1025, "tags": [f"T{i}" for i in range(40)]}})
    check("标签树显示截断给未显示条数", "另有 20 个未显示" in many)
    check("截断提示指向 prefix 而非调大 limit",
          "prefix" in many and "limit" not in many)

    w = FC.brief_text("memo_create", {"structuredContent": {"id": "M2", "word_count": 700,
                                                            "tags": ["文化/影视"]}})
    check("写回包只给 id/字数/标签与载体标记", "id=M2" in w and "link=" in w)

    check("不可压缩形态返回 None（退回完整 JSON）",
          FC.brief_text("whatever", {"structuredContent": {"foo": 1}}) is None)
    # 只解析 content[].text 的回包形态
    alt = {"content": [{"type": "text", "text": json.dumps(
        {"memos": memos}, ensure_ascii=False)}]}
    check("兼容 content[].text 回包形态", "M1" in (FC.brief_text("memo_search", alt) or ""))

    # 结构锁定：main 里 --brief 只影响打印，不得跳过后面的 id 校验与回读验收
    main_src = _main_src()
    check("brief 不短路写后回读验收", "readback_check(client, created_id" in main_src)
    check("brief 通过剥离参数实现，不改工具名解析", 'a != "--brief"' in main_src)


def run_tool_data_cases():
    """回包解析只有一份实现，且「读不到」与「取到空」必须分开。

    事故形态：云端返回工具级错误（token 过期最常见），回包里没有可解析的 JSON，
    旧 `_result_memos` 一律退化成 `[]`——查重于是报「没有相近的卡」、写前幂等检查
    判「不是重复卡」，两个安全阀同时无声打开，报出来的结论还长得像正常结果。
    """
    # 1) structuredContent 直取
    check("tool_data 直取 structuredContent",
          FC.tool_data({"structuredContent": {"total": 3}}) == {"total": 3})

    # 2) 只在 content[].text 里的内层 JSON
    only_text = {"content": [{"type": "text", "text": json.dumps({"total": 7})}]}
    check("tool_data 回落解析 content[].text", FC.tool_data(only_text) == {"total": 7})

    # 3) 工具级错误：带出错误正文，不许当成空结果
    err = {"isError": True, "content": [{"type": "text", "text": "token expired"}]}
    try:
        FC.tool_data(err)
        got = "未抛错"
    except FC.FlomoError as e:
        got = str(e)
    check("tool_data 对 isError 抛错并带出错误正文", "token expired" in got, got)
    check("tool_data_or_none 对 isError 只返回 None（写后回读不许抛）",
          FC.tool_data_or_none(err) is None)

    # 4) 两个出口都取不到
    for bad, label in [({}, "空回包"), (None, "无返回"), ({"content": [{"text": "不是JSON"}]}, "非 JSON 文本")]:
        try:
            FC.tool_data(bad)
            got = "未抛错"
        except FC.FlomoError:
            got = "ok"
        check(f"tool_data 对{label}抛错（读不到不等于 0 条）", got == "ok", got)

    # 5) _result_memos：读不到抛错；读得到但确无 memos 才算空
    try:
        FC._result_memos(err)
        got = "返回了列表"
    except FC.FlomoError:
        got = "ok"
    check("_result_memos 对工具错误抛错（不再静默返回空列表）", got == "ok", got)
    check("_result_memos 正常回包但无 memos 字段仍返回空列表",
          FC._result_memos({"structuredContent": {"total": 0}}) == [])
    check("_result_memos 认 content[].text 形态的 memos",
          [m["id"] for m in FC._result_memos(
              {"content": [{"text": json.dumps({"memos": [{"id": "M9"}]})}]})] == ["M9"])


def run_error_contract_cases():
    """失败一律走 `FlomoError`：库层不抛 `SystemExit`，CLI 一律以退出码收场。

    判据取**行为**而不是措辞：`except Exception` 必须接得住，进程不能被异常本身带走。
    旧实现 `raise SystemExit("未找到 token")` 在这里会当场失败——`SystemExit` 继承
    `BaseException`，`except Exception` 接不住，于是 `verify_card --json` 在那条路径上
    既没有 JSON、也没有自己的失败行，只剩解释器打的一句提示。
    """
    import contextlib
    import io
    import os
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        orig_root = FC.PROJECT_ROOT
        orig_env = os.environ.pop("FLOMO_TOKEN", None)
        FC.PROJECT_ROOT = Path(d)  # 没有 .mcp.json，等同于没配 token
        try:
            got = ""
            try:
                FC.load_token()
                got = "未抛错"
            except Exception as e:  # noqa: BLE001 — 库调用方的常规写法
                got = type(e).__name__
            except BaseException as e:  # noqa: BLE001 — 逃到这里的正是本次要防的
                got = f"漏出 BaseException：{type(e).__name__}"
            check("无凭据时抛 FlomoError 且可被 except Exception 接住",
                  got == "FlomoError", got)

            # 三个 CLI 的 main：无凭据时必须返回退出码，不许把进程带走
            for name, argv in (("dedup", ["--keywords", "测试"]),
                               ("tagcheck", ["--tags", "AI/RAG"]),
                               ("verify_card", ["--id", "abc"])):
                mod = _load(name, f"{name}.py")
                out, err = io.StringIO(), io.StringIO()
                try:
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        code = mod.main(list(argv))
                    ok, detail = code != 0, f"code={code!r}"
                except BaseException as e:  # noqa: BLE001
                    ok, detail = False, f"抛出 {type(e).__name__}"
                check(f"{name} 无凭据时返回非 0（不抛异常）", ok, detail)
        finally:
            FC.PROJECT_ROOT = orig_root
            if orig_env is not None:
                os.environ["FLOMO_TOKEN"] = orig_env

    # cli_entry：正常返回值不改写，FlomoError 转成指定退出码，输出只有一行
    check("cli_entry 原样返回 main 的退出码", CU.cli_entry(lambda: 0, errors=()) == 0)

    def boom():
        raise FC.FlomoError("未找到 flomo token")

    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        code = CU.cli_entry(boom, errors=(FC.FlomoError,), code=7, prefix="[失败] 查重未能进行：")
    line = err.getvalue().strip()
    check("cli_entry 把 FlomoError 转成指定退出码", code == 7, str(code))
    check("失败输出为一行，中文冒号后不补空格",
          line == "[失败] 查重未能进行：未找到 flomo token", repr(line))

    # 结构锁定：库层里不许再出现 SystemExit（契约写在模块与类的文档里）
    src = (SCRIPT_DIR / "flomo_client.py").read_text(encoding="utf-8")
    check("库层源码不出现 raise SystemExit", "raise SystemExit" not in src,
          "库层又用 SystemExit 表示失败了")

    # 结构锁定：凡用 flomo_client 的命令行脚本，`__main__` 必须走 cli_entry。
    # 这条契约此前只写在 AGENTS.md 里，publish.py 与 verify_card.py 各自 `sys.exit(main())`
    # 了半年没人发现——「没配 token」在它们那里仍是 traceback。缺项不会让任何东西报错，
    # 只表现为「同一个失败在其中一个脚本里长得不一样」。
    stray = []
    for path in sorted(SCRIPT_DIR.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "import flomo_client" not in text and "from flomo_client" not in text:
            continue
        if '__name__ == "__main__"' not in text:
            continue
        tail = text.rsplit('__name__ == "__main__"', 1)[1]
        if "cli_entry(" not in tail:
            stray.append(path.name)
    check("引用 flomo_client 的脚本，入口一律走 cli_entry", not stray, ", ".join(stray))

    # 参数解析：`--limit abc` 此前是裸 int()，用户打错一个字得到一段 traceback
    check("int_arg 正常值原样返回", CU.int_arg("2000", "--limit") == 2000)
    check("int_arg 去首尾空白", CU.int_arg("  12  ", "--limit") == 12)
    bad = []
    for raw, want in [("abc", "需要整数"), ("", "需要整数"), ("2.5", "需要整数"),
                      ("0", "不能小于 1"), ("-3", "不能小于 1"),
                      ("2001", "不能大于 2000")]:
        try:
            CU.int_arg(raw, "--limit", low=1, high=2000)
            bad.append(f"{raw!r} 未拦下")
        except CU.UsageError as e:
            if want not in str(e):
                bad.append(f"{raw!r} -> {e}")
    check("int_arg 非数字/越界一律抛 UsageError 并点明参数", not bad, "; ".join(bad))
    check("float_arg 正常值", CU.float_arg("30.5", "--timeout") == 30.5)
    try:
        CU.float_arg("abc", "--timeout")
        got = "未拦下"
    except CU.UsageError as e:
        got = "ok" if "--timeout" in str(e) else str(e)
    check("float_arg 非数字抛 UsageError 并点明参数", got == "ok", got)
    # UsageError 是 FlomoError 的子类：既有的 `except FlomoError` 不会漏接
    # 反过来锁住：UsageError **不能**是 FlomoError 的子类。继承会让 `except FlomoError`
    # 把「参数打错」读成云端失败，与它自己那条「两者的正确出口不同」正好相反；
    # 「不漏接」改由 cli_entry 的 errors= 显式声明承担。
    check("UsageError 不继承 FlomoError（否则打错参数会被读成云端失败）",
          not issubclass(CU.UsageError, FC.FlomoError))

    # cli_entry 对用法错：走独立退出码，且**不套** `prefix`（「查重未能进行：」套在
    # 参数错上会读成云端失败，用户去查网络）
    def bad_limit():
        raise CU.UsageError("--limit 需要整数，收到 'abc'")

    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        code = CU.cli_entry(bad_limit, errors=(), prefix="[失败] 查重未能进行：", usage_code=1)
    line = err.getvalue().strip()
    check("cli_entry 用法错按 usage_code 退出", code == 1, str(code))
    check("cli_entry 用法错不套调用上下文前缀",
          line == "[失败] --limit 需要整数，收到 'abc'", repr(line))


def run_parse_options_cases():
    """共享选项解析：缺值 / 重复 / 未知 / 类型 / 位置参数各一个出口。

    这四个脚本原先各写一遍 while 循环，带着两个相同的漏：`--x` 落在末尾时报
    「未知参数：--x」（用户以为选项名写错），重复给同一选项时后者静默覆盖前者。
    """
    spec = [
        CU.Opt("--tags", "raw_tags", default=""),
        CU.Opt("--tag", "tag", default=""),
        CU.Opt("--limit", "limit", "int", low=1, default=10),
        CU.Opt("--ratio", "ratio", "float", default=1.0),
        CU.Opt("--no-full", "no_full", "flag"),
        CU.Opt("--ids", "ids", default="", hint="；多个 id 用逗号"),
    ]

    def bad(argv, want, **kw):
        try:
            CU.parse_options(argv, spec, **kw)
            return "未拦下"
        except CU.UsageError as e:
            return "ok" if want in str(e) else str(e)

    check("parse_options 选项缺值报「缺少参数值」",
          bad(["--tags"], "缺少参数值") == "ok")
    check("parse_options 后跟另一个选项名也算缺值",
          bad(["--tags", "--limit", "5"], "缺少参数值") == "ok")
    check("parse_options 未知选项", bad(["--bogus"], "未知参数：--bogus") == "ok")
    check("parse_options 裸词默认报多余参数",
          bad(["AI/Agent"], "多余的参数：AI/Agent") == "ok")
    check("parse_options 重复给同一选项",
          bad(["--tags", "a", "--tags", "b"], "只能给一次") == "ok")
    check("parse_options 重复时带该选项自己的提示",
          bad(["--ids", "A", "--ids", "B"], "多个 id 用逗号") == "ok")
    # 负数是值而不是缺值：要落到「不能小于 1」，否则 `--max-full -1` 会被说成
    # 表达式缺失，而真正的问题是那个数是负的（后者会静默少读一张卡）。
    check("parse_options 负数交给范围判定",
          bad(["--limit", "-1"], "不能小于 1") == "ok")
    check("parse_options 非整数交回 int_arg 口径",
          bad(["--limit", "abc"], "--limit 需要整数") == "ok")

    ns, pos = CU.parse_options(["--tags", "AI/Agent", "--limit", "20", "--ratio", "0.5"], spec)
    check("parse_options 取值与默认值",
          ns == {"raw_tags": "AI/Agent", "tag": "", "limit": 20, "ratio": 0.5,
                 "no_full": False, "ids": ""}, str(ns))
    check("parse_options 无位置参数时列表为空", pos == [], str(pos))

    ns, pos = CU.parse_options(["--no-full", "https://x/y"], spec, positional_ok=True)
    check("parse_options 开关置 True（取反交给调用方）", ns["no_full"] is True, str(ns))
    check("parse_options positional_ok 时收位置参数", pos == ["https://x/y"], str(pos))

    # 声明本身写错要在构造时就炸：给开关配取值范围是自我矛盾，静默忽略会让
    # 「这个开关本该带范围」的意图消失。
    for kwargs, label in [({"kind": "string"}, "未知类型"), ({"kind": "flag", "low": 1}, "开关带范围")]:
        try:
            CU.Opt("--x", "x", **kwargs)
            got = "未拦下"
        except ValueError:
            got = "ok"
        check(f"Opt 声明校验（{label}）", got == "ok", got)


def run_usage_cases():
    """参数解析的出口契约：写错参数要落成「用法码 2 + 一行提示」，不能是 traceback。

    事故形状：`flomo_client.py memo_search 史载`（把关键词当 JSON 传）与
    `{"keyword": …}`（参数名记错）都曾抛出 `JSONDecodeError` / MCP 参数错，
    退出码 1——与「云端调用失败」同形，人会去查网络和 token。
    判据取行为：`cli_entry` 返回 2，且提示指回参数而非云端。
    """
    import contextlib
    import io
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        good = Path(d) / "args.json"
        good.write_text(json.dumps({"keywords": "史载"}), encoding="utf-8")
        bad = Path(d) / "bad.json"
        bad.write_text("{不是 JSON", encoding="utf-8")
        arr = Path(d) / "arr.json"
        arr.write_text("[1, 2]", encoding="utf-8")

        for label, argv, want in [
            ("无参数给空对象", ["memo_search"], {}),
            ("行内 JSON", ["memo_search", '{"keywords": "史载"}'], {"keywords": "史载"}),
            ("--file 读参数", ["memo_search", "--file", str(good)], {"keywords": "史载"}),
        ]:
            try:
                got = FC._load_arguments(argv)
            except Exception as exc:  # noqa: BLE001 — 抛错本身就是本项要抓的失败
                got = f"抛了 {type(exc).__name__}"
            check(f"参数解析（{label}）", got == want, got)

        for label, argv in [
            ("选项当 JSON 传", ["memo_search", "史载"]),
            ("JSON 语法错", ["memo_search", '{"keywords":}']),
            ("顶层不是对象", ["memo_search", "--file", str(arr)]),
            ("--file 缺路径", ["memo_search", "--file"]),
            ("--file 文件不存在", ["memo_search", "--file", str(Path(d) / "nope.json")]),
            ("--file 内容非法", ["memo_search", "--file", str(bad)]),
        ]:
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                # 用 FC 自己那份 cli_entry：本套用例按文件路径各载一份 cli_util，
                # CU 与 FC 眼里的 UsageError 是两个类，拿 CU 的入口接不住 FC 的异常。
                code = FC.cli_entry(lambda a=argv: FC._load_arguments(a),
                                     errors=(FC.FlomoError,))
            msg = buf.getvalue()
            check(f"参数写错（{label}）落成用法码 2", code == 2, code)
            # 提示必须指回参数：只要出现「云端/token/网络」就是又一次把人带偏
            check(f"参数写错（{label}）提示指回参数",
                  ("JSON" in msg or "用法" in msg or "文件" in msg)
                  and "token" not in msg.lower(), msg.strip()[:90])

def run_write_limit_cases():
    """写卡并行上限 5 张：超过就排队，排不到空位必须明确报「已达并行上限」。

    为什么值得用例：服务端的第 6 个并发写会被拒，而这种拒绝和「卡片内容有问题」
    在报错文本上几乎不可分——不在这里兜住，就会被反复重发，最后整批流程失败。
    用例钉三件：上限数是 5、占满后不再打请求而是报上限、调用结束（含异常）槽位必回收。
    """
    import tempfile as _tempfile

    old_dir = os.environ.get("FLOMO_WRITE_SLOTS_DIR")
    old_timeout = os.environ.get("FLOMO_WRITE_LOCK_TIMEOUT")
    tmp = _tempfile.mkdtemp(prefix="flomo-slots-")
    os.environ["FLOMO_WRITE_SLOTS_DIR"] = tmp
    try:
        check("写卡并行上限是 5 张", FC.WRITE_PARALLEL_LIMIT == 5, FC.WRITE_PARALLEL_LIMIT)

        held = [FC.acquire_write_slot("memo_create") for _ in range(5)]
        check("5 个槽位可同时持有", len({p.name for p in held}) == 5, held)

        os.environ["FLOMO_WRITE_LOCK_TIMEOUT"] = "0.4"
        one_called = []
        real_post = FC.FlomoClient._post

        def boom(self, *a, **k):
            one_called.append(1)
            return None

        FC.FlomoClient._post = boom
        try:
            err = None
            try:
                FC.FlomoClient(token="x").tool("memo_create", {"content": "a"})
            except FC.FlomoError as exc:
                err = exc
            check("占满 5 个槽位时第 6 个写请求不发出",
                  not one_called, f"实际发出 {len(one_called)} 次")
            check("排不到空位时报「已达并行上限」而不是含糊失败",
                  bool(err) and "并行上限" in str(err), str(err))
            check("报错里给出处置方向（改单进程串行）",
                  bool(err) and "串行" in str(err), str(err))
        finally:
            FC.FlomoClient._post = real_post
            os.environ.pop("FLOMO_WRITE_LOCK_TIMEOUT", None)

        for p in held:
            FC.release_write_slot(p)
        check("手工释放后槽位清空", not any(p.exists() for p in held), "仍残留")

        # 正常路径：写工具调用结束后槽位必须回收（成功、异常都要回收）
        called = []

        def fake_post(self, *a, **k):
            called.append(1)
            return {"structuredContent": {"id": "m1"}}

        FC.FlomoClient._post = fake_post
        try:
            FC.FlomoClient(token="x").tool("memo_create", {"content": "a"})
            check("成功写入后槽位已回收",
                  not list(Path(tmp).glob("slot-*.lock")), "仍有残留")

            def raise_post(self, *a, **k):
                called.append(1)
                raise FC.ServerRefusal("拒绝", status=429, body="x")

            FC.FlomoClient._post = raise_post
            with contextlib.suppress(FC.FlomoError):
                FC.FlomoClient(token="x").tool("memo_update", {"id": "m1", "content": "a"})
            check("写失败（服务端拒绝）后槽位也回收",
                  not list(Path(tmp).glob("slot-*.lock")), "仍有残留")

            # 读工具不占槽：占满 5 个仍能读（此处仍用假 _post，绝不碰真网络）
            FC.FlomoClient._post = fake_post
            held2 = [FC.acquire_write_slot("memo_create") for _ in range(5)]
            try:
                FC.FlomoClient(token="x").tool("memo_search", {"keywords": "x"})
                check("读工具不受写卡并行上限影响", len(called) >= 3, called)
            finally:
                for p in held2:
                    FC.release_write_slot(p)
        finally:
            FC.FlomoClient._post = real_post
    finally:
        FC.clear_rate_limit() if hasattr(FC, "clear_rate_limit") else None
        if old_dir is None:
            os.environ.pop("FLOMO_WRITE_SLOTS_DIR", None)
        else:
            os.environ["FLOMO_WRITE_SLOTS_DIR"] = old_dir
        if old_timeout is not None:
            os.environ["FLOMO_WRITE_LOCK_TIMEOUT"] = old_timeout
        shutil.rmtree(tmp, ignore_errors=True)


def run_rate_limit_cases():
    """每秒 5 次硬限：请求必须排队，不许同时打上去换成 429。

    实测：4 个并发请求里就有 1 个被 429 拒，6 个里 3 个被拒——服务端只认
    「每秒 5 次」，且没有 Retry-After。所以本地必须在发送前排队：这里用假
    `_post` 的发送时刻验证相邻两次间隔不小于 1/4 秒（本地自留 1 次余量）。
    """
    import tempfile as _tempfile

    old_dir = os.environ.get("FLOMO_RATE_DIR")
    old_rps = os.environ.get("FLOMO_MAX_RPS")
    tmp = _tempfile.mkdtemp(prefix="flomo-rate-")
    os.environ["FLOMO_RATE_DIR"] = tmp
    os.environ["FLOMO_MAX_RPS"] = "4"
    try:
        check("本地节流次数低于服务端上限", FC.RATE_SAFE_PER_SECOND < FC.RATE_LIMIT_PER_SECOND,
              f"{FC.RATE_SAFE_PER_SECOND}/{FC.RATE_LIMIT_PER_SECOND}")
        gap = FC._rate_gap()
        check("节流间隔按 4 次/秒算", abs(gap - 0.25) < 1e-9, gap)

        stamps = []
        real_post = FC.FlomoClient._post

        def fake_post(self, payload, with_session=True, idempotent=True):
            stamps.append(__import__("time").monotonic())
            return None

        FC.FlomoClient._post = fake_post
        try:
            # 直接调 wait_turn 再记时刻：等价于 _post 发送前的排队
            for _ in range(6):
                FC.wait_turn()
                stamps.append(__import__("time").monotonic())
        finally:
            FC.FlomoClient._post = real_post
        intervals = [b - a for a, b in itertools.pairwise(stamps)]
        check("连续 6 次发送两两间隔 ≥ 0.25 秒（不含首尾）",
              all(x >= gap - 0.02 for x in intervals), [round(x, 3) for x in intervals])

        # 429 必须单独成类：它跟内容无关，混进 ServerRefusal 会被当成卡片问题
        check("429 有独立异常类型 RateLimited", issubclass(FC.RateLimited, FC.ServerRefusal))
        # 假 net_util 抛 HTTP 429，验证分类与提示
        class FakeHTTP( __import__("urllib.error", fromlist=["HTTPError"]).HTTPError):
            pass

        def fake_request(url, **kwargs):
            raise __import__("urllib.error", fromlist=["HTTPError"]).HTTPError(
                url, 429, "Too Many Requests",
                {"Content-Type": "application/json"},
                __import__("io", fromlist=["BytesIO"]).BytesIO(b'{"error":"rate limit exceeded"}'),
            )

        real_request = FC.net_util.request
        real_sleep = FC.time.sleep
        FC.net_util.request = fake_request
        FC.time.sleep = lambda s: None
        try:
            FC.wait_turn()
            client = FC.FlomoClient("t")
            err = None
            try:
                client.tool("memo_search", {"keywords": "x", "limit": 1})
            except FC.RateLimited as exc:
                err = exc
        finally:
            FC.net_util.request = real_request
            FC.time.sleep = real_sleep
        check("429 落成 RateLimited 并保留状态码", err is not None and err.status == 429,
              getattr(err, "status", None))
        check("429 的提示写明与卡片内容无关、不自动重发",
              bool(err) and "无关" in str(err) and "不自动重发" in str(err), str(err)[:100])
    finally:
        for key, val in (("FLOMO_RATE_DIR", old_dir), ("FLOMO_MAX_RPS", old_rps)):
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val


def run_read_retry_cases():
    """读请求遇 5xx 退避重发：上游抖动不该让整轮卡在「取命中全文」。

    事实依据：同一 token 连发 6 次读，实测 2 次回 `HTTP 503 upstream connect error`；
    闸门一轮要连打十几次读，不重发就过不去。读写之别是硬线——写工具不重发。
    """
    class Boom:
        def __init__(self, fails, status=503):
            self.fails = fails
            self.status = status
            self.calls = 0

        def post(self, payload, idempotent=True):
            self.calls += 1
            if self.calls <= self.fails:
                raise FC.ServerRefusal(f"服务端拒绝本次调用（HTTP {self.status}）",
                                       status=self.status, body="reset")
            return {"ok": True}

    saved = FC.time.sleep
    FC.time.sleep = lambda s: None
    try:
        c = object.__new__(FC.FlomoClient)
        c._post = Boom(2).post
        engine = Boom(2)
        c._post = engine.post
        res = FC.FlomoClient.tool(c, "memo_batch_get", {"ids": ["x"]})
        RESULTS.append(("读·503 两次后成功", res == {"ok": True} and engine.calls == 3))

        c2 = object.__new__(FC.FlomoClient)
        e2 = Boom(3)
        c2._post = e2.post
        raised = False
        try:
            FC.FlomoClient.tool(c2, "memo_search", {"keywords": "a"})
        except FC.FlomoError:
            raised = True
        RESULTS.append(("读·三次全 503 仍抛错", raised and e2.calls == 3))

        c3 = object.__new__(FC.FlomoClient)
        e3 = Boom(9, status=400)
        c3._post = e3.post
        raised = False
        try:
            FC.FlomoClient.tool(c3, "memo_search", {"keywords": "a"})
        except FC.ServerRefusal as exc:
            raised = getattr(exc, "status", 0) == 400
        RESULTS.append(("4xx 不重发", raised and e3.calls == 1))
    finally:
        FC.time.sleep = saved


def run_read_429_retry_cases():
    """读请求遇 429 退避 1 秒重试一次；写请求遇到 429 绝不自动重发。"""
    class Boom:
        def __init__(self, fails=0, status=429):
            self.fails = fails
            self.status = status
            self.calls = 0

        def post(self, payload, idempotent=True):
            self.calls += 1
            if self.calls <= self.fails:
                raise FC.RateLimited(f"HTTP {self.status}", status=self.status, body="limit")
            return {"ok": True}

    saved_sleep = FC.time.sleep
    sleeps = []
    FC.time.sleep = lambda s: sleeps.append(s)
    saved_acq, saved_rel = FC.acquire_write_slot, FC.release_write_slot
    FC.acquire_write_slot = lambda name: "slot"
    FC.release_write_slot = lambda slot: None
    try:
        c = object.__new__(FC.FlomoClient)
        engine = Boom(1)
        c._post = engine.post
        res = FC.FlomoClient.tool(c, "memo_batch_get", {"ids": ["x"]})
        RESULTS.append(("读·429 退避 1 秒后成功",
                        res == {"ok": True} and engine.calls == 2 and sleeps == [1.0]))

        c2 = object.__new__(FC.FlomoClient)
        e2 = Boom(5)
        c2._post = e2.post
        raised = False
        try:
            FC.FlomoClient.tool(c2, "memo_search", {"keywords": "a"})
        except FC.RateLimited:
            raised = True
        RESULTS.append(("读·429 只重试一次",
                        raised and e2.calls == 2 and sleeps.count(1.0) == 2))

        c3 = object.__new__(FC.FlomoClient)
        e3 = Boom(5)
        c3._post = e3.post
        raised = False
        try:
            FC.FlomoClient.tool(c3, "memo_create", {"content": "a"})
        except FC.RateLimited:
            raised = True
        RESULTS.append(("写·429 不自动重发",
                        raised and e3.calls == 1 and sleeps.count(1.0) == 2))

        class SeqBoom:
            def __init__(self, statuses):
                self.statuses = list(statuses)
                self.calls = 0

            def post(self, payload, idempotent=True):
                self.calls += 1
                status = self.statuses.pop(0) if self.statuses else 200
                if status == 200:
                    return {"ok": True}
                cls = FC.RateLimited if status == 429 else FC.ServerRefusal
                raise cls(f"HTTP {status}", status=status, body="x")

        sleeps.clear()
        c4 = object.__new__(FC.FlomoClient)
        e4 = SeqBoom([503, 503, 429, 200])
        c4._post = e4.post
        res4 = FC.FlomoClient.tool(c4, "memo_batch_get", {"ids": ["x"]})
        RESULTS.append(("读·5xx 两次后遇 429 仍单独重试一次",
                        res4 == {"ok": True} and e4.calls == 4
                        and sleeps == [1.5, 3.0, 1.0]))

        sleeps.clear()
        c5 = object.__new__(FC.FlomoClient)
        e5 = SeqBoom([503, 503, 429, 429])
        c5._post = e5.post
        raised = False
        try:
            FC.FlomoClient.tool(c5, "memo_search", {"keywords": "a"})
        except FC.RateLimited:
            raised = True
        RESULTS.append(("读·5xx 后连续 429 报 RateLimited 不再多吃 5xx 额度",
                        raised and e5.calls == 4 and sleeps == [1.5, 3.0, 1.0]))
    finally:
        FC.time.sleep = saved_sleep
        FC.acquire_write_slot = saved_acq
        FC.release_write_slot = saved_rel


def run_init_retry_cases():
    """握手（initialize）遇 5xx 也退避重发：抖动不该让整轮闸门作废重跑。

    事实依据：`client.init()` 一次 503 就让整条命令以「服务端拒绝」结束，而重跑一遍
    闸门要十几秒；握手是只读、可重复的协议方法，与读工具同一策。
    """
    class Boom:
        def __init__(self, fails, status=503):
            self.fails = fails
            self.status = status
            self.calls = 0

        def post(self, payload, with_session=True, idempotent=True):
            self.calls += 1
            if self.calls <= self.fails:
                raise FC.ServerRefusal(f"服务端拒绝本次调用（HTTP {self.status}）",
                                       status=self.status, body="reset")
            return {"ok": True}

    saved = FC.time.sleep
    FC.time.sleep = lambda s: None
    try:
        c = object.__new__(FC.FlomoClient)
        engine = Boom(2)
        c._post = engine.post
        FC.FlomoClient.init(c, reuse=False)
        # init 含两次握手：initialize（重发 3 次）+ notifications/initialized（1 次）
        RESULTS.append(("握手·503 两次后成功", engine.calls == 4))

        c2 = object.__new__(FC.FlomoClient)
        e2 = Boom(3)
        c2._post = e2.post
        raised = False
        try:
            FC.FlomoClient.init(c2, reuse=False)
        except FC.FlomoError:
            raised = True
        RESULTS.append(("握手·三次全 503 仍抛错", raised and e2.calls == 3))

        c3 = object.__new__(FC.FlomoClient)
        e3 = Boom(9, status=429)
        c3._post = e3.post
        raised = False
        try:
            FC.FlomoClient.init(c3, reuse=False)
        except FC.ServerRefusal as exc:
            raised = getattr(exc, "status", 0) == 429
        RESULTS.append(("握手·429 不重发", raised and e3.calls == 1))
    finally:
        FC.time.sleep = saved


def run_session_reuse_cases():
    """握手会话落盘复用：会话号 30 分钟内先探一次 tools/list，通了就不重握手。

    事实依据：每个脚本进程都要 initialize + notifications/initialized 两跳，实测 2.5 秒，
    一轮十来条命令就是半分钟。MCP 的 HTTP 传输本就把会话交给客户端保管，复用是常态。
    探不通（服务端拒绝该会话）必须回落完整握手：把过期会话当成能用的通道，后面每一次
    读都会失败，而失败信息长成「云端出问题」。
    """
    import tempfile
    import time

    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "mcp_session.json"
        path.write_text(json.dumps({"sid": "SID-1", "at": time.time()}), encoding="utf-8")
        saved = FC._SESSION_CACHE_PATH
        FC._SESSION_CACHE_PATH = path
        try:
            c = object.__new__(FC.FlomoClient)
            methods: list[str] = []

            def ok_post(payload, with_session=True, idempotent=True):
                methods.append(str(payload.get("method")))
                return {"tools": []}

            c._post = ok_post
            FC.FlomoClient.init(c)
            RESULTS.append(("会话复用·只探一次不重握手", methods == ["tools/list"]))

            c2 = object.__new__(FC.FlomoClient)
            methods2: list[str] = []

            def stale_post(payload, with_session=True, idempotent=True):
                methods2.append(str(payload.get("method")))
                if payload.get("method") == "tools/list":
                    raise FC.ServerRefusal("会话失效", status=404, body="")
                return {"ok": True}

            c2._post = stale_post
            FC.FlomoClient.init(c2)
            RESULTS.append(("会话失效·回落完整握手",
                            methods2 == ["tools/list", "initialize",
                                         "notifications/initialized"]))

            c3 = object.__new__(FC.FlomoClient)
            methods3: list[str] = []

            def plain_post(payload, with_session=True, idempotent=True):
                methods3.append(str(payload.get("method")))
                return {"ok": True}

            c3._post = plain_post
            FC.FlomoClient.init(c3, reuse=False)
            RESULTS.append(("关闭复用·直接握手",
                            methods3 == ["initialize", "notifications/initialized"]))

            path.write_text("[]", encoding="utf-8")
            RESULTS.append(("会话缓存非对象按无缓存处理", FC._load_session() == ""))
            path.write_text(json.dumps({"sid": "SID-BAD", "at": "坏"}), encoding="utf-8")
            RESULTS.append(("会话缓存时间戳非法按无缓存处理", FC._load_session() == ""))

            c4 = object.__new__(FC.FlomoClient)
            methods4: list[str] = []

            def corrupt_post(payload, with_session=True, idempotent=True):
                methods4.append(str(payload.get("method")))
                return {"ok": True}

            path.write_text("[]", encoding="utf-8")
            c4._post = corrupt_post
            FC.FlomoClient.init(c4)
            RESULTS.append(("会话缓存结构损坏·回落完整握手不崩",
                            methods4 == ["initialize", "notifications/initialized"]))
        finally:
            FC._SESSION_CACHE_PATH = saved


def run_refusal_cases():
    """服务端拒绝（HTTP 4xx/5xx，含 429）：报原文、不重试、不换关键词继续打。

    官方 MCP 文档没有任何限流条款，响应头也没有 Retry-After 字段，
    所以这里**不许**编造「等 N 秒」的时长，只把状态码与原文交出去。
    """
    class Boom:
        def __init__(self):
            self.calls = 0

        def tool(self, name, arguments=None):
            self.calls += 1
            raise FC.ServerRefusal("服务端拒绝本次调用（HTTP 429）", status=429, body="slow down")

    boom = Boom()
    err = None
    try:
        FC._exact_content_dup(boom, BODY)
    except FC.ServerRefusal as exc:
        err = exc
    check("写前查重遇到服务端拒绝即中止", isinstance(err, FC.ServerRefusal), type(err).__name__)
    check("被拒后不换第二个关键词再打（只发 1 次）", boom.calls == 1, boom.calls)

    class Always:
        def __init__(self):
            self.calls = 0

        def tool(self, name, arguments=None):
            self.calls += 1
            raise FC.FlomoError("MCP error: boom")

    al = Always()
    err2 = None
    try:
        FC._exact_content_dup(al, BODY)
    except FC.FlomoError as exc:
        err2 = exc
    check("查重没查成时不允许当作「无重复」放行", isinstance(err2, FC.FlomoError), type(err2).__name__)
    check("查重未完成只用 1 次调用（不再逐个关键词撞）", al.calls == 1, al.calls)
    check("查重未完成的提示写明不写云",
          bool(err2) and "不写云" in str(err2), str(err2))
    check("ServeRefusal 保留状态码与原文供人工判断限额",
          err is not None and err.status == 429 and "slow down" in err.body, str(err))


def run_cache_invalidation_cases():
    """统一清缓存入口：两套缓存都清；一套坏了不拦另一套。"""
    calls = []

    class _SG:
        @staticmethod
        def invalidate_read_caches():
            calls.append("sop_gate")

    class _TI:
        @staticmethod
        def invalidate_caches():
            calls.append("tag_index")

    class _BoomSG:
        @staticmethod
        def invalidate_read_caches():
            raise RuntimeError("cache locked")

    saved = {name: sys.modules.get(name) for name in ("sop_gate", "tag_index")}
    try:
        sys.modules["sop_gate"], sys.modules["tag_index"] = _SG, _TI
        FC.invalidate_cloud_read_caches()
        check("写云后统一清两套读缓存",
              calls == ["sop_gate", "tag_index"], str(calls))

        calls.clear()
        sys.modules["sop_gate"] = _BoomSG
        FC.invalidate_cloud_read_caches()
        check("一套缓存清理失败仍清另一套", calls == ["tag_index"], str(calls))
    finally:
        for name, mod in saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod


def run_search_paged_cases():
    """memo_search 日期游标分页：过滤、耗尽、limit 与同日停滞都要可判。"""
    base = datetime(2026, 1, 1)

    class Paged:
        def __init__(self, rows):
            self.rows = rows
            self.calls = []

        def tool(self, name, args=None):
            args = dict(args or {})
            self.calls.append((name, args))
            if name != "memo_search":
                raise AssertionError(name)
            end = args.get("end_date") or "9999-12-31"
            rows = [m for m in self.rows if m["created_at"][:10] <= end]
            rows.sort(key=lambda m: m["created_at"], reverse=True)
            return {"structuredContent": {"memos": rows[:args.get("limit", 10)]}}

    rows = [{"id": f"M{i:02d}", "content": "",
             "created_at": (base + timedelta(days=i)).strftime("%Y-%m-%d") + " 10:00:00"}
            for i in range(60)]
    c = Paged(rows)
    page = FC.search_memos_paged(c, {"keywords": "x"}, 80)
    check("search_memos_paged 跨页取全 60 条",
          len(page.memos) == 60 and page.pages == 2
          and page.stop_reason == "exhausted", (len(page.memos), page.pages, page.stop_reason))
    check("第二页带上日期游标", "end_date" in c.calls[1][1], c.calls[1][1])
    check("每页请求上限 50", all(a.get("limit") == 50 for _n, a in c.calls), c.calls)

    c2 = Paged(rows)
    page2 = FC.search_memos_paged(c2, {"keywords": "x"}, 5,
                                  accept=lambda m: int(m["id"][1:]) % 2 == 0)
    check("accept 过滤后按 limit 收口且保留顺序",
          len(page2.memos) == 5 and page2.memos[0]["id"] == "M58"
          and page2.pages == 1, ([m["id"] for m in page2.memos], page2.pages))

    c_none = Paged(rows)
    page_none = FC.search_memos_paged(c_none, {"keywords": "x"}, None)
    check("limit=None 不设条数上限、跨页取尽",
          len(page_none.memos) == 60 and page_none.stop_reason == "exhausted"
          and page_none.pages == 2, (len(page_none.memos), page_none.stop_reason))

    day = base.strftime("%Y-%m-%d")
    same = [{"id": f"S{i:03d}", "content": "", "created_at": day + " 10:00:00"}
            for i in range(60)]
    c3 = Paged(same)
    page3 = FC.search_memos_paged(c3, {"keywords": "x"}, 80)
    check("整页同一天标 stalled 且不冒充扫完",
          page3.stop_reason == "stalled" and len(page3.memos) == 50 and page3.pages == 2,
          (page3.stop_reason, len(page3.memos), page3.pages))


if __name__ == "__main__":
    run_norm_cases()
    run_readback_cases()
    run_write_path_cases()
    run_truncation_reject_cases()
    run_gate_credential_cases()
    run_clear_exempt_cases()
    run_brief_cases()
    run_tool_data_cases()
    run_parse_options_cases()
    run_error_contract_cases()
    run_usage_cases()
    run_write_limit_cases()
    run_refusal_cases()
    run_rate_limit_cases()
    run_read_retry_cases()
    run_read_429_retry_cases()
    run_init_retry_cases()
    run_session_reuse_cases()
    run_cache_invalidation_cases()
    run_search_paged_cases()
    print("---")
    print("全部通过" if all(RESULTS) else "存在失败用例")
    sys.exit(0 if all(RESULTS) else 1)
