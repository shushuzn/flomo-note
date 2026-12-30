#!/usr/bin/env python3
"""receipt_util.py — 检索回执：证明 verify.json 里的 `search_url` 来自一次真检索。

为什么要有它：第 2 步要求「专业术语须真搜索」，闸门却只校验三件事——`searched` 是
真、`search_url` 能 HTTP 抓到、页面里真有那个词。三条都满足也可以一次检索都没做过：
把 docs.python.org、learn.microsoft.com 上随手能猜到的文档页地址填进去，抓得到、词也在，
闸门全绿。实测就这样连过多轮——凭证看着齐全，实际是手填地址冒充检索，卡片里的术语
定义从未经过任何搜索。

**回执只认「搜到了什么」**：`search_web.py` 每次跑完把查询词、引擎与结果（标题 + 地址）
追加进 `.workbuddy/search_receipts.json`；平台搜索工具的结果用
`search_web.py --import <结果文件> --query "<查询词>"` 记入同一份文件。
写卡（`publish.py`）与退出（`exit_confirm.py`）时，`search_url` 必须能在回执里找到
同一个地址，否则拦下——手填的文档页不在回执里，一律过不去。

回执过期（默认 24 小时）即失效：昨天的搜索结果不能给今天的卡作证。环境变量
`FLOMO_RECEIPT_PATH` / `FLOMO_RECEIPT_TTL_HOURS` 可改路径与有效期。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from cli_util import finite_float, read_json, write_json  # noqa: E402

DEFAULT_PATH = Path(".workbuddy/search_receipts.json")
DEFAULT_TTL_HOURS = 24.0
# 保留多少条历史回执。超过即丢最旧的——回执是短期凭据，不是审计档案，
# 无限增长会把文件读成慢查询。
MAX_RECEIPTS = 400


def _path(path=None) -> Path:
    if path:
        return Path(path)
    return Path(os.environ.get("FLOMO_RECEIPT_PATH") or DEFAULT_PATH)


def canonical(url: str) -> str:
    """地址归一：协议、www. 前缀、末尾斜杠、锚点都不参与比对。

    查询串保留——同一文档页的 `?id=1199` 与 `?id=1200` 是两份材料，合并会放过错证。
    """
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return ""
    path = parts.path.rstrip("/") or "/"
    return urlunsplit(("", host, path, parts.query, ""))


def load(path=None) -> list:
    p = _path(path)
    data = read_json(p)
    items = data.get("receipts") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    return [x for x in items if isinstance(x, dict)]


def add(query: str, results: list, *, engine=None, source="search_web",
        via="", path=None) -> Path:
    """写一条回执：查询词 + 引擎 + 结果（标题 / 地址 / 摘要）。返回文件路径。"""
    p = _path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    items = load(p)
    items.append({
        "ts": int(time.time()),
        "query": str(query or "").strip(),
        "engine": engine,
        "source": source,
        "via": via,
        "results": [
            {"title": str(r.get("title") or ""), "url": str(r.get("url") or ""),
             "snippet": str(r.get("snippet") or "")[:200]}
            for r in results if str(r.get("url") or "").strip()
        ],
    })
    items = items[-MAX_RECEIPTS:]
    write_json(p, {"receipts": items}, indent=1)
    return p


def ttl_seconds() -> float:
    try:
        return float(os.environ.get("FLOMO_RECEIPT_TTL_HOURS") or DEFAULT_TTL_HOURS) * 3600
    except ValueError:
        return DEFAULT_TTL_HOURS * 3600


def find_url(url: str, *, path=None, now=None) -> tuple[bool, str]:
    """该地址是否出现在**有效期内**的回执里。返回 (ok, 原因)。"""
    want = canonical(url)
    if not want:
        return False, "地址无法解析"
    limit = ttl_seconds()
    now = time.time() if now is None else now
    items = load(path)
    if not items:
        return False, "还没有任何检索回执"
    newest = None
    for item in reversed(items):
        if not isinstance(item, dict):
            continue
        results = item.get("results")
        if not isinstance(results, list):
            continue
        hits = [r for r in results
                if isinstance(r, dict) and canonical(str(r.get("url") or "")) == want]
        if not hits:
            continue
        ts = finite_float(item.get("ts"))
        if ts is None:
            continue
        age = now - ts
        newest = newest if newest is not None else age
        if age <= limit:
            return True, f"回执查询「{item.get('query')}」，{int(age // 60)} 分钟前"
    if newest is None:
        return False, "回执里没有这个地址"
    return False, f"最近一条回执也已 {int(newest // 3600)} 小时前，超过 {ttl_seconds() // 3600:g} 小时有效期"


def check_terms(terms: list, *, path=None, now=None) -> list[str]:
    """批量核 verify.json 的 terms：返回问题清单（空列表即全过）。"""
    problems = []
    for t in terms or []:
        term = str(t.get("term") or "")
        url = str(t.get("search_url") or "")
        if not url:
            problems.append(f"术语「{term}」缺 search_url")
            continue
        ok, why = find_url(url, path=path, now=now)
        if not ok:
            problems.append(
                f"术语「{term}」的 search_url 不在检索回执里（{why}）：{url}"
                f"——先把查询真跑一遍：python scripts/search_web.py \"<查询词>\"，"
                f"平台搜索的结果用 --import 记入；手填文档页地址冒充检索一律不算"
            )
    return problems
