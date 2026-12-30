#!/usr/bin/env python3
"""scan_truncated.py 的离线回归用例（不联网）。

钉住四件事，每一条都对应一个真实踩过的坑：
1. **候选只取 id，绝不拿检索回包的 content 判正文**——那个 content 本身就是截断的，
   用它判会得到成片假阳性（实测搜「此处省略」41 张，真实正文命中 0 张）；
2. 命中只在 `memo_batch_get` 的真实正文里认定，且必须报出 id / 标记 / 修复口径；
3. **取不到正文 ≠ 干净**：任一云端调用失败即退出码 2，不许把「没读到」报成「没问题」；
4. 分批不超单批上限。

退出码 0 = 全部通过。
"""

COVERS = ("scan_truncated",)

import contextlib
import io
import json
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

ST = None
FC = None
RESULTS = []


def _load():
    global ST, FC
    import importlib.util
    for name, fn in (("flomo_client", "flomo_client.py"), ("scan_truncated", "scan_truncated.py")):
        spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR / fn)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        if name == "scan_truncated":
            ST = mod
        else:
            FC = mod


_load()


def check(label, ok, detail=""):
    RESULTS.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f"  <- {detail}"))


def card(mid, concept, body="正文内容", tags=("AI/测试",)):
    content = f"#{tags[0]}\n{concept}\n\n{body}\n"
    return {"id": mid, "word_count": len(content), "tags": list(tags), "content": content}


class FakeClient:
    def __init__(self, search=None, batch=None, tags=None, fail_on=None, max_per_call=None,
                 stamp_tag=True):
        self.calls = []
        # 模拟「回包挤不下」：一次最多只回这么多条，其余静默丢掉
        self.max_per_call = max_per_call
        # search: tag -> [memo]；这些 memo 的 content 模拟「检索回包」——可以是截断的
        self.search = search or {}
        # batch: id -> memo；这是「真实正文」，判定只看它
        self.batch = batch or {}
        self.tags = tags if tags is not None else []
        self.fail_on = fail_on
        # 默认把预置卡片的 tags 对齐到所查标签（旧用例只关心检索映射）；
        # 专门测精确标签过滤时传 stamp_tag=False。
        self.stamp_tag = stamp_tag

    def init(self):
        pass

    def tool(self, name, args=None):
        args = dict(args or {})
        self.calls.append((name, args))
        if self.fail_on and name == self.fail_on:
            raise FC.FlomoError("boom")
        if name == "memo_search":
            tag = args.get("tag", "")
            memos = self.search.get(tag, [])
            if self.stamp_tag and tag:
                memos = [dict(m, tags=[tag]) for m in memos]
            return {"structuredContent": {"memos": memos}}
        if name == "memo_batch_get":
            ids = args.get("ids") or []
            memos = [self.batch[i] for i in ids if i in self.batch]
            if self.max_per_call is not None:
                memos = memos[:self.max_per_call]
            return {"structuredContent": {"memos": memos}}
        if name == "tag_tree":
            # 真实回包给的是字符串列表（曾按对象取 path 而 AttributeError），
            # 用例按真实形态构造，避免脚本里两种形态各写一份解法的坑再犯。
            return {"structuredContent": {"tags": list(self.tags), "total": len(self.tags)}}
        raise AssertionError(f"未预置的工具调用：{name}")


def run(argv, client):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = ST.main(argv, client=client)
    return code, out.getvalue()


MARK = "...[此处省略419字]..."


def test_search_content_never_judged():
    """检索回包的 content 带占位符、真实正文干净 → 必须判干净（不拿回包判正文）。"""
    fake_search = card("A", "某概念", body="甲\n\n" + MARK + "\n\n乙")
    clean = card("A", "某概念", body="甲\n\n乙")
    client = FakeClient(search={"AI/测试": [fake_search]}, batch={"A": clean})
    code, out = run(["--tags", "AI/测试"], client)
    check("回包截断不被当成命中", "干净" in out and code == 0, out[-200:])
    check("确实只按 tag 取 id、再按 id 取正文",
          [c[0] for c in client.calls] == ["memo_search", "memo_batch_get"],
          [c[0] for c in client.calls])


