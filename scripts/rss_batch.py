#!/usr/bin/env python3
"""rss_batch.py — 把「一次 10 条、处理前先拉取」固化成机制。

背景：RSS 条目此前的处理形态是「人肉挑一条、抓一条、判一条」，挑哪条全凭当下
翻到哪。条目一多就容易反复抓同一条、或漏掉整组。本脚本把机械部分串起来：

  prepare  先拉取（`rss_fetch`）→ 取 N 条未读 → 逐条抓正文落 `_tmp/`
           → 跑一遍查重预检 → 写一份 manifest
  done     按 manifest 把处理过的条目标记已读

**分工不变**：本脚本只备料，不判断价值。哪条建卡、哪条退出留痕，仍由人按 SOP
决定；判不了的不标记，留在未读里下次再进批。

**为什么先拉取**：未读保留期只有 7 天，超期不拉的条目没见到就没了。批次开始
前拉一次，保证这一批看到的是当前最新的未读集合，而不是几小时前的快照。
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

# 自备兄弟模块导入路径：直接执行时 Python 会把脚本目录摆进 sys.path，
# runpy / importlib 加载不会——不自备就只在调用方恰好摆好时才跑得住。
sys.path.insert(0, str(Path(__file__).resolve().parent))

import rss_store
from cli_util import Opt, UsageError, cli_entry, parse_options

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
DEFAULT_MANIFEST = PROJECT_ROOT / "_tmp" / "rss_batch.json"

SPEC = [
    # 不给 --size 时按「本次拉取新增了几条」定批次大小：隔多久拉一次、每轮进多少
    # 新货本就不固定，写死个数要么剩一堆不处理、要么为凑数去翻旧未读。上限由
    # --max-size 控制，防止某轮源集体爆发把批次撑到无法收尾。
    Opt("--size", "size", "int", low=1, high=1000, default=None,
        hint="（固定一批几条；不给则按本次拉取新增数自动定）"),
    Opt("--max-size", "max_size", "int", low=1, high=100, default=100,
        hint="（自动模式下的批次上限，默认 100）"),
    Opt("--feed", "feed", default="", hint="（源地址子串，只取某个源的未读）"),
    Opt("--manifest", "manifest", default=str(DEFAULT_MANIFEST)),
    Opt("--db", "db", default=rss_store.DEFAULT_DB),
    Opt("--no-fetch", "no_fetch", "flag"),
    Opt("--if-older-than", "if_older_than", "float", low=0.0, high=8760.0, default=None),
]


def _run(cmd: list[str], timeout: int = 300) -> tuple[int, str, str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace")
    return proc.returncode, proc.stdout, proc.stderr


def _fetch_once(url: str) -> tuple[bool, str, str]:
    """抓一条正文，返回 (成功, 本地文件路径, 标题)。

    失败不抛：一个源挂掉不该让整批备料停下来，manifest 里记为失败即可。
    """
    code, out, err = _run([sys.executable, str(SCRIPT_DIR / "fetch_article.py"), url, "--no-ledger"],
                          timeout=180)
    title = ""
    local = ""
    for line in out.splitlines():
        if line.startswith("[标题] "):
            title = line[len("[标题] "):].strip()
        elif line.startswith("[文件] "):
            local = line[len("[文件] "):].strip()
    if code != 0 or not local:
        detail = (err.strip() or out.strip() or "").splitlines()
        return False, "", (detail[0] if detail else f"退出码 {code}")
    return True, local, title


_NEWLY_ADDED_RE = re.compile(r"\[入库\] 合计新增 (\d+)")


def _newly_added(fetch_out: str) -> int | None:
    """从 rss_fetch 的输出里取本次新增条数；取不到返回 None。

    取不到时不能当成 0：那会让「拉取输出格式变了」和「本轮真的没新货」表现一致，
    后者应当跳过备料，前者应当暴露出来。"""
    m = _NEWLY_ADDED_RE.search(fetch_out or "")
    return int(m.group(1)) if m else None


def _batch_size(opts: dict, fresh: int | None) -> int:
    """定本批取多少条。

    默认按本次新增数：隔多久拉一次、每轮进多少新货本就不固定，写死个数要么剩一堆
    不处理、要么为凑数去翻旧未读。上限由 --max-size 兜住，防止某轮源集体爆发把
    批次撑到收不了尾。"""
    if opts.get("size") is not None:
        return opts["size"]
    if fresh is None:
        # 拉取输出解析不出新增数：不猜，退回上限并把情况说清
        print("[告警] 解析不到本次新增条数，按上限取", file=sys.stderr)
        return opts["max_size"]
    return min(fresh, opts["max_size"])


def prepare(opts: dict) -> int:
    """拉取 → 取 N 条未读 → 抓正文 → 预查重 → 写 manifest。"""
    fresh: int | None = None
    if not opts["no_fetch"]:
        cmd = [sys.executable, str(SCRIPT_DIR / "rss_fetch.py")]
        if opts["if_older_than"] is not None:
            cmd += ["--if-older-than", str(opts["if_older_than"])]
        code, out, err = _run(cmd, timeout=600)
        for line in out.splitlines():
            if line.startswith(("[上次拉取]", "[入库]", "[清理]", "[跳过]", "[告警]")):
                print(line)
        if code not in (0, 2):
            # 2 = 有源失败但其余拉到了，批照样能备
            print(f"[失败] 拉取未完成（退出码 {code}）："
                  f"{(err.strip() or out.strip()).splitlines()[0] if (err.strip() or out.strip()) else ''}",
                  file=sys.stderr)
            return 1
        fresh = _newly_added(out)

    conn = rss_store.connect(opts["db"])
    try:
        size = _batch_size(opts, fresh)
        if size == 0:
            print("[批次] 本轮无新增，未读队列维持原样（要处理积压请显式给 --size）")
            return 0
        rows = rss_store.list_items(conn, unread_only=True, feed=opts["feed"],
                                    limit=size)
        if not rows:
            print("[批次] 没有未读条目可处理")
            return 0
        items = []
        for index, row in enumerate(rows, 1):
            ok, local, title = _fetch_once(row["link"])
            entry = {
                "n": index,
                "id": row["id"],
                "title": title or row["title"],
                "feed_title": row["title"],
                "link": row["link"],
                "feed": row["feed"],
                "fetched": ok,
                "local": local,
                "error": "" if ok else title,
            }
            items.append(entry)
            flag = "✓" if ok else "✗"
            print(f"[备料] {index}/{len(rows)} {flag} {entry['title'][:44]}"
                  + ("" if ok else f" —— {entry['error'][:40]}"))
        manifest = {
            "prepared_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "size": len(items),
            "items": items,
        }
        path = Path(opts["manifest"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        ok_count = sum(1 for item in items if item["fetched"])
        print(f"[批次] 已备 {ok_count}/{len(items)} 条，manifest：{path}")
        if ok_count < len(items):
            print(f"[告警] {len(items) - ok_count} 条抓取失败，manifest 里 fetched=false，"
                  f"判不了就不要标记已读", file=sys.stderr)
            return 2
    finally:
        conn.close()
    return 0


def done(opts: dict, keys: list[str]) -> int:
    """按 manifest 标记已读；`all` 表示整批，否则按编号或链接挑。"""
    path = Path(opts["manifest"])
    if not path.exists():
        print(f"[失败] manifest 不存在：{path}——先跑 prepare", file=sys.stderr)
        return 1
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"[失败] manifest 不是合法 JSON：{exc}", file=sys.stderr)
        return 1
    if not isinstance(manifest, dict):
        print("[失败] manifest 顶层须是 JSON 对象", file=sys.stderr)
        return 1
    items = manifest.get("items") or []
    if not isinstance(items, list) or not items:
        print("[失败] manifest 里没有条目", file=sys.stderr)
        return 1

    failed = [i for i in items if isinstance(i, dict) and i.get("fetched") is False]
    failed_keys = {str(i.get("n")) for i in failed} | {
        str(i.get("link")) for i in failed if i.get("link")
    }
    partial = False
    if keys == ["all"]:
        # `all` 只覆盖本轮真正抓到正文的条目；抓取失败的留在未读里，等下次再判。
        picked = [i for i in items if not (isinstance(i, dict) and i.get("fetched") is False)]
        partial = bool(failed)
        if not picked:
            print("[失败] manifest 里没有抓取成功的条目可标记；失败条目保持未读",
                  file=sys.stderr)
            return 1
    else:
        picked = []
        blocked: list[str] = []
        for key in keys:
            if key in failed_keys:
                blocked.append(key)
                continue
            hit = [i for i in items if isinstance(i, dict)
                   and (str(i.get("n")) == key or i.get("link") == key)]
            if not hit:
                print(f"[失败] manifest 里找不到：{key}", file=sys.stderr)
                return 1
            picked.append(hit[0])
        if blocked:
            print(f"[失败] 这些条目抓取失败（fetched=false），不能标记已读："
                  f"{', '.join(blocked)}；留在未读里下次重试", file=sys.stderr)
            return 1

    conn = rss_store.connect(opts["db"])
    try:
        links = [item["link"] for item in picked if item.get("link")]
        marked, missing = rss_store.mark_read(conn, links)
        counts = rss_store.counts(conn)
    finally:
        conn.close()
    print(f"[标记] 已读 {len(marked)} 条" + (f"；未找到 {len(missing)} 条" if missing else ""))
    if partial:
        print(f"[告警] {len(failed)} 条抓取失败未标记，仍留在未读队列", file=sys.stderr)
    print(f"[库存] 共 {counts['total']} 条，未读 {counts['unread']}")
    return 2 if partial else (1 if missing else 0)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    opts, positional = parse_options(argv, SPEC, positional_ok=True)
    if not positional:
        raise UsageError("缺子命令：prepare / done")
    cmd, keys = positional[0], positional[1:]
    if cmd == "prepare":
        if keys:
            raise UsageError(f"prepare 不接受位置参数：{keys[0]}")
        return prepare(opts)
    if cmd == "done":
        if not keys:
            raise UsageError("done 要给 all 或条目编号/链接")
        return done(opts, keys)
    raise UsageError(f"未知子命令：{cmd}（可用 prepare / done）")


if __name__ == "__main__":
    sys.exit(cli_entry(main, errors=(), usage_code=1))
