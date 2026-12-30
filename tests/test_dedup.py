#!/usr/bin/env python3
"""dedup.py 的离线回归用例（不联网）。

用假客户端驱动：钉住「每关键词单独调一次」「id 去重」「batch 不超过 5 张」
「失败不当无命中」这些机械口径。
退出码 0 = 全部通过。
"""

COVERS = ("dedup",)

import contextlib
import importlib.util
import io
import os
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
DD = _load("dedup", "dedup.py")
RESULTS = []


def check(label, ok, detail=""):
    RESULTS.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f"  <- {detail}"))


def card(mid, concept, words=100):
    return {
        "id": mid,
        "word_count": words,
        "tags": ["AI/测试"],
        "content": f"#AI/测试\n{concept}\n\n正文内容",
    }


class FakeClient:
    """记录调用参数，按 name 返回预置结果；可注入失败。"""

    def __init__(self, search_map=None, batch=None, recommended=None, fail_on=None):
        self.calls = []
        self.search_map = search_map or {}
        self.batch = batch or {}
        self.recommended = recommended or []
        self.fail_on = fail_on

    def init(self):
        pass

    def tool(self, name, args=None):
        args = dict(args or {})
        self.calls.append((name, args))
        if self.fail_on and name == self.fail_on:
            raise FC.FlomoError("boom")
        if name == "memo_search":
            key = args.get("keywords") or ("tag:" + args.get("tag", ""))
            return {"structuredContent": {"memos": self.search_map.get(key, [])}}
        if name == "memo_batch_get":
            ids = args.get("ids") or []
            return {"structuredContent": {"memos": [self.batch[i] for i in ids if i in self.batch]}}
        if name == "memo_recommended":
            return {"structuredContent": {"memos": self.recommended}}
        raise AssertionError(f"未预置的工具调用：{name}")


def run(argv, client):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = DD.main(argv, client=client)
    return code, out.getvalue(), err.getvalue()


def test_per_keyword_calls():
    client = FakeClient(
        search_map={"甲": [card("A", "概念甲")], "乙": [card("B", "概念乙")]},
        batch={"A": card("A", "概念甲"), "B": card("B", "概念乙")},
    )
    code, out, _err = run(["--keywords", "甲,乙", "--tag", "AI/测试", "--limit", "3"], client)
    searches = [c for c in client.calls if c[0] == "memo_search"]
    check("每关键词 + 标签各单独调用一次", len(searches) == 3, len(searches))
    check("关键词参数逐次传入",
          [c[1].get("keywords") for c in searches[:2]] == ["甲", "乙"],
          searches)
    check("标签路单独调用", searches[2][1].get("tag") == "AI/测试", searches[2])
    check("逐次打印每次返回", "关键词 1/3：甲" in out and "标签 3/3：AI/测试" in out, out[:200])
    check("退出码 0", code == 0, code)


def test_id_dedup_and_batching():
    ids = [f"ID{i:02d}" for i in range(12)]
    client = FakeClient(
        search_map={"甲": [card(i, f"概念{i}") for i in ids]},
        batch={i: card(i, f"概念{i}") for i in ids},
    )
    code, out, _err = run(["--keywords", "甲", "--max-full", "20", "--limit", "12"], client)
    batches = [c for c in client.calls if c[0] == "memo_batch_get"]
    sizes = [len(b[1]["ids"]) for b in batches]
    fetched = [mid for b in batches for mid in b[1]["ids"]]
    # 多批并发发出，线程完成顺序不固定；只钉每批上限、批次数与全量覆盖，不钉调用顺序。
    check("12 张卡按每批 ≤5 分三批取全文",
          len(sizes) == 3 and max(sizes) <= 5 and sorted(sizes) == [2, 5, 5]
          and sorted(fetched) == ids,
          sizes)
    check("去重后汇总 12 张", "[汇总] 唯一卡 12 张" in out, out[-200:])
    check("退出码 0（批处理路）", code == 0, code)


def test_default_full_cap_is_explicit():
    """默认 --max-full=8：超出部分不静默丢，必须列出 id 并给出 --ids 出口。"""
    ids = [f"ID{i:02d}" for i in range(12)]
    client = FakeClient(
        search_map={"甲": [card(i, f"概念{i}") for i in ids]},
        batch={i: card(i, f"概念{i}") for i in ids},
    )
    code, out, _err = run(["--keywords", "甲", "--limit", "12"], client)
    batches = [c for c in client.calls if c[0] == "memo_batch_get"]
    check("默认上限 8 张", sum(len(b[1]["ids"]) for b in batches) == 8,
          [len(b[1]["ids"]) for b in batches])
    check("超限有显式告警", "[告警] 超出 --max-full=8" in out, out[-400:])
    check("未读的 id 逐个列出", "ID08" in out and "ID11" in out, out[-400:])
    check("给出 --ids 出口", "--ids" in out, out[-400:])
    check("汇总仍报全量 12 张（不把未读当不存在）",
          "[汇总] 唯一卡 12 张" in out, out[-200:])
    check("退出码 0", code == 0, code)


