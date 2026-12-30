"""legacy_audit.audit_one：存量卡体检的三类判据。

判据本身不在这里新写——格式与内容项来自 validate_memo，干部题的两条（事件名、
人名题）与新建时的 5.15 同源。这层只验证它们能被稳定地组合出来。
"""

import contextlib
import io
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import legacy_audit
from cli_util import UsageError
from flomo_client import FlomoError

COVERS = ("legacy_audit",)


CASES = [
    ("职务卡干净", "#时政/人事\n福建省委书记\n\n福建省委书记是主要负责人。\n\n"
                    "要点：\n- 历任人员：甲（2021 年任，在任）\n", []),
    ("事件名待修", "#时政/人事\n赵龙任福建省委书记\n\n要点：\n- 甲：乙\n",
     ["事件名: 概念名带任职动作，应换成职务名"]),
    ("中文人名待修", "#时政/人事\n李耀楠\n\n要点：\n- 甲：乙\n",
     ["人名题: 概念名是姓名，应换成职务名"]),
    ("音译人名待修", "#时政/人事\n斯科特·贝森特\n\n要点：\n- 甲：乙\n",
     ["人名题: 概念名是音译姓名，应换成职务名"]),
    ("机构名不误判", "#商业/企业\n斯科特·贝森特\n\n要点：\n- 甲：乙\n", []),
    # 统战活动名带「·」但含省级地名，不是音译人名，别按人名题拦。
    ("活动名含分隔号不误判", "#政策/统战 #政策/乡村振兴\n寻美江西·橙乡有约\n\n要点：\n- 甲：乙\n", []),
    # 两字公司名（戴尔、松下）天然撞上「姓氏起头 2–6 字」，干部簇之外不得读成人名卡。
    ("公司简称不误判", "#科技/计算机硬件\n戴尔\n\n要点：\n- 甲：乙\n", []),
    # 「主任」含「任」，不是任职动作；否则所有带「主任」的职务卡都被误判成事件名。
    ("主任职务名不误判", "#时政/反腐 #政策/房地产\n上海市住房和城乡建设管理委员会主任\n\n该职务是行政主要负责人。\n\n要点：\n- 在任记录：某甲 2021 年任主任，在任\n", []),
    ("任务词不误判", "#商业/营销\n社媒任务式抽奖\n\n要点：\n- 玩法：乙\n", []),
    # 「任天堂」的「任」是专名的一部分，不是任职动作。
    ("任天堂不误判", "#政策/平台治理\n任天堂 eShop 内容指南\n\n要点：\n- 甲：乙\n", []),
    # 云端存储的形态：标签行末尾挂 `<br>`。不归一化会把每张卡都判成「标签含 <>」、
    # 或塌成「标签段后多空行」，体检清单随之全红。
    ("云端 <br> 归一", "#时政/人事 #政策/政务<br>\n安徽省省长<br><br>要点：<br>- 历任人员：甲（2021 年任，在任）<br>", []),
    # 标签片段「残疾人事业」含子串「人事」，不是人事簇；社会人物卡不得误按人名题拦。
    ("残疾人事业含人事不误判", "#社会/人物 #社会/残疾人事业\n马红芬（恬小鹿副店长）\n\n"
                            "马红芬是恬小鹿奶茶店副店长。\n\n要点：\n- 身份：副店长\n", []),
    # 云端读回会在标签行后补一个空行；先还原再体检，不能把合规卡判成标签后多空行。
    ("标签后渲染空行不误判", "#商业/创业<br>\n<br>\n闭环能力<br><br>要点：<br>- 闭环：跑通完整商业链路<br>", []),
]


