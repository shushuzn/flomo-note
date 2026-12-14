#!/usr/bin/env python3
"""scan_rule_lines.py — 扫存量卡正文里的水平分隔线（`---` / `* * *` / `___`）。

为什么要有它：
卡片只有标签段、概念名、要点三块，正文里出现分隔线属格式违规；云端会把 `---`
渲染成 `* * *`，写后回读必然报「正文不一致」。旧实现把这处差异当「渲染差异」认领后
放行，带分隔线的卡就一层层传下去——`validate_memo` 现在对新写入判 ERR，本脚本补存量。

候选只按标签枚举取 id，判定只看 `memo_batch_get` 的真实正文（同 `scan_truncated.py`
的两条口径：搜索回包可能截断，不能拿来判正文）。

用法：
  python scripts/scan_rule_lines.py                 # 全库按标签枚举
  python scripts/scan_rule_lines.py --ids ID1,ID2   # 点名核这几张
  python scripts/scan_rule_lines.py --tags "科技/软件" --limit 50
  python scripts/scan_rule_lines.py --json out.json

退出码：0 干净；1 有命中；2 有云端调用失败（扫描不完整，不得当成干净）。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from cli_util import Opt, UsageError, cli_entry, force_utf8, parse_options  # noqa: E402
from flomo_client import FlomoClient, FlomoError, load_token  # noqa: E402
from memo_util import memo_signature  # noqa: E402
from scan_truncated import all_tags, fetch_all, ids_by_tag, split_list  # noqa: E402

RULE_RE = re.compile(r"^\s*(?:-{3,}|_{3,}|\*{3,}|(?:\*\s*){3,})\s*$")
MAX_LIMIT = 50

_OPTS = [
    Opt("--ids", "ids_raw", default="", hint="；多个 id 用逗号给全"),
    Opt("--tags", "tags_raw", default="", hint="；多个标签路径用逗号给全"),
    Opt("--limit", "limit", "int", low=1, high=MAX_LIMIT, default=MAX_LIMIT,
        hint=f"；每个标签取多少条（服务端单次上限 {MAX_LIMIT}）"),
    Opt("--json", "json_out", default=""),
]


def rule_lines(content: str) -> list[int]:
    """返回正文里命中分隔线的行号（从 1 起，含标签段）。"""
    return [i for i, ln in enumerate(content.split("\n"), start=1) if RULE_RE.match(ln)]


def run(client, ids: list[str], tags: list[str], limit: int):
    candidates = list(ids)
    failed: list[str] = []
    if tags:
        for tag in tags:
            try:
                found = ids_by_tag(client, tag, limit)
            except FlomoError as exc:
                failed.append(f"标签 {tag}：{exc}")
                continue
            print(f"  [标签] {tag} → {len(found)} 张")
            candidates += [m for m in found if m not in candidates]
    elif not ids:
        try:
            tags = all_tags(client)
        except FlomoError as exc:
            tags = []
            failed.append(f"标签树：{exc}")
        for tag in tags:
            try:
                found = ids_by_tag(client, tag, limit)
            except FlomoError as exc:
                failed.append(f"标签 {tag}：{exc}")
                continue
            candidates += [m for m in found if m not in candidates]

    memos, fetch_failed, missing = fetch_all(client, candidates)
    failed += fetch_failed
    hits = []
    for mid in candidates:
        m = memos.get(mid)
        if not m:
            continue
        body = m.get("content") or ""
        lines = rule_lines(body)
        if lines:
            hits.append({
                "id": mid,
                "name": (memo_signature(body) or {}).get("concept") or "",
                "words": m.get("word_count"),
                "lines": lines,
            })
    return hits, len(candidates), len(memos), missing, failed


def main(argv=None, client=None) -> int:
    force_utf8()
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    ns, _pos = parse_options(args, _OPTS)
    if client is None:
        token, _src = load_token()
        client = FlomoClient(token)
        client.init()
    hits, cand, got, missing, failed = run(
        client, split_list(ns["ids_raw"]), split_list(ns["tags_raw"]), ns["limit"])
    print()
    print(f"[候选] {cand} 张，取回正文 {got} 张")
    if hits:
        print(f"[命中] {len(hits)} 张卡正文含水平分隔线：")
        for h in hits:
            print(f"  {h['id']}  {h['words'] or 0:>5}字  {h['name'][:26]:<26} 行 {h['lines']}")
    elif not (failed or missing):
        print("[干净] 真实正文均无水平分隔线")
    if missing:
        print(f"[未完成] {len(missing)} 张候选没取回正文，无法判定（退出码 2）：{', '.join(missing[:10])}")
    if failed:
        print(f"[未完成] {len(failed)} 处调用失败，扫描**不完整**：")
        for f in failed[:10]:
            print(f"  {f}")
    if ns["json_out"]:
        Path(ns["json_out"]).write_text(
            json.dumps({"candidates": cand, "read": got, "missing": missing, "hits": hits},
                       ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"已写入 {ns['json_out']}")
    if failed or missing:
        return 2
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(cli_entry(main, errors=(FlomoError, UsageError)))