def test_hit_detected_in_real_body():
    body = "甲\n\n" + MARK + "\n\n乙"
    client = FakeClient(search={"AI/测试": [card("A", "某概念")]},
                        batch={"A": card("A", "某概念", body=body)})
    code, out = run(["--tags", "AI/测试"], client)
    check("真实正文含占位符即命中", "命中" in out and code == 1, (code, out[-200:]))
    check("报出 id", "A" in out, out[-300:])
    check("报出标记原文", "此处省略419字" in out, out[-300:])
    check("报出概念名（便于人工定位）", "某概念" in out, out[-300:])
    check("给出修复口径", "publish --update-id" in out, out[-300:])


def test_failure_is_not_clean():
    """取正文失败必须退出码 2 且明说「不完整」，不得报干净。"""
    client = FakeClient(search={"AI/测试": [card("A", "某概念")]}, fail_on="memo_batch_get")
    code, out = run(["--tags", "AI/测试"], client)
    check("取正文失败 → 退出码 2", code == 2, code)
    check("明说扫描不完整", "不完整" in out, out[-300:])
    check("不把失败报成干净", "[干净]" not in out and "未完成" in out, out[-300:])


def test_tag_tree_failure_is_not_clean():
    client = FakeClient(tags=[], fail_on="tag_tree")
    code, out = run([], client)
    check("标签树取不到 → 退出码 2", code == 2, code)
    check("不静默扫 0 张当干净", "[干净]" not in out and "未完成" in out, out[-300:])


def test_silent_miss_is_not_clean():
    """云端「成功但少回一条」也是未完成：必须点名缺失 id 并退出码 2。"""
    client = FakeClient(search={"A/甲": [card("A", "甲概念"), card("B", "乙概念")]},
                        batch={"A": card("A", "甲概念")})  # B 故意不回
    code, out = run(["--tags", "A/甲"], client)
    check("少回一张 → 退出码 2", code == 2, code)
    check("点名缺失的 id", "B" in out, out[-300:])
    check("不据此判干净", "[干净]" not in out, out[-300:])


def test_short_reply_is_retried_one_by_one():
    """回包挤不下少回的，必须逐张补取——补到了就不是「未完成」。"""
    ids = ["A", "B", "C"]
    client = FakeClient(search={"A/甲": [card(i, f"概念{i}") for i in ids]},
                        batch={i: card(i, f"概念{i}") for i in ids}, max_per_call=2)
    code, out = run(["--tags", "A/甲"], client)
    check("少回后逐张补取 → 三张都读到", "候选 3 张" in out and code == 0, (code, out[-200:]))
    check("补取后不再报未完成", "[未完成]" not in out, out[-200:])
    singles = [c for c in client.calls if c[0] == "memo_batch_get" and len(c[1]["ids"]) == 1]
    check("补取按单张发（不是重发整批）", len(singles) == 1,
          [c[1].get("ids") for c in client.calls if c[0] == "memo_batch_get"])


def test_batching_and_dedup():
    ids = [f"ID{i:02d}" for i in range(12)]
    # 两张标签下重复出现同一批卡：去重后只取一次
    client = FakeClient(
        search={"A/甲": [card(i, f"概念{i}") for i in ids],
                "B/乙": [card(i, f"概念{i}") for i in ids]},
        batch={i: card(i, f"概念{i}") for i in ids},
    )
    code, out = run(["--tags", "A/甲,B/乙"], client)
    batches = [c for c in client.calls if c[0] == "memo_batch_get"]
    check("单批 ≤5 张", [len(b[1]["ids"]) for b in batches] == [5, 5, 2],
          [len(b[1]["ids"]) for b in batches])
    check("跨标签去重后 12 张", "候选 12 张" in out, out[-300:])
    check("退出码 0", code == 0, code)


def test_all_tags_path():
    client = FakeClient(search={"A/甲": [card("X", "概念X")]}, batch={"X": card("X", "概念X")},
                        tags=["A/甲", "B/乙"])
    _code, _out = run([], client)
    names = [c[0] for c in client.calls]
    check("默认走 tag_tree 再逐标签检索",
          names == ["tag_tree", "memo_search", "memo_search", "memo_batch_get"], names)
    check("两个标签都检索", [c[1].get("tag") for c in client.calls if c[0] == "memo_search"]
          == ["A/甲", "B/乙"],
          [c[1] for c in client.calls if c[0] == "memo_search"])


