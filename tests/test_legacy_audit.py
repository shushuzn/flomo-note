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
    print("[批量] 全部通过" if ok else "[批量] 存在失败用例")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
