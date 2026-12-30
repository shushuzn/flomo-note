#!/usr/bin/env python3
"""检索回执回归用例（离线，不联网）。

钉住一件事：`search_url` 必须是搜来的，不能是猜出来的文档页地址。
旧闸门只校验「抓得到」「页面里有这个词」——docs.python.org 这种随手能猜到的地址
两条都满足，于是凭证全绿而一次检索都没做。回执把这件事从「自述」改成「举证」。
退出码 0 = 全部通过。
"""

COVERS = ("receipt_util",)

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import receipt_util

RESULTS = []


def check(label, ok, detail=""):
    RESULTS.append(ok)
    line = f"{'PASS' if ok else 'FAIL'}  {label}"
    if not ok and detail:
        line += f"\n      {detail}"
    print(line)


tmp = Path(tempfile.mkdtemp(prefix="receipts_"))
os.environ["FLOMO_RECEIPT_PATH"] = str(tmp / "search_receipts.json")

try:
    # ① 记一条回执后，地址可被认到
    receipt_util.add("某合金相 定义", [
        {"title": "某合金相 - 材料百科", "url": "https://example.org/a", "snippet": "某合金相是..."},
    ], engine="bing")
    ok, why = receipt_util.find_url("https://example.org/a")
    check("记入回执后地址被认到", ok, why)

    # ② 协议、www.、末尾斜杠、锚点不参与比对（同一页的不同写法算同一页）
    ok, why = receipt_util.find_url("http://www.example.org/a/#top")
    check("同一地址的不同写法算命中", ok, why)

    # ③ 查询串保留：?id=1199 与 ?id=1200 是两份材料，不得互相顶替
    receipt_util.add("某通知", [
        {"title": "通知 1199", "url": "https://example.org/doc?id=1199"},
    ], engine="baidu")
    ok, _ = receipt_util.find_url("https://example.org/doc?id=1199")
    ok2, why2 = receipt_util.find_url("https://example.org/doc?id=1200")
    check("查询串相同才命中", ok and not ok2, why2)

    # ④ 手填的文档页（从没搜过）必须认不到——这正是要拦的形态
    ok, why = receipt_util.find_url("https://docs.python.org/zh-cn/3/library/ssl.html")
    check("没搜过的文档页认不到", not ok, why)

    # ⑤ 过期回执失效：昨天的搜索结果不给今天的卡作证
    old = tmp / "old.json"
    old.write_text(json.dumps({"receipts": [{
        "ts": int(time.time()) - 72 * 3600, "query": "旧查询", "source": "test",
        "results": [{"title": "旧页", "url": "https://example.org/old"}]}]},
        ensure_ascii=False), encoding="utf-8")
    ok, why = receipt_util.find_url("https://example.org/old", path=old)
    check("过期回执失效", not ok and "小时前" in why and "最近一条" in why, why)

    # ⑤b 回执文件里混入非对象条目、非数字时间戳、非列表 results：跳过坏项，不崩
    corrupt = tmp / "corrupt.json"
    corrupt.write_text(json.dumps({"receipts": [
        ["不是对象"],
        {"ts": "坏", "query": "坏时间", "results": [
            {"title": "坏时间页", "url": "https://example.org/badts"}]},
        {"ts": int(time.time()), "query": "坏结果", "results": "不是列表"},
        {"ts": int(time.time()), "query": "好回执", "results": [
            {"title": "好页", "url": "https://example.org/good"}]},
    ]}, ensure_ascii=False), encoding="utf-8")
    ok_bad, why_bad = receipt_util.find_url("https://example.org/badts", path=corrupt)
    check("坏时间戳回执不崩且不冒充有效", not ok_bad and "回执" in why_bad, why_bad)
    ok_good, why_good = receipt_util.find_url("https://example.org/good", path=corrupt)
    check("坏条目存在时仍能认到后面的好回执", ok_good, why_good)
    check("load 过滤非对象条目", len(receipt_util.load(corrupt)) == 3,
          receipt_util.load(corrupt))
    arr = tmp / "arr_root.json"
    arr.write_text("[1, 2]", encoding="utf-8")
    check("回执根为非列表按空处理", receipt_util.load(arr) == [])

    # ⑥ 空回执与空地址都不假装通过
    ok, why = receipt_util.find_url("https://example.org/a", path=tmp / "none.json")
    check("没有回执文件即不通过", not ok, why)
    ok, why = receipt_util.find_url("")
    check("空地址不通过", not ok, why)

    # ⑦ 平台搜索结果用 --import 记入，与手填地址区分开
    src = tmp / "platform.json"
    src.write_text(json.dumps({"results": [
        {"title": "平台结果", "url": "https://example.org/platform", "snippet": "平台摘要"}]},
        ensure_ascii=False), encoding="utf-8")
    env = {**os.environ, "FLOMO_RECEIPT_PATH": str(tmp / "import_receipts.json")}
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "search_web.py"),
                        "--import", str(src), "--query", "平台查询词"],
                       cwd=ROOT, capture_output=True, timeout=60, env=env)
    check("--import 记入成功", p.returncode == 0,
          (p.stdout + p.stderr).decode("utf-8", "replace")[:160])
    ok, why = receipt_util.find_url("https://example.org/platform",
                                    path=tmp / "import_receipts.json")
    check("平台结果记入后可被认到", ok, why)

    # ⑦b 平台原始文本也能直接 --import：自动提取 URL 与相邻行标题
    raw_src = tmp / "platform_raw.txt"
    raw_src.write_text("1. 平台文本结果：某主题说明 https://example.org/raw-a\n"
                       "- 另一个结果\n  链接：https://example.org/raw-b\n",
                       encoding="utf-8")
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "search_web.py"),
                        "--import", str(raw_src), "--query", "平台文本查询"],
                       cwd=ROOT, capture_output=True, timeout=60, env=env)
    ok_a, why_a = receipt_util.find_url("https://example.org/raw-a",
                                        path=tmp / "import_receipts.json")
    ok_b, why_b = receipt_util.find_url("https://example.org/raw-b",
                                        path=tmp / "import_receipts.json")
    check("--import 原始文本自动提取链接并落回执",
          p.returncode == 0 and ok_a and ok_b,
          (p.stdout + p.stderr).decode("utf-8", "replace")[:160] + f" / {why_a} / {why_b}")

    # ⑧ --import 缺 --query 必须拒绝：没有查询词的回执证明不了搜的是什么
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "search_web.py"),
                        "--import", str(src)], cwd=ROOT, capture_output=True, timeout=60, env=env)
    check("--import 缺查询词被拒", p.returncode != 0,
          (p.stdout + p.stderr).decode("utf-8", "replace")[:160])

    # ⑨ check_terms 把问题逐条报出来（写卡闸门直接用它）
    problems = receipt_util.check_terms([
        {"term": "甲", "search_url": "https://example.org/a"},
        {"term": "乙", "search_url": "https://docs.python.org/zh-cn/3/library/ssl.html"},
        {"term": "丙", "search_url": ""},
    ])
    check("check_terms 逐条报出问题", len(problems) == 2
          and "回执" in problems[0] and "缺 search_url" in problems[1],
          " / ".join(problems)[:200])
finally:
    os.environ.pop("FLOMO_RECEIPT_PATH", None)

failed = RESULTS.count(False)
if failed:
    print(f"[结果] {failed} 项失败")
    sys.exit(1)
print("[结果] 全过")