def test_json_written_when_incomplete():
    """扫描不完整时 --json 也必须落盘，并带上失败/缺失原因，不能只留旧文件。"""
    tmp = Path(tempfile.mkdtemp())
    try:
        p = tmp / "incomplete.json"
        client = FakeClient(search={"A/甲": [card("A", "某概念")]}, fail_on="memo_batch_get")
        code, _out = run(["--tags", "A/甲", "--json", str(p)], client)
        data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        check("不完整时 --json 仍落盘", p.exists(), p)
        check("JSON 记录 failed 与 missing",
              code == 2 and bool(data.get("failed")) and data.get("missing") == ["A"],
              (code, data))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_tag_tree_incomplete_is_not_clean():
    """顶层补全被截断时枚举只是下界，必须计入不完整并退出 2，不能判干净。"""
    class TreeTruncatedClient(FakeClient):
        def tool(self, name, args=None):
            args = dict(args or {})
            self.calls.append((name, args))
            if name == "tag_tree":
                prefix = args.get("prefix") or ""
                if not prefix:
                    return {"structuredContent": {"tags": ["A/甲", "B/乙"], "total": 3}}
                if prefix == "A":
                    return {"structuredContent": {"tags": ["A/甲"], "total": 1}}
                return {"structuredContent": {"tags": ["B/乙"], "total": 2}}
            if name == "memo_search":
                tag = args.get("tag", "")
                return {"structuredContent": {"memos": [card("A", "概念A", tags=("A/甲",))]}}                     if tag == "A/甲" else {"structuredContent": {"memos": []}}
            return super().tool(name, args)

    client = TreeTruncatedClient(batch={"A": card("A", "概念A", tags=("A/甲",))})
    code, out = run([], client)
    check("标签树补全截断 → 退出码 2", code == 2, code)
    check("标签树补全截断不判干净", "标签树未取全" in out and "[干净]" not in out,
          out[-300:])


def test_all_tags_total_checks():
    """顶层补齐后的最终条数不足 total、或回包没给 total，都不能当作枚举完整。"""
    class ShortClient(FakeClient):
        def __init__(self, with_total=True, **kw):
            super().__init__(**kw)
            self.with_total = with_total

        def tool(self, name, args=None):
            args = dict(args or {})
            self.calls.append((name, args))
            if name == "tag_tree":
                prefix = args.get("prefix") or ""
                if not prefix:
                    data = {"tags": ["A/甲", "B/乙"]}
                    if self.with_total:
                        data["total"] = 4
                    return {"structuredContent": data}
                if prefix == "A":
                    return {"structuredContent": {"tags": ["A/甲"], "total": 1}}
                return {"structuredContent": {"tags": ["B/乙"], "total": 1}}
            return super().tool(name, args)

    c1 = ShortClient(tags=["A/甲", "B/乙"])
    tags1, probs1 = ST.all_tags(c1)
    check("顶层补齐后仍少于 total 判未取全",
          tags1 == ["A/甲", "B/乙"] and any("2/4" in p for p in probs1), probs1)
    code1, out1 = run([], ShortClient(tags=["A/甲", "B/乙"]))
    check("最终条数不足 total 时退出 2 且不判干净",
          code1 == 2 and "2/4" in out1 and "[干净]" not in out1, (code1, out1[-260:]))

    c2 = ShortClient(with_total=False, tags=["A/甲", "B/乙"])
    _tags2, probs2 = ST.all_tags(c2)
    check("total 缺失判总数未知", any("总数未知" in p for p in probs2), probs2)
    code2, out2 = run([], ShortClient(with_total=False, tags=["A/甲", "B/乙"]))
    check("total 缺失时退出 2 且不判干净",
          code2 == 2 and "总数未知" in out2 and "[干净]" not in out2, (code2, out2[-260:]))


