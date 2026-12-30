#!/usr/bin/env python3
"""scan_rule_lines.py 回归用例（离线，只测纯判定函数）。

为什么单独钉：存量卡里的水平分隔线长期被当成「云端渲染差异」认领后放行，
扫描器若把 `- 要点` 这类列表项也判成命中，就会逼人删正文；反过来漏掉 `* * *`
（`---` 写入后被云端改成的形态）又等于扫了个空。

用法：python tests/test_scan_rule_lines.py   退出码 0=全过，1=有失败。
"""

COVERS = ("scan_rule_lines",)

import contextlib
import importlib.util
import io
import json
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

_spec = importlib.util.spec_from_file_location("scan_rule_lines", SCRIPT_DIR / "scan_rule_lines.py")
SRL = importlib.util.module_from_spec(_spec)
sys.modules["scan_rule_lines"] = SRL
_spec.loader.exec_module(SRL)


CASES = [
    ("三连横线判命中",
     "#科技/软件\n某概念\n\n要点：\n- 甲\n---\n- 乙\n", True),
    ("云端回写形态判命中",
     "#科技/软件\n某概念\n\n要点：\n- 甲\n* * *\n- 乙\n", True),
    ("三连星号判命中",
     "#科技/软件\n某概念\n\n要点：\n- 甲\n***\n- 乙\n", True),
    ("三连下划线判命中",
     "#科技/软件\n某概念\n\n要点：\n- 甲\n___\n- 乙\n", True),
    ("连字符列表不误判",
     "#科技/软件\n某概念\n\n要点：\n- 甲\n- 乙\n", False),
    ("正文里的破折号不误判",
     "#科技/软件\n某概念\n\n要点：\n- 甲——乙\n", False),
    ("代码里的连字符不误判",
     "#科技/软件\n某概念\n\n要点：\n- 命令行写 rm -rf 会出事\n", False),
]


def run_case(name, content, want_hit):
    lines = SRL.rule_lines(content)
    ok = bool(lines) == want_hit
    print(f"{'PASS' if ok else 'FAIL'}  {name}: 行 {lines}，期望{'命中' if want_hit else '干净'}")
    return ok


def _card(mid, day, body="正文内容", tags=("A/甲",)):
    content = f"#{tags[0]}\n概念{mid}\n\n{body}\n"
    return {"id": mid, "word_count": len(content), "tags": list(tags),
            "content": content, "created_at": day + " 10:00:00"}


class PagedRuleClient:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def tool(self, name, args=None):
        args = dict(args or {})
        self.calls.append((name, args))
        if name == "memo_search":
            end = args.get("end_date") or "9999-12-31"
            tag = args.get("tag", "")
            rows = [m for m in self.rows if tag in m["tags"] and m["created_at"][:10] <= end]
            rows.sort(key=lambda m: m["created_at"], reverse=True)
            return {"structuredContent": {"memos": rows[:args.get("limit", 50)]}}
        if name == "memo_batch_get":
            want = set(args.get("ids") or [])
            return {"structuredContent": {"memos": [m for m in self.rows if m["id"] in want]}}
        raise AssertionError(f"未预置的工具调用：{name}")


def run_main(argv, client):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = SRL.main(argv, client=client)
    return code, out.getvalue()


def test_paging_and_completeness():
    base = datetime(2026, 1, 1)
    rows = [_card(f"R{i:03d}", (base + timedelta(days=i)).strftime("%Y-%m-%d"),
                  body=("正文\n---\n续" if i == 0 else "正文"))
            for i in range(70)]
    client = PagedRuleClient(rows)
    code, out = run_main(["--tags", "A/甲"], client)
    searches = [a for n, a in client.calls if n == "memo_search"]
    ok1 = (len(searches) >= 2 and "end_date" in searches[1]
           and "[命中] 1 张" in out and "R000" in out and code == 1)
    print(("PASS" if ok1 else "FAIL") + "  默认翻页取尽，第 51 张之后的卡也参与判定"
          + ("" if ok1 else f"  <- code={code}, searches={searches}, out={out[-240:]}"))

    day = base.strftime("%Y-%m-%d")
    same = [_card(f"S{i:03d}", day) for i in range(60)]
    client2 = PagedRuleClient(same)
    code2, out2 = run_main(["--tags", "A/甲"], client2)
    ok2 = (code2 == 2 and "（截断）" in out2 and "日期游标无法前进" in out2
           and "[未完成]" in out2 and "[干净]" not in out2)
    print(("PASS" if ok2 else "FAIL") + "  同日超单页标截断并退出 2，不判干净"
          + ("" if ok2 else f"  <- code={code2}, out={out2[-300:]}"))

    client3 = PagedRuleClient(rows[:2])
    code3, out3 = run_main(["--tags", "A/甲", "--limit", "1"], client3)
    ok3 = code3 == 2 and "达到 --limit 1" in out3 and "[干净]" not in out3
    print(("PASS" if ok3 else "FAIL") + "  显式 --limit 未取尽标截断退出 2"
          + ("" if ok3 else f"  <- code={code3}, out={out3[-260:]}"))

    class TreeTruncatedClient(PagedRuleClient):
        def tool(self, name, args=None):
            args = dict(args or {})
            if name == "tag_tree":
                self.calls.append((name, args))
                prefix = args.get("prefix") or ""
                if not prefix:
                    return {"structuredContent": {"tags": ["A/甲", "B/乙"], "total": 3}}
                if prefix == "A":
                    return {"structuredContent": {"tags": ["A/甲"], "total": 1}}
                return {"structuredContent": {"tags": ["B/乙"], "total": 2}}
            return super().tool(name, args)

    tmp = Path(tempfile.mkdtemp())
    try:
        jp = tmp / "rule.json"
        client4 = TreeTruncatedClient([_card("A1", day)])
        code4, out4 = run_main(["--json", str(jp)], client4)
        data = json.loads(jp.read_text(encoding="utf-8")) if jp.exists() else {}
        ok4 = (code4 == 2 and "标签树未取全" in out4 and "[干净]" not in out4
               and bool(data.get("truncated")) and data.get("failed") == [])
        print(("PASS" if ok4 else "FAIL") + "  标签树补全截断计入不完整并写 JSON"
              + ("" if ok4 else f"  <- code={code4}, out={out4[-300:]}, data={data}"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return ok1 and ok2 and ok3 and ok4


def main():
    ok = True
    for name, content, want in CASES:
        ok = run_case(name, content, want) and ok
    ok = test_paging_and_completeness() and ok
    print(f"{'全部通过' if ok else '有失败'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