def test_layered_classification():
    """待修卡分层：本轮卡单独置顶，存量卡按事件名/人名/格式分组。"""
    event = "#时政/人事\n赵龙任福建省委书记\n\n要点：\n- 甲：乙\n"
    person = "#时政/人事\n李耀楠\n\n要点：\n- 甲：乙\n"
    fmt = "无标签概念\n\n要点：\n- 甲：乙\n"
    contents = {"A": event, "B": person, "C": event, "D": fmt}
    groups = legacy_audit.classify_findings(
        ["A", "B", "C", "D"], contents, current_ids=["A"])
    ok = (len(groups["本轮卡"]) == 1 and groups["本轮卡"][0][0] == "A"
          and len(groups["存量事件名"]) == 1 and groups["存量事件名"][0][0] == "C"
          and len(groups["存量人名"]) == 1 and groups["存量人名"][0][0] == "B"
          and len(groups["存量格式"]) == 1 and groups["存量格式"][0][0] == "D")
    print(("PASS" if ok else "FAIL") + "  分层归类计数与归属"
          + ("" if ok else f"  <- {[(k, [x[0] for x in v]) for k, v in groups.items()]}"))
    return ok


def test_tag_pagination_and_truncation():
    """`--tag` 必须按日期游标翻页；达到 --limit 未扫完要返回 2 并明说截断。"""
    clean = ("#时政/人事\n福建省委书记\n\n福建省委书记是主要负责人。\n\n"
             "要点：\n- 历任人员：甲（2021 年任，在任）\n")
    base = datetime(2026, 1, 1)
    cards = [{
        "id": f"P{i:03d}" if i >= 100 else f"P{i:02d}",
        "content": clean,
        "tags": ["时政/人事"],
        "created_at": (base + timedelta(days=i)).strftime("%Y-%m-%d") + " 10:00:00",
    } for i in range(70)]

    class PagedClient:
        def __init__(self, rows):
            self.rows = rows
            self.calls = []

        def tool(self, name, args=None):
            args = dict(args or {})
            self.calls.append((name, args))
            if name == "memo_batch_get":
                want = set(args.get("ids") or [])
                return {"structuredContent": {"memos": [m for m in self.rows if m["id"] in want]}}
            assert name == "memo_search", name
            end = args.get("end_date") or "9999-12-31"
            rows = [m for m in self.rows if m["created_at"][:10] <= end]
            rows.sort(key=lambda m: m["created_at"], reverse=True)
            return {"structuredContent": {"memos": rows[:args.get("limit", 10)]}}

    client = PagedClient(cards)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = legacy_audit.main(["--tag", "时政/人事", "--limit", "80"], client=client)
    search_calls = [a for n, a in client.calls if n == "memo_search"]
    ok = (rc == 0 and "体检 70 张" in out.getvalue() and len(search_calls) == 2
          and any("end_date" in c for c in search_calls))
    print(("PASS" if ok else "FAIL") + "  按日期游标翻页取全 70 张"
          + ("" if ok else f"  <- rc={rc}, search_calls={search_calls}, out={out.getvalue()[-160:]}"))
    client2 = PagedClient(cards)
    out2, err2 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out2), contextlib.redirect_stderr(err2):
        rc2 = legacy_audit.main(["--tag", "时政/人事", "--limit", "50"], client=client2)
    ok2 = (rc2 == 2 and "[截断]" in err2.getvalue() and "体检 50 张" in out2.getvalue())
    print(("PASS" if ok2 else "FAIL") + "  达到 limit 未扫完返回 2 并提示截断"
          + ("" if ok2 else f"  <- rc={rc2}, err={err2.getvalue()[:160]}"))

    # 截断后续扫：给出按最旧日期续扫的 --end-date 命令
    oldest_first = (base + timedelta(days=20)).strftime("%Y-%m-%d")
    ok3 = f"--end-date {oldest_first}" in err2.getvalue()
    print(("PASS" if ok3 else "FAIL") + "  截断输出给出续扫游标命令"
          + ("" if ok3 else f"  <- err={err2.getvalue()[:240]}"))

    # --end-date 作为分段起点：只扫截止日（含）之前，且截断后能继续往前
    cutoff = (base + timedelta(days=40)).strftime("%Y-%m-%d")
    client3 = PagedClient(cards)
    out3, err3 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out3), contextlib.redirect_stderr(err3):
        rc3 = legacy_audit.main(["--tag", "时政/人事", "--limit", "20",
                                 "--end-date", cutoff], client=client3)
    calls3 = [a for n, a in client3.calls if n == "memo_search"]
    ok4 = (rc3 == 2 and calls3 and calls3[0].get("end_date") == cutoff
           and "体检 20 张" in out3.getvalue()
           and f"--end-date {(base + timedelta(days=21)).strftime('%Y-%m-%d')}"
           in err3.getvalue())
    print(("PASS" if ok4 else "FAIL") + "  --end-date 限定截止日期并继续给游标"
          + ("" if ok4 else f"  <- rc={rc3}, calls={calls3}, err={err3.getvalue()[:240]}"))

    client4 = PagedClient(cards)
    out4, err4 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out4), contextlib.redirect_stderr(err4):
        rc4 = legacy_audit.main(["--tag", "时政/人事", "--limit", "80",
                                 "--end-date", cutoff], client=client4)
    ok5 = rc4 == 0 and "体检 41 张" in out4.getvalue()
    print(("PASS" if ok5 else "FAIL") + "  --end-date 范围内可一次扫完"
          + ("" if ok5 else f"  <- rc={rc4}, out={out4.getvalue()[-160:]}"))

    # 同一天卡片超过单页 50：日期游标无法前进，必须标截断且不冒充全扫
    day = base.strftime("%Y-%m-%d")
    same = [{"id": f"S{i:03d}", "content": clean, "tags": ["时政/人事"],
             "created_at": day + " 10:00:00"} for i in range(60)]
    client5 = PagedClient(same)
    out5, err5 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out5), contextlib.redirect_stderr(err5):
        rc5 = legacy_audit.main(["--tag", "时政/人事", "--limit", "80"], client=client5)
    ok6 = (rc5 == 2 and "日期游标无法前进" in err5.getvalue()
           and "体检 50 张" in out5.getvalue())
    print(("PASS" if ok6 else "FAIL") + "  同日满页无法前进时截断返回 2"
          + ("" if ok6 else f"  <- rc={rc5}, err={err5.getvalue()[:200]}"))

    # 截止日内卡片超过 --limit：不能再给同一个 --end-date 让人原地打转
    client6 = PagedClient(same)
    out6, err6 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out6), contextlib.redirect_stderr(err6):
        rc6 = legacy_audit.main(["--tag", "时政/人事", "--limit", "10",
                                 "--end-date", day], client=client6)
    ok8 = (rc6 == 2 and "[提示]" in err6.getvalue()
           and "调大 --limit" in err6.getvalue()
           and "[续扫]" not in err6.getvalue())
    print(("PASS" if ok8 else "FAIL") + "  截止日内超限时不再给同日期续扫命令"
          + ("" if ok8 else f"  <- rc={rc6}, err={err6.getvalue()[:260]}"))

    # 截断且命中待修：退出码 1 优先于截断的 2，同时仍要说明扫描未完整
    dirty = ("#时政/人事\n赵龙任福建省委书记\n\n要点：\n- 甲：乙\n")
    cards_bad = [dict(c) for c in cards]
    cards_bad[65]["content"] = dirty
    client7 = PagedClient(cards_bad)
    out7, err7 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out7), contextlib.redirect_stderr(err7):
        rc7 = legacy_audit.main(["--tag", "时政/人事", "--limit", "50"], client=client7)
    ok9 = (rc7 == 1 and "[截断]" in err7.getvalue()
           and "待修 1 张" in out7.getvalue() and "扫描未完整" in out7.getvalue())
    print(("PASS" if ok9 else "FAIL") + "  截断且有待修时退出 1 并标扫描未完整"
          + ("" if ok9 else f"  <- rc={rc7}, out={out7.getvalue()[-160:]}, err={err7.getvalue()[:120]}"))

    try:
        legacy_audit.main(["--tag", "时政/人事",
                          "--end-date", f"{base.year}/01/01"])
        bad_date = "未拦下"
    except UsageError as exc:
        bad_date = str(exc)
    ok7 = "--end-date" in bad_date and "YYYY-MM-DD" in bad_date
    print(("PASS" if ok7 else "FAIL") + "  非法 --end-date 在连客户端前报用法错"
          + ("" if ok7 else f"  <- {bad_date}"))
    return ok and ok2 and ok3 and ok4 and ok5 and ok6 and ok7 and ok8 and ok9