def test_explicit_ids():
    """--ids 点名读：不受 --max-full 与 --no-full 影响。"""
    client = FakeClient(batch={"A": card("A", "概念甲"), "B": card("B", "概念乙")})
    code, out, _err = run(["--ids", "A,B", "--no-full", "--max-full", "1"], client)
    batches = [c for c in client.calls if c[0] == "memo_batch_get"]
    check("--ids 一次取回点名的全部卡",
          len(batches) == 1 and batches[0][1]["ids"] == ["A", "B"], batches)
    check("--ids 输出全文（不受 --no-full 影响）", "正文内容" in out, out[:200])
    check("--ids 计入汇总", "[汇总] 唯一卡 2 张" in out, out[-200:])
    check("退出码 0", code == 0, code)


def test_id_and_keywords_together():
    """--id 与 --keywords 同给时两路都跑：此前 --id 会静默吞掉关键词路。"""
    client = FakeClient(
        recommended=[card("R1", "邻卡一")],
        search_map={"甲": [card("A", "概念甲")]},
        batch={"R1": card("R1", "邻卡一"), "A": card("A", "概念甲")},
    )
    code, out, _err = run(["--id", "SELF", "--keywords", "甲"], client)
    names = [c[0] for c in client.calls]
    check("两路都调用", "memo_recommended" in names and "memo_search" in names, names)
    check("两路结果都取全文",
          ("邻卡一" in out) and ("概念甲" in out), out[:400])
    check("退出码 0", code == 0, code)


def test_dedup_across_keywords():
    same = card("SAME", "同一张卡")
    client = FakeClient(
        search_map={"甲": [same], "乙": [same]},
        batch={"SAME": same},
    )
    _code, out, _err = run(["--keywords", "甲,乙"], client)
    batches = [c for c in client.calls if c[0] == "memo_batch_get"]
    check("跨关键词同 id 只取一次全文",
          sum(len(b[1]["ids"]) for b in batches) == 1, batches)
    check("汇总为 1 张", "[汇总] 唯一卡 1 张" in out, out[-120:])


def test_no_full():
    client = FakeClient(search_map={"甲": [card("A", "概念甲")]})
    _code, out, _err = run(["--keywords", "甲", "--no-full"], client)
    check("--no-full 不调 batch_get",
          all(c[0] != "memo_batch_get" for c in client.calls), client.calls)
    check("--no-full 显式声明未取正文", "未取正文" in out, out[-120:])
    # 抬头声明「末行才是计数」：接 `| head` 截掉末行后，正文看着正常，没有这句
    # 提醒就分不清「查过、无命中」与「没读到结论」。
    check("抬头声明末行是计数依据", "[汇总]" in out and "截断" in out, out[:120])


def test_failure_not_empty():
    client = FakeClient(fail_on="memo_search")
    code, out, err = run(["--keywords", "甲"], client)
    check("云端失败退出码非 0", code == 1, code)
    check("失败明确区别于无命中",
          "不等于无命中" in err and "无命中" not in out, (out, err))


def test_recommended_writes_postcheck():
    """复盘路跑过即落凭证：关账闸门据它判「第 10 步有没有做」。

    只打印「已复查」不算数——凭证才是可回读的证据；`--keywords` 那一路不该写。
    """
    import tempfile
    dirp = Path(tempfile.mkdtemp(prefix="postcheck_dedup_"))
    os.environ["FLOMO_POSTCHECK_DIR"] = str(dirp)
    client = FakeClient(recommended=[card("R1", "邻卡一")],
                        batch={"R1": card("R1", "邻卡一")})
    code, _out, _err = run(["--id", "SELF"], client)
    check("复盘路写了凭证", (dirp / "SELF.json").exists(), code)
    client2 = FakeClient(search_map={"甲": [card("K1", "甲卡")]})
    run(["--keywords", "甲"], client2)
    check("关键词路不冒充复盘", sorted(x.name for x in dirp.iterdir()) == ["SELF.json"],
          sorted(x.name for x in dirp.iterdir()))


def test_recommended_mode():
    client = FakeClient(
        recommended=[card("R1", "邻卡一")],
        batch={"R1": card("R1", "邻卡一")},
    )
    code, out, _err = run(["--id", "SELF", "--limit", "5"], client)
    rec = [c for c in client.calls if c[0] == "memo_recommended"]
    check("复盘路按本卡 id 定向推荐",
          len(rec) == 1 and rec[0][1] == {"id": "SELF", "limit": 5}, rec)
    check("复盘路输出命中", "邻卡一" in out, out[:200])
    check("复盘路退出码 0", code == 0, code)


