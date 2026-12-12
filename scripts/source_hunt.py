#!/usr/bin/env python3
"""source_hunt.py — 只给主题/术语时的自动取源（流程第 1 步的检索分支）。

为什么要有它：用户发一个词（`绿债`）时，正确动作是**自己去检索并抓回一篇能支撑
写卡的材料**，而不是回一句「请给我链接」。把执行者该做的检索推回用户，等于让
流程在原地空转：词已经说明要写什么，链不链接是执行侧该解决的事。

做法固定成一条链，每一步都有判据、失败也不回头问用户：
  1. 同词已有平台搜索回执（未过期）→ 直接用回执里的地址当候选，不再打引擎；
     没有回执才 `search_web` 现搜（引擎直连那一路，与流程第 2 步同一实现）；
  2. 按结果顺序逐条真抓，抽正文、裁首尾噪音；
  3. 只收「术语词块在正文里真的出现」且长度过阈的那一条——抓到 200 却讲别的，
     正是本脚本要挡的假成功；
  4. 落到 `_tmp/article_<slug>.txt` 并 `open_round` 开账，后面接的就是常规流程：
     Read 读回 → 列对象 → 定标签 → 查重 → …。

抓不到就非 0 退出并点名每条候选被否的原因（长度不足 / 词块不命中 / 抓取失败），
**不返回「没有这个说法」**——那是把网络问题读成事实问题。

用法：
  python scripts/source_hunt.py "绿债"
  python scripts/source_hunt.py "绿债" --query "绿债 市场规模 2026" --min-chars 1200
  python scripts/source_hunt.py "转型金融" --max-try 6 --json _tmp/hunt.json
  python scripts/source_hunt.py "豆包工作 接入更多模型" --engines sogou_wechat
    （只做搜狗微信候选发现；结果仍是 /link 跳转页，抓正文须另给微信直链）

退出码：
  0  已取到材料并开账（打印采用链接与落盘路径）
  1  所有候选都没过判据，或搜索无一路可信
  2  用法错误
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fetch_article as FA
import receipt_util as RU
import round_ledger
import search_web as SW
from cli_util import Opt, UsageError, cli_entry, force_utf8, parse_options

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MIN_CHARS = 600
DEFAULT_MAX_TRY = 5

_OPTS = [
    Opt("--query", "query", default=""),
    Opt("--min-chars", "min_chars", "int", low=1, default=DEFAULT_MIN_CHARS),
    Opt("--max-try", "max_try", "int", low=1, default=DEFAULT_MAX_TRY),
    Opt("--timeout", "timeout", "float", low=1, default=30.0),
    Opt("--via", "via", default="auto"),
    Opt("--engines", "engines", default=""),
    Opt("--json", "json_out", default=None),
    Opt("--no-ledger", "no_ledger", "flag"),
]


def _chunks(term: str) -> list[str]:
    """术语里的中文词块；英文/数字按整体算一个块。"""
    runs = re.findall(r"[\u4e00-\u9fa5]{2,}", term)
    tail = re.sub(r"[\u4e00-\u9fa5]+", " ", term).strip()
    if tail:
        runs.append(tail)
    return runs


def _relevance(body: str, chunks: list[str]) -> tuple[int, int]:
    return sum(1 for c in chunks if c in body), len(chunks)


def _from_receipts(q: str, now: float | None = None) -> list[dict]:
    """平台搜索的回执优先：同词回执未过期就直接当候选源，不再打外部引擎。

    流程第 2 步已定「环境搜索工具优先、脚本兜底」；取源这一步此前无脑打
    引擎，等于把已经用平台搜索查过的词再交给 bing 查一遍——既是重复抓取，
    也让回执里的地址与真正取到材料的地址分家。
    """
    import time

    now = time.time() if now is None else now
    out: list[dict] = []
    seen: set[str] = set()
    try:
        records = RU.load()
    except Exception:  # noqa: BLE001 — 回执坏了不该挡住取源
        return out
    for rec in records:
        if (rec.get("query") or "").strip() != q:
            continue
        if now - float(rec.get("ts") or 0) > RU.ttl_seconds():
            continue
        for item in rec.get("results") or []:
            url = str(item.get("url") or "").strip()
            if not url or url in seen:
                continue
            seen.add(url)
            out.append({"title": item.get("title", ""), "url": url, "snippet": ""})
    return out


def hunt(term: str, query: str, min_chars: int, max_try: int,
         timeout: float, via: str, engines=None) -> dict:
    """搜一枪、逐条试抓；返回 {accepted, candidates, search}。

    `engines` 只影响发现入口；默认沿用 `search_web.DEFAULT_ENGINES`。
    搜狗微信入口（`sogou_wechat`）给的是候选标题和跳转页，不能当正文页；
    逐条抓取时仍按普通候选处理，抓不动就记原因换下一条，不把跳转页当成功。
    """
    q = query or term
    cached = _from_receipts(q)
    report: dict = {}
    if cached:
        # 平台搜索的回执排在引擎结果前面；有回执就不再打一次外部引擎
        report = {"query": q, "engine_used": "receipt", "search_url": None,
                  "results": cached, "verdict": {"ok": True, "matched": []},
                  "rejected": []}
    else:
        report = SW.run_search(q, timeout=timeout, via=via, engines=engines or SW.DEFAULT_ENGINES)
    chunks = _chunks(term)
    seen: set[str] = set()
    tried: list[dict] = []
    accepted = None
    for item in report["results"]:
        url = (item.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        if len(tried) >= max_try:
            break
        row = {"url": url, "title": item.get("title", ""), "ok": False, "reason": "",
               "chars": 0, "hits": 0, "file": ""}
        try:
            page, ctype, _channel = FA.fetch(url, timeout, via)
            row["ctype"] = ctype
            body, _extract_channel = FA.extract(page)
            body, _lead = FA.trim_lead_noise(body)
            body, _tail = FA.trim_tail_noise(body, min_chars)
        except FA.FetchError as exc:
            row["reason"] = f"抓取失败：{exc}"
            tried.append(row)
            continue
        except Exception as exc:  # noqa: BLE001 — 单条抽取出错不该终止整轮
            row["reason"] = f"抽取异常：{type(exc).__name__}: {exc}"
            tried.append(row)
            continue
        hits, _total = _relevance(body, chunks)
        row["chars"] = len(body)
        row["hits"] = hits
        if len(body) < min_chars:
            row["reason"] = f"正文仅 {len(body)} 字符（阈值 {min_chars}）"
            tried.append(row)
            continue
        # 词块必须真的出现：抓回来 200 却讲别的，是最贵的那种假成功。
        if hits == 0:
            row["reason"] = f"正文里没有术语词块（{'、'.join(chunks)}）"
            tried.append(row)
            continue
        out = PROJECT_ROOT / "_tmp" / f"article_{FA._slug(url)}.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(body, encoding="utf-8")
        row.update({"ok": True, "reason": "", "file": str(out)})
        tried.append(row)
        accepted = row
        break
    return {"term": term, "query": q, "search": report, "candidates": tried,
            "accepted": accepted, "chunks": chunks}


def main(argv=None) -> int:
    force_utf8()
    args = list(sys.argv[1:] if argv is None else argv)
    ns, pos = parse_options(args, _OPTS, positional_ok=True)
    if not pos:
        raise UsageError('缺主题：python scripts/source_hunt.py "绿债" [选项]')
    if len(pos) > 1:
        raise UsageError(f"只接受一个主题词，多给了 {len(pos) - 1} 个：{' '.join(pos[1:])}")
    term = pos[0].strip()
    if not term:
        raise UsageError("主题词为空")

    raw_engines = str(ns["engines"] or "").strip()
    engines = tuple(e.strip() for e in raw_engines.split(",") if e.strip()) or None
    if engines:
        unknown = [e for e in engines if e not in SW.ENGINES]
        if unknown:
            raise UsageError(f"未知引擎 {'、'.join(unknown)}；可选：{'、'.join(SW.ENGINES)}")

    result = hunt(term, ns["query"], ns["min_chars"], ns["max_try"],
                  ns["timeout"], ns["via"], engines)

    report = result["search"]
    print(f"[检索] {result['query']}（引擎：{report.get('engine_used') or '无'}）")
    if report.get("search_url"):
        print(f"[检索页] {report['search_url']}")
    for item in report.get("rejected", []):
        print(f"[否决] {item['engine']}：{item['reason']}")

    for index, row in enumerate(result["candidates"], 1):
        mark = "采用" if row["ok"] else "跳过"
        print(f"[{mark}] {index}. {row['title'][:60] or row['url'][:60]}")
        print(f"     {row['url'][:110]}")
        if row["ok"]:
            print(f"     正文 {row['chars']} 字符，词块命中 {row['hits']}")
        else:
            print(f"     {row['reason']}")

    if ns["json_out"]:
        out = Path(ns["json_out"])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[文件] {out}")

    row = result["accepted"]
    if row is None:
        print("[失败] 没有一条候选能支撑写卡——换查询词（--query）或换网络，"
              "别把「没抓到」当成「没这个主题」", file=sys.stderr)
        return 1
    if not ns["no_ledger"]:
        round_ledger.open_round(row["url"], row["file"])
        print("[关账] 已开账：建卡或退出后跑 exit_confirm.py --url 关闭")
    print(f"[采用链接] {row['url']}")
    print(f"[文件] {row['file']}")
    print(f"[下一步] 读回全文：Read {row['file']}（流程第 1 步纪律，未读回不得提炼）")
    return 0


if __name__ == "__main__":
    sys.exit(cli_entry(main, errors=(), usage_code=2))