def test_safe_fix_cases():
    """机械格式修复：只修安全格式项，不改语义，也不掩盖事件名等人工项。"""
    missing = ("#AI/测试\n某对象\n\n结论句。\n"
               "- 要点一：足够长的内容\n- 要点二：另一条足够长的内容\n")
    fixed, changes = legacy_audit.safe_fix(missing)
    ok1 = ("补「要点：」" in " ".join(changes)
           and legacy_audit.audit_one(fixed) == [] and "要点：" in fixed)

    glued = ("#AI/测试\n某对象\n\n要点：\n"
             "- 甲：这是第一条足够长的要点内容- 乙：这是第二条足够长的要点内容\n")
    fixed2, changes2 = legacy_audit.safe_fix(glued)
    ok2 = ("拆分粘连要点" in " ".join(changes2) and legacy_audit.audit_one(fixed2) == []
           and "\n- 乙：" in fixed2)

    markup = ("#AI/测试\n某对象\n\n要点：\n"
              "- **甲**：含`代码`和~~删~~与*斜体*的足够长内容\n* * *\n")
    fixed3, _changes3 = legacy_audit.safe_fix(markup)
    ok3 = (legacy_audit.audit_one(fixed3) == [] and "* * *" not in fixed3
           and "**" not in fixed3 and "`" not in fixed3 and "~~" not in fixed3)

    status = ("#AI/测试\n某对象\n\n要点：\n"
              "- 甲：这是第一条足够长的要点内容\n状态：待核验\n")
    fixed4, changes4 = legacy_audit.safe_fix(status)
    ok4 = ("删除裸状态行" in " ".join(changes4) and "状态：待核验" not in fixed4
           and legacy_audit.audit_one(fixed4) == [])

    # 语义项（事件名）不归机械修复；混合卡只删标记，仍保留事件名待人工处理。
    semantic = "#时政/人事\n赵龙任福建省委书记\n\n要点：\n- 甲：乙\n"
    fixed5, changes5 = legacy_audit.safe_fix(semantic)
    ok5 = fixed5 == semantic and changes5 == []

    mixed = "#时政/人事\n赵龙任福建省委书记\n\n要点：\n- **甲**：足够长的内容\n"
    fixed6, changes6 = legacy_audit.safe_fix(mixed)
    after6 = legacy_audit.audit_one(fixed6)
    ok6 = ("**" not in fixed6 and any("事件名:" in r for r in after6)
           and bool(changes6))
    for name, ok in (("补要点引导行", ok1), ("拆粘连要点", ok2),
                     ("删加粗反引号斜体分隔线", ok3), ("删裸状态行", ok4),
                     ("语义问题不碰", ok5), ("混合卡不掩盖事件名", ok6)):
        print(("PASS" if ok else "FAIL") + f"  safe_fix·{name}")
    return all((ok1, ok2, ok3, ok4, ok5, ok6))