def test_bad_numeric_args():
    """`--limit abc` / `--max-full -1` 该给一行提示，而不是 traceback。

    此前两处直接写 `int(args[i + 1])`，用户打错一个字就得到一段调用栈；更糟的是
    `--max-full -1` 会被 `ids[:-1]` 静默变成「少读一张」。现在解析在 flomo_client，
    越界与非数字都抛 `UsageError`，由入口按本脚本的用法码退出。
    """
    for argv in (["--keywords", "x", "--limit", "abc"],
                 ["--keywords", "x", "--limit", "0"],
                 ["--keywords", "x", "--max-full", "-1"]):
        client = FakeClient()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = DD.cli_entry(lambda a=argv, c=client: DD.main(a, client=c),
                                errors=(FC.FlomoError,), usage_code=1)
        label = f"{argv[2]} {argv[3]}"
        check(f"{label}：退出码 1", code == 1, code)
        check(f"{label}：一行提示、不冒 traceback",
              err.getvalue().startswith("[失败] ") and "Traceback" not in err.getvalue(),
              err.getvalue())
        check(f"{label}：未发起任何云端调用", client.calls == [], client.calls)


def test_bad_option_syntax():
    """缺值 / 重复 / 未知三类各有说法，且都不发起云端调用。

    旧循环把 `--ids`（落在末尾，漏了值）报成「未知参数：--ids」——用户会去翻文档确认
    选项名，实际只是漏了值；而 `--ids A --ids B` 只读 B 且不吭声，「以为核过两张」正是
    查重最该防的事。
    """
    cases = [
        (["--ids"], "缺少参数值", "缺值"),
        (["--keywords", "x", "--ids", "A", "--ids", "B"], "只能给一次", "重复 --ids"),
        (["--keywords", "x", "--bogus"], "未知参数：--bogus", "未知选项"),
        (["--keywords", "x", "AI/Agent"], "多余的参数", "值写在选项前面"),
    ]
    for argv, want, label in cases:
        client = FakeClient()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = DD.cli_entry(lambda a=argv, c=client: DD.main(a, client=c),
                                errors=(FC.FlomoError,), usage_code=1)
        msg = err.getvalue()
        check(f"{label}：退出码 1", code == 1, code)
        check(f"{label}：提示含「{want}」", want in msg, msg)
        check(f"{label}：未发起任何云端调用", client.calls == [], client.calls)


def test_concept_line_with_blank_after_tags():
    """标签行与概念名之间被云端插入空行时，===== 头部仍要显示概念名。

    此前全文段直接取 `content.split("\\n")[1]`，那一行是空串，标题位显示为空；
    检索命中段先滤空行，同一张卡两处不一致。
    """
    spaced = {
        "id": "S1",
        "word_count": 331,
        "tags": ["环境/奖项"],
        "content": "#环境/奖项\n\n概念甲\n\n正文内容",
    }
    client = FakeClient(batch={"S1": spaced})
    code, out, _err = run(["--ids", "S1"], client)
    header = next((ln for ln in out.splitlines() if ln.startswith("===== ")), "")
    check("空行形态：===== 头部带概念名", header.endswith("| 概念甲"), header)
    check("空行形态：退出码 0", code == 0, code)


def test_candidate_aggregation():
    """候选先按签名+标签聚合再排全文顺序：目标命中优先，同签名多卡不挤占名额。"""
    noise = [card(f"N{i:02d}", f"噪声{i}") for i in range(10)]
    target = card("T1", "目标")
    same = card("T2", "目标")
    ext = card("E1", "目标扩展")
    all_cards = [*noise, target, same, ext]
    client = FakeClient(
        search_map={"目标": all_cards},
        batch={c["id"]: c for c in all_cards},
    )
    code, out, _err = run(["--keywords", "目标", "--max-full", "3", "--limit", "20"], client)
    fetched = [mid for c in client.calls if c[0] == "memo_batch_get"
               for mid in c[1]["ids"]]
    check("聚合摘要输出组数与同签名组", "候选聚合" in out and "同签名多卡 1 组" in out,
          out[:500])
    check("精确命中概念优先进入全文", "T1" in fetched, fetched)
    check("同签名组列出全部卡 id", "T1" in out and "T2" in out, out[:500])
    check("聚合路径退出码 0", code == 0, code)


def _dated_card(mid: str, day: str, concept: str = "") -> dict:
    c = card(mid, concept or f"概念{mid}")
    c["created_at"] = day + " 10:00:00"
    return c