def test_write_json_atomic_failure():
    """原子写失败必须保留旧文件并清掉同目录临时文件。"""
    import cli_util as CU
    tmp = Path(tempfile.mkdtemp())
    try:
        p = tmp / "out.json"
        p.write_text('{"old": true}', encoding="utf-8")
        real_replace = CU.os.replace

        def boom(_src, _dst):
            raise OSError("模拟磁盘写失败")

        CU.os.replace = boom
        raised = False
        try:
            CU.write_json(p, {"new": True})
        except OSError:
            raised = True
        finally:
            CU.os.replace = real_replace
        leftovers = [x.name for x in tmp.iterdir() if x.name != "out.json"]
        check("写入失败保留旧文件并清理临时文件",
              raised and p.read_text(encoding="utf-8") == '{"old": true}' and not leftovers,
              (raised, leftovers, p.read_text(encoding="utf-8")))

        p2 = tmp / "out.txt"
        p2.write_text("旧文本", encoding="utf-8")
        CU.os.replace = boom
        raised2 = False
        try:
            CU.write_text(p2, "新文本")
        except OSError:
            raised2 = True
        finally:
            CU.os.replace = real_replace
        leftovers2 = sorted(x.name for x in tmp.iterdir() if x.name not in ("out.json", "out.txt"))
        check("文本原子写失败保留旧文件并清理临时文件",
              raised2 and p2.read_text(encoding="utf-8") == "旧文本" and not leftovers2,
              (raised2, leftovers2))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cli_util_read_helpers():
    import cli_util as CU
    tmp = Path(tempfile.mkdtemp())
    try:
        ok = tmp / "ok.json"
        ok.write_text('{"a": 1}', encoding="utf-8")
        arr = tmp / "arr.json"
        arr.write_text("[1, 2]", encoding="utf-8")
        bad = tmp / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        check("read_json_dict 读对象", CU.read_json_dict(ok) == {"a": 1})
        check("read_json_dict 非对象返回 None", CU.read_json_dict(arr) is None)
        check("read_json_dict 坏 JSON 返回 None", CU.read_json_dict(bad) is None)
        check("read_json_dict 缺文件返回 None", CU.read_json_dict(tmp / "none.json") is None)
        check("read_json 仍能读数组", CU.read_json(arr) == [1, 2])
        check("finite_float 只认有限数值",
              CU.finite_float(3) == 3.0 and CU.finite_float(1.5) == 1.5
              and CU.finite_float(True) is None and CU.finite_float("3") is None
              and CU.finite_float(float("nan")) is None and CU.finite_float(None) is None)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_marker_forms():
    check("半角括号 + 省略号上下文", ST.find_truncation("甲\n" + MARK + "\n乙") == ["[此处省略419字]"])
    check("全角括号与空格", ST.find_truncation("［此处省略 12 字］") == ["［此处省略 12 字］"])
    check("无数字形态", ST.find_truncation("[此处省略若干字]") == ["[此处省略若干字]"])
    check("散文「不可省略」不误判", ST.find_truncation("分割假设一般不可省略") == [])
    check("纯文本无标记", ST.find_truncation("正文完整，甲乙丙") == [])


def test_json_output():
    tmp = Path(tempfile.mkdtemp())
    try:
        p = tmp / "hits.json"
        client = FakeClient(search={"A/甲": [card("A", "某概念")]},
                           batch={"A": card("A", "某概念", body="甲\n" + MARK + "\n乙")})
        code, _out = run(["--tags", "A/甲", "--json", str(p)], client)
        ok = p.exists()
        data = json.loads(p.read_text(encoding="utf-8")) if ok else {}
        check("--json 落盘", ok and data.get("candidates") == 1, (ok, data.get("candidates")))
        check("落盘内容含命中 id", [h["id"] for h in data.get("hits", [])] == ["A"], data)
        check("命中时退出码仍为 1", code == 1, code)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class PagedScanClient:
    """按 `end_date` 过滤并模拟服务端单页 50 条的检索/取正文客户端。"""

    def __init__(self, rows, tag="A/甲"):
        self.rows = rows
        self.tag = tag
        self.calls = []

    def init(self):
        pass

    def tool(self, name, args=None):
        args = dict(args or {})
        self.calls.append((name, args))
        if name == "memo_search":
            end = args.get("end_date") or "9999-12-31"
            rows = [m for m in self.rows
                    if self.tag in m["tags"] and m["created_at"][:10] <= end]
            rows.sort(key=lambda m: m["created_at"], reverse=True)
            return {"structuredContent": {"memos": rows[:args.get("limit", 50)]}}
        if name == "memo_batch_get":
            wanted = set(args.get("ids") or [])
            return {"structuredContent": {"memos": [
                m for m in self.rows if m["id"] in wanted]}}
        raise AssertionError(f"未预置的工具调用：{name}")