def test_auto_page_cases():
    """--auto-page：按日期游标自动续扫，不再手工反复抄 --end-date。"""
    clean = ("#时政/人事\n福建省委书记\n\n福建省委书记是主要负责人。\n\n"
             "要点：\n- 历任人员：甲（2021 年任，在任）\n")
    base = datetime(2026, 1, 1)
    cards = [{
        "id": f"A{i:03d}",
        "content": clean,
        "tags": ["时政/人事"],
        "created_at": (base + timedelta(days=i)).strftime("%Y-%m-%d") + " 10:00:00",
    } for i in range(72)]

    class AutoClient:
        def __init__(self, rows):
            self.rows = rows
            self.search = 0

        def tool(self, name, args=None):
            args = dict(args or {})
            if name == "memo_batch_get":
                want = set(args.get("ids") or [])
                return {"structuredContent": {"memos": [m for m in self.rows if m["id"] in want]}}
            assert name == "memo_search", name
            self.search += 1
            end = args.get("end_date") or "9999-12-31"
            rows = [m for m in self.rows if m["created_at"][:10] <= end]
            rows.sort(key=lambda m: m["created_at"], reverse=True)
            return {"structuredContent": {"memos": rows[:args.get("limit", 10)]}}

    client = AutoClient(cards)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = legacy_audit.main(["--tag", "时政/人事", "--limit", "20",
                                "--auto-page"], client=client)
    ok1 = (rc == 0 and "体检 72 张" in out.getvalue()
           and "[自动续扫]" in err.getvalue() and client.search >= 4)
    print(("PASS" if ok1 else "FAIL") + "  --auto-page 自动续扫到大标签扫完"
          + ("" if ok1 else f"  <- rc={rc}, search={client.search}, out={out.getvalue()[-200:]}, err={err.getvalue()[:200]}"))

    # 同日卡片超过单页 50：自动续扫也不能冒充扫完，必须标截断退出 2。
    day = base.strftime("%Y-%m-%d")
    same = [{"id": f"S{i:03d}", "content": clean, "tags": ["时政/人事"],
             "created_at": day + " 10:00:00"} for i in range(60)]
    client2 = AutoClient(same)
    out2, err2 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out2), contextlib.redirect_stderr(err2):
        rc2 = legacy_audit.main(["--tag", "时政/人事", "--limit", "80",
                                 "--auto-page"], client=client2)
    ok2 = rc2 == 2 and "[截断]" in err2.getvalue() and "未扫完" in err2.getvalue()
    print(("PASS" if ok2 else "FAIL") + "  --auto-page 同日超限仍标截断"
          + ("" if ok2 else f"  <- rc={rc2}, err={err2.getvalue()[:200]}"))

    try:
        legacy_audit.main(["--ids", "A", "--auto-page"], client=AutoClient(cards))
        bad = "未拦下"
    except UsageError as exc:
        bad = str(exc)
    ok3 = "--auto-page" in bad and "--tag" in bad
    print(("PASS" if ok3 else "FAIL") + "  --auto-page 仅配 --tag"
          + ("" if ok3 else f"  <- {bad}"))
    return ok1 and ok2 and ok3