class PagedClient:
    """按 `end_date` 过滤并模拟服务端单页 50 条的检索回包。"""

    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def tool(self, name, args=None):
        args = dict(args or {})
        self.calls.append((name, args))
        if name == "memo_search":
            end = args.get("end_date") or "9999-12-31"
            rows = [m for m in self.rows if m["created_at"][:10] <= end]
            rows.sort(key=lambda m: m["created_at"], reverse=True)
            return {"structuredContent": {"memos": rows[:args.get("limit", 10)]}}
        if name == "memo_batch_get":
            return {"structuredContent": {"memos": []}}
        raise AssertionError(f"未预置的工具调用：{name}")


def test_duplicate_hits_and_page_cap():
    """跨关键词同 id 只打印一次快照；单次请求遵守服务端 50 上限。"""
    same = card("SAME", "同一张卡")
    client = FakeClient(search_map={"甲": [same], "乙": [same]}, batch={"SAME": same})
    code, out, _err = run(["--keywords", "甲,乙", "--limit", "100"], client)
    searches = [c[1] for c in client.calls if c[0] == "memo_search"]
    check("单次请求按 50 发", all(a.get("limit") == 50 for a in searches), searches)
    listed = [ln for ln in out.splitlines()
              if ln.lstrip().startswith("SAME | 100 字 | AI/测试 | 同一张卡")]
    fulls = [ln for ln in out.splitlines()
             if ln.startswith("===== SAME | 100 字 | AI/测试 | 同一张卡")]
    check("重复命中只打印一次快照", len(listed) == 1 and len(fulls) == 1,
          (listed, fulls))
    check("重复命中在抬头计数", "已见 1 条跳过" in out, out[:300])
    check("退出码 0", code == 0, code)


def test_limit_paginates_beyond_50():
    """--limit 70 要按日期游标翻页取满，不再停在 50 条。"""
    base = datetime(2026, 1, 1)
    rows = [_dated_card(f"P{i:03d}", (base + timedelta(days=i)).strftime("%Y-%m-%d"))
            for i in range(70)]
    client = PagedClient(rows)
    code, out, _err = run(["--keywords", "甲", "--limit", "70", "--no-full"], client)
    searches = [a for n, a in client.calls if n == "memo_search"]
    check("按日期游标翻页取超过 50 条",
          len(searches) == 2 and searches[0].get("limit") == 50
          and "end_date" in searches[1] and "→ 70 条" in out,
          (searches, out[:300]))
    check("翻页次数在抬头可见", "翻页 2 次" in out, out[:300])
    check("汇总计满 70 张", "[汇总] 唯一卡 70 张" in out, out[-200:])
    check("退出码 0", code == 0, code)


def test_limit_stalled_is_explicit():
    """整页同一天导致日期游标无法前进时，明确标截断而不是冒充已扫完。"""
    day = datetime(2026, 1, 1).strftime("%Y-%m-%d")
    rows = [_dated_card(f"S{i:03d}", day) for i in range(60)]
    client = PagedClient(rows)
    code, out, err = run(["--keywords", "甲", "--limit", "80", "--no-full"], client)
    check("同日满页无法前进时输出标截断",
          "截断：日期游标无法前进" in out and "→ 50 条" in out, out[:300])
    check("告警写明日期游标无法前进", "日期游标无法前进" in err, err[:200])
    check("退出码 0（清单仍可用）", code == 0, code)


def test_tag_exact_filter():
    """`--tag` 的服务端模糊命中要按卡片 tags 精确过滤，且不挤占 --limit 名额。"""
    wrong = card("W", "别簇卡")
    wrong["tags"] = ["科技/机器人学"]
    right = card("R", "本簇卡")
    right["tags"] = ["科技/机器人"]
    client = FakeClient(
        search_map={"tag:科技/机器人": [wrong, right]},
        batch={"R": right},
    )
    code, out, _err = run(
        ["--tag", "科技/机器人", "--limit", "1", "--no-full"], client)
    check("非本标签命中被精确过滤并计数",
          "→ 1 条" in out and "过滤非本标签命中 1 条" in out
          and "W |" not in out and "R |" in out and code == 0,
          out[:400])


if __name__ == "__main__":
    for fn in (test_per_keyword_calls, test_id_dedup_and_batching,
               test_default_full_cap_is_explicit, test_explicit_ids,
               test_id_and_keywords_together, test_dedup_across_keywords,
               test_no_full, test_failure_not_empty, test_recommended_mode,
               test_bad_numeric_args, test_recommended_writes_postcheck, test_bad_option_syntax,
               test_concept_line_with_blank_after_tags,
               test_candidate_aggregation, test_duplicate_hits_and_page_cap,
               test_limit_paginates_beyond_50, test_limit_stalled_is_explicit,
               test_tag_exact_filter):
        fn()
    ok = all(RESULTS)
    print(f"\n{'全部通过' if ok else '存在失败'}（{len(RESULTS)} 项）")
    sys.exit(0 if ok else 1)