def _dated(mid, day, tags=("A/甲",)):
    c = card(mid, f"概念{mid}", tags=tags)
    c["created_at"] = day + " 10:00:00"
    return c


def test_default_limit_pages_all():
    """默认 --limit 0：超过单页 50 张时按日期游标翻页取尽，不静默停在 50。"""
    base = datetime(2026, 1, 1)
    rows = [_dated(f"P{i:03d}", (base + timedelta(days=i)).strftime("%Y-%m-%d"))
            for i in range(70)]
    client = PagedScanClient(rows)
    code, out = run(["--tags", "A/甲"], client)
    searches = [a for n, a in client.calls if n == "memo_search"]
    check("默认按日期游标翻页取全 70 张",
          len(searches) >= 2 and "end_date" in searches[1]
          and "→ 70 张" in out and "候选 70 张" in out,
          (searches, out[:300]))
    check("取尽时退出码 0 且不标截断",
          code == 0 and "（截断）" not in out and "取数被截断" not in out
          and "[干净]" in out, (code, out[-200:]))


def test_stalled_tag_is_incomplete():
    """整页同一天导致日期游标无法前进时，标不完整并退出码 2。"""
    day = datetime(2026, 1, 1).strftime("%Y-%m-%d")
    rows = [_dated(f"S{i:03d}", day) for i in range(60)]
    client = PagedScanClient(rows)
    code, out = run(["--tags", "A/甲"], client)
    check("同日超单页 → 截断并退出码 2",
          code == 2 and "→ 50 张（截断）" in out and "日期游标无法前进" in out,
          (code, out[-400:]))
    check("截断时不判干净", "[干净]" not in out and "不完整" in out, out[-300:])


def test_explicit_limit_truncation_is_incomplete():
    """显式 --limit 收窄导致没取完时，同样明说截断并退出码 2。"""
    base = datetime(2026, 1, 1)
    rows = [_dated("L1", (base + timedelta(days=1)).strftime("%Y-%m-%d")),
            _dated("L2", base.strftime("%Y-%m-%d"))]
    client = PagedScanClient(rows)
    code, out = run(["--tags", "A/甲", "--limit", "1"], client)
    check("达到 --limit 未取尽 → 退出码 2",
          code == 2 and "达到 --limit 1" in out and "截断" in out, (code, out[-300:]))


def test_tag_fuzzy_hit_filtered():
    """服务端模糊返回的非本标签卡不进入候选。"""
    wrong = card("W", "别簇", tags=("A/甲学",))
    right = card("R", "本簇", tags=("A/甲",))

    class FuzzyClient(FakeClient):
        def tool(self, name, args=None):
            if name == "memo_search":
                self.calls.append((name, dict(args or {})))
                return {"structuredContent": {"memos": [wrong, right]}}
            return super().tool(name, args)

    client = FuzzyClient(batch={"R": right})
    _code, out = run(["--tags", "A/甲"], client)
    batch_ids = [i for n, a in client.calls if n == "memo_batch_get" for i in a.get("ids", [])]
    check("非本标签命中不进候选", batch_ids == ["R"] and "候选 1 张" in out, (batch_ids, out))


def main():
    test_search_content_never_judged()
    test_hit_detected_in_real_body()
    test_failure_is_not_clean()
    test_tag_tree_failure_is_not_clean()
    test_silent_miss_is_not_clean()
    test_short_reply_is_retried_one_by_one()
    test_batching_and_dedup()
    test_all_tags_path()
    test_marker_forms()
    test_json_output()
    test_json_written_when_incomplete()
    test_tag_tree_incomplete_is_not_clean()
    test_all_tags_total_checks()
    test_write_json_atomic_failure()
    test_cli_util_read_helpers()
    test_default_limit_pages_all()
    test_stalled_tag_is_incomplete()
    test_explicit_limit_truncation_is_incomplete()
    test_tag_fuzzy_hit_filtered()
    bad = RESULTS.count(False)
    print(f"\n{len(RESULTS)} 项断言，{len(RESULTS) - bad} 通过，{bad} 失败")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