def test_fix_preview_and_apply_cases():
    """存量格式修复：默认只读预览；写云必须显式 --fix-apply --confirm-fix 且回读验收。"""
    dirty = ("#AI/测试\n某对象\n\n要点：\n"
             "- **甲**：含`代码`的足够长内容\n* * *\n")
    clean = ("#AI/测试\n某对象\n\n要点：\n"
             "- 甲：含代码的足够长内容\n")

    class FixClient:
        def __init__(self, content, echo_id=True):
            self.rows = {"A": content}
            self.echo_id = echo_id
            self.updates = []

        def tool(self, name, args=None):
            args = dict(args or {})
            if name == "memo_batch_get":
                want = args.get("ids") or []
                return {"structuredContent": {"memos": [
                    {"id": mid, "content": self.rows[mid]} for mid in want if mid in self.rows]}}
            if name == "memo_update":
                self.updates.append(dict(args))
                if not self.echo_id:
                    return {"structuredContent": {}}
                self.rows[args["id"]] = args["content"]
                return {"structuredContent": {"id": args["id"]}}
            raise AssertionError(name)

    c1 = FixClient(dirty)
    out1, err1 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out1), contextlib.redirect_stderr(err1):
        rc1 = legacy_audit.main(["--ids", "A", "--fix-preview"], client=c1)
    ok1 = (rc1 == 1 and "[可修] A" in out1.getvalue()
           and "可机械修复 1 张" in out1.getvalue() and c1.updates == []
           and c1.rows["A"] == dirty)
    print(("PASS" if ok1 else "FAIL") + "  --fix-preview 只读展示、不写云"
          + ("" if ok1 else f"  <- rc={rc1}, updates={c1.updates}, out={out1.getvalue()[-160:]}"))

    c2 = FixClient(dirty)
    bad = ""
    try:
        legacy_audit.main(["--ids", "A", "--fix-apply"], client=c2)
    except UsageError as exc:
        bad = str(exc)
    ok2 = "confirm-fix" in bad and c2.updates == []
    print(("PASS" if ok2 else "FAIL") + "  --fix-apply 缺 --confirm-fix 拒绝且不写"
          + ("" if ok2 else f"  <- {bad}, updates={c2.updates}"))

    c3 = FixClient(dirty)
    out3, err3 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out3), contextlib.redirect_stderr(err3):
        rc3 = legacy_audit.main(["--ids", "A", "--fix-apply", "--confirm-fix"], client=c3)
    ok3 = (rc3 == 0 and "[已修复] A" in out3.getvalue() and len(c3.updates) == 1
           and c3.rows["A"] == clean.rstrip("\n")
           and legacy_audit.audit_one(c3.rows["A"]) == [])
    print(("PASS" if ok3 else "FAIL") + "  --fix-apply --confirm-fix 写一次并回读验收"
          + ("" if ok3 else f"  <- rc={rc3}, updates={c3.updates}, out={out3.getvalue()[-200:]}, err={err3.getvalue()[:160]}"))

    c4 = FixClient(dirty, echo_id=False)
    out4, err4 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out4), contextlib.redirect_stderr(err4):
        rc4 = legacy_audit.main(["--ids", "A", "--fix-apply", "--confirm-fix"], client=c4)
    ok4 = (rc4 == 1 and len(c4.updates) == 1 and "[失败] A" in err4.getvalue()
           and "未确认 id" in err4.getvalue())
    print(("PASS" if ok4 else "FAIL") + "  修复写响应缺 id 报失败不重发"
          + ("" if ok4 else f"  <- rc={rc4}, updates={c4.updates}, err={err4.getvalue()[:200]}"))

    class ChangingFixClient(FixClient):
        def __init__(self, content):
            super().__init__(content)
            self.reads = 0

        def tool(self, name, args=None):
            if name == "memo_batch_get":
                self.reads += 1
                if self.reads == 2:
                    self.rows["A"] = ("#AI/测试\n某对象\n\n要点：\n"
                                      "- 新内容：已在别处更新过的足够长内容\n")
            return super().tool(name, args)

    c5 = ChangingFixClient(dirty)
    out5, err5 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out5), contextlib.redirect_stderr(err5):
        rc5 = legacy_audit.main(["--ids", "A", "--fix-apply", "--confirm-fix"], client=c5)
    ok5 = (rc5 == 1 and c5.updates == [] and "[失败] A" in err5.getvalue()
           and "正文已变化" in err5.getvalue())
    print(("PASS" if ok5 else "FAIL") + "  写前重读发现正文已变化即跳过不覆盖"
          + ("" if ok5 else f"  <- rc={rc5}, updates={c5.updates}, err={err5.getvalue()[:240]}"))

    class BatchFixClient:
        def __init__(self, rows, fail_ids, error=None):
            self.rows = dict(rows)
            self.fail_ids = set(fail_ids)
            self.error = error
            self.updates = []

        def tool(self, name, args=None):
            args = dict(args or {})
            if name == "memo_batch_get":
                want = args.get("ids") or []
                return {"structuredContent": {"memos": [
                    {"id": mid, "content": self.rows[mid]} for mid in want if mid in self.rows]}}
            if name == "memo_update":
                mid = args["id"]
                self.updates.append(dict(args))
                if mid in self.fail_ids:
                    if self.error is not None:
                        raise self.error
                    raise FlomoError("模拟写入超时")
                self.rows[mid] = args["content"]
                return {"structuredContent": {"id": mid}}
            raise AssertionError(name)

    c6 = BatchFixClient({"A": dirty, "B": dirty}, fail_ids={"A"})
    out6, err6 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out6), contextlib.redirect_stderr(err6):
        rc6 = legacy_audit.main(["--ids", "A,B", "--current", "A",
                                 "--fix-apply", "--confirm-fix"], client=c6)
    ok6 = (rc6 == 1 and [u["id"] for u in c6.updates] == ["A", "B"]
           and "[失败] A" in err6.getvalue() and "禁止直接重发" in err6.getvalue()
           and "[已修复] B" in out6.getvalue()
           and "成功 1 张，失败 1 张" in out6.getvalue()
           and c6.rows["A"] == dirty and legacy_audit.audit_one(c6.rows["B"]) == [])
    print(("PASS" if ok6 else "FAIL") + "  单张写异常不中断整批且提示先回读确认"
          + ("" if ok6 else f"  <- rc={rc6}, updates={c6.updates}, out={out6.getvalue()[-200:]}, err={err6.getvalue()[:200]}"))

    class RawWriteError(RuntimeError):
        pass

    c7 = BatchFixClient({"A": dirty, "B": dirty}, fail_ids={"A"},
                        error=RawWriteError("模拟意外中断"))
    out7, err7 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out7), contextlib.redirect_stderr(err7):
        rc7 = legacy_audit.main(["--ids", "A,B", "--current", "A",
                                 "--fix-apply", "--confirm-fix"], client=c7)
    ok7 = (rc7 == 1 and "[失败] A" in err7.getvalue()
           and "状态未知" in err7.getvalue() and "禁止直接重发" in err7.getvalue()
           and "[已修复] B" in out7.getvalue() and c7.rows["A"] == dirty)
    print(("PASS" if ok7 else "FAIL") + "  非 FlomoError 写异常也提示状态未知、禁止重发"
          + ("" if ok7 else f"  <- rc={rc7}, err={err7.getvalue()[:260]}"))

    class NotSentError(Exception):
        request_sent = False

    c8 = BatchFixClient({"A": dirty, "B": dirty}, fail_ids={"A"},
                        error=NotSentError("模拟连接未发出"))
    out8, err8 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out8), contextlib.redirect_stderr(err8):
        rc8 = legacy_audit.main(["--ids", "A,B", "--current", "A",
                                 "--fix-apply", "--confirm-fix"], client=c8)
    ok8 = (rc8 == 1 and "请求未发出，未写云" in err8.getvalue()
           and "禁止直接重发" not in err8.getvalue()
           and "[已修复] B" in out8.getvalue() and c8.rows["A"] == dirty)
    print(("PASS" if ok8 else "FAIL") + "  非 FlomoError 明确未发出时不误报禁止重发"
          + ("" if ok8 else f"  <- rc={rc8}, err={err8.getvalue()[:260]}"))
    return ok1 and ok2 and ok3 and ok4 and ok5 and ok6 and ok7 and ok8


def run_case(name, content, want):
    """want 是**必须出现**的判据片段；细则项另由 validate_memo 自带用例守，此处不做全等。"""
    got = legacy_audit.audit_one(content)
    miss = [w for w in want if not any(w in g for g in got)]
    if not miss:
        print(f"PASS  {name}: {got}")
        return True
    print(f"FAIL  {name}: 得到 {got}，缺 {miss}")
    return False


def main() -> int:
    ok = all(run_case(*c) for c in CASES)
    ok = test_layered_classification() and ok
    ok = test_tag_pagination_and_truncation() and ok
    ok = test_safe_fix_cases() and ok
    ok = test_auto_page_cases() and ok
    ok = test_fix_preview_and_apply_cases() and ok
    print("[批量] 全部通过" if ok else "[批量] 存在失败用例")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
