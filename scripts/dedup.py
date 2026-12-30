#!/usr/bin/env python3
"""dedup.py — 查重与近邻复查的逐次现查执行器（流程第 5 步 / 第 8 步）。

为什么要有它：查重必须对每个关键词**单独**调一次 `memo_search`，命中卡再按 H1 用
`memo_batch_get` 取全文。此前这套动作靠人工拼命令加临时脚本解析回包，id 靠手抄——
手抄错一位就指向另一张卡（H5 明令禁止）。

本脚本按 H3 的逐次现查口径执行：
- **每个关键词单独一路查询**，每路结果单独成块打印，不合并成一张表；
  单次 `memo_search` 封顶 50，`--limit` 更大时按日期游标自动翻页；
- 再做 id 去重与自动分批取全文（服务端单次上限 10 张），不手抄任何 id；
- 末尾给出程序提取的 id 清单，供后续 `memo_batch_get` / 复盘直接引用。

它不替代判断：命中卡是否同一事件，仍由调用方按 H8 读全文判定。

用法：
  python scripts/dedup.py --keywords "智能体,agent,工具契约" [--tag "AI/Agent"] [--limit 10]
  python scripts/dedup.py --id <本卡 memo id> [--limit 10]     # 复盘路：memo_recommended
  python scripts/dedup.py --ids ID1,ID2                         # 点名读这几张的全文（不受 --max-full 限制）
  python scripts/dedup.py ... --no-full                         # 只看命中清单，不取全文
  python scripts/dedup.py ... --max-full 20                     # 全文卡片数上限（默认 8，超出显式列出未读 id）

`--id` 与 `--keywords`/`--tag` 可以同时给，两路都跑；此前 `--id` 会静默吞掉关键词那一路。

退出码：
  0  成功（无命中也算成功，会明确打印「无命中」）
  1  任一云端调用失败——**不作「无命中」处理**，查重没跑完不许进入判定
"""
from __future__ import annotations

import re
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import postcheck_util  # noqa: E402
from cli_util import Opt, UsageError, cli_entry, force_utf8, parse_options  # noqa: E402
from flomo_client import (  # noqa: E402
    BATCH_GET_MAX,
    FlomoClient,
    FlomoError,
    ServerRefusal,
    _result_memos,
    load_token,
    search_memos_paged,
)
from memo_util import memo_has_tag, memo_signature  # noqa: E402

BATCH_LIMIT = BATCH_GET_MAX  # 取全文每批张数，口径见 flomo_client.BATCH_GET_MAX

_OPTS = [
    Opt("--keywords", "keywords_raw", default="",
        hint="；多个关键词请用逗号在一次里给全"),
    Opt("--tag", "tag", default=""),
    Opt("--id", "anchor", default=""),
    Opt("--ids", "ids_raw", default="", hint="；多个 id 请用逗号在一次里给全"),
    Opt("--limit", "limit", "int", low=1, default=10),
    Opt("--max-full", "max_full", "int", low=0, default=8),
    # 取反开关：`--no-full` 给的是「不取全文」，落到 full 上要用 `not`
    Opt("--no-full", "no_full", "flag"),
]


def _resolve_anchor(raw: str) -> str:
    """`--id -` 读 publish.py 落盘的那份。

    与 verify_card 同一个理由：从输出里手抄一长串 base64，抄错一位只表现为
    「memo not found」，分不清是抄错还是卡没写进去。"""
    if raw.strip() != "-":
        return raw.strip()
    path = Path(__file__).resolve().parent.parent / ".sop_gate" / "last_memo_id"
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise UsageError(f"读不到 {path}（{exc}）——先跑一次 publish.py 写卡，"
                         f"或直接把 id 传给 --id") from exc
    if not value:
        raise UsageError(f"{path} 是空的——先跑一次 publish.py 写卡")
    return value


def split_keywords(raw: str) -> list[str]:
    """拆关键词：半角/全角逗号、顿号、分号、换行都认；去空去重保序。"""
    out: list[str] = []
    for part in raw.replace("，", ",").replace("、", ",").replace("；", ",").replace(
        ";", ","
    ).split(","):
        k = part.strip()
        if k and k not in out:
            out.append(k)
    return out


def concept_of(content: object) -> str:
    """概念名的**唯一取法**：走 `memo_util.memo_signature`。

    不能直接取 `content.split("\n")[1]`：云端回读的正文可能在标签行与概念名之间
    被存储层插入空行，第二物理行是空串，标题位就会显示为空——此前检索命中段
    （先滤空行）有标题、全文段（取物理行号）没标题，同一张卡两个样子。
    """
    sig = memo_signature(content)
    return (sig or {}).get("concept", "") or "(无概念名行)"


def brief_line(memo: dict) -> str:
    concept = concept_of(memo.get("content"))
    tags = memo.get("tags") or []
    return (
        f"{memo.get('id')} | {memo.get('word_count')} 字 | "
        f"{','.join(tags) if isinstance(tags, list) else tags} | {concept[:48]}"
    )


def collect(memos: list[dict], seen: list[str], snapshots: dict[str, dict]) -> None:
    for m in memos:
        mid = m.get("id")
        if mid:
            snapshots.setdefault(mid, m)
            if mid not in seen:
                seen.append(mid)


def _norm_key(text: object) -> str:
    """概念名/标签归一化：去空白与常见分隔符后小写，用于同签名聚合。"""
    return re.sub(r"[\s·•\-—_:：()（）\[\]【】/]+", "", str(text or "").casefold())


def _card_tags(memo: dict) -> tuple[str, ...]:
    raw = memo.get("tags") or []
    parts = raw if isinstance(raw, list) else str(raw).replace(",", " ").split()
    return tuple(sorted(str(t).strip().lstrip("#") for t in parts if str(t).strip()))


def aggregate_candidates(seen: list[str], snapshots: dict[str, dict],
                         keywords: list[str] | None = None, tag: str = ""
                         ) -> tuple[list[str], list[tuple[str, list[str]]], list[list[str]]]:
    """先按概念签名与标签聚合候选，再按相关性排全文读取顺序。

    - 同概念签名 + 同标签的卡归为一组，组内保留检索出现顺序；
    - 有查询词/标签时，概念精确命中 > 概念包含查询词 > 标签命中 > 其他；
    - 取全文按「每组先取代表」轮转，避免同组多卡挤占 --max-full 名额。
    返回 (排序后的 id, [(概念, id 列表)], 多卡组列表)。
    """
    kws = [_norm_key(k) for k in (keywords or []) if _norm_key(k)]
    tag_key = _norm_key(tag)
    groups: dict[tuple[str, tuple[str, ...]], list[str]] = {}
    order: list[tuple[str, tuple[str, ...]]] = []
    scores: dict[str, int] = {}
    for mid in seen:
        memo = snapshots.get(mid) or {}
        concept = _norm_key(concept_of(memo.get("content")))
        tags = _card_tags(memo)
        key = (concept or f"id:{mid}", tags)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(mid)
        score = 0
        if concept:
            for kw in kws:
                if concept == kw:
                    score = max(score, 4)
                elif kw and (kw in concept or concept in kw):
                    score = max(score, 3)
            if tag_key and tag_key in _norm_key(" ".join(tags)):
                score = max(score, 2)
        scores[mid] = score
    first_pos = {mid: i for i, mid in enumerate(seen)}
    infos: list[tuple[int, int, tuple[str, tuple[str, ...]], list[str]]] = []
    for key in order:
        ids = groups[key]
        infos.append((max(scores.get(i, 0) for i in ids),
                      min(first_pos[i] for i in ids), key, ids))
    infos.sort(key=lambda item: (-item[0], item[1]))
    ranked: list[str] = []
    max_len = max((len(item[3]) for item in infos), default=0)
    for depth in range(max_len):
        for _score, _first, _key, ids in infos:
            if depth < len(ids):
                ranked.append(ids[depth])
    summary: list[tuple[str, list[str]]] = []
    for _score, _first, key, ids in infos:
        memo = snapshots.get(ids[0]) or {}
        label = concept_of(memo.get("content")) if memo else key[0]
        summary.append((label, ids))
    multi = [ids for _label, ids in summary if len(ids) > 1]
    return ranked, summary, multi


def _filter_new_hits(memos: list[dict], printed: set[str]) -> tuple[list[dict], int]:
    """按 id 过滤已打印过的命中，返回 (首次出现的条目, 重复条数)。"""
    fresh: list[dict] = []
    dup = 0
    for m in memos:
        mid = str(m.get("id") or "")
        if mid and mid in printed:
            dup += 1
            continue
        if mid:
            printed.add(mid)
        fresh.append(m)
    return fresh, dup


def search_one(client: FlomoClient, label: str, params: dict, limit: int,
               printed: set[str] | None = None,
               accept: Callable[[dict], bool] | None = None) -> list[dict]:
    """执行一路检索并**单独打印本路返回**（H3：每次调用的结果不许被合并掩盖）。

    `--limit` 超过单次上限 50 时按日期游标翻页到 limit 或服务端耗尽；整页同一天
    无法前进则明确标截断。同一 id 跨关键词/标签命中时只打印首次快照，后续仍在
    抬头报总数与「已见 N 条」，避免重复快照挤满输出（逐路查询与逐路计数不变）。
    `accept` 做客户端精确过滤，被滤掉的条数仍在抬头明说，不静默缩数。
    """
    filtered = [0]

    def _counted(m: dict) -> bool:
        if accept is None or accept(m):
            return True
        filtered[0] += 1
        return False

    page = search_memos_paged(client, params, limit, accept=_counted)
    memos = page.memos
    seen_printed = printed if printed is not None else set()
    fresh, dup = _filter_new_hits(memos, seen_printed)
    suffix = f"（已见 {dup} 条跳过）" if dup else ""
    if filtered[0]:
        suffix += f"（过滤非本标签命中 {filtered[0]} 条）"
    if page.pages > 1:
        suffix += f"（翻页 {page.pages} 次）"
    if page.stop_reason == "stalled":
        suffix += "（截断：日期游标无法前进）"
        print(f"[告警] {label} 已翻 {page.pages} 页但整页同一天，"
              f"日期游标无法前进；只取到 {len(memos)} 条（未达 --limit {limit}）",
              file=sys.stderr)
    print(f"── {label} → {len(memos)} 条{suffix}")
    if not memos:
        print("   （无命中）")
    for m in fresh:
        print("   " + brief_line(m))
    return memos


def fetch_full(client: FlomoClient, ids: list[str], max_full: int) -> None:
    """按 ≤10 张一批取全文并逐张打印（H1：判正文必须取全文，不能用截断快照）。"""
    if not ids:
        return
    target = ids[:max_full]
    print(f"\n── 全文（{len(target)}/{len(ids)} 张，单批 ≤{BATCH_LIMIT}）")
    if len(ids) > max_full:
        skipped = ids[max_full:]
        print(
            f"   [告警] 超出 --max-full={max_full}，未取全文的 id（{len(skipped)} 张）："
            f"{', '.join(skipped)}"
        )
        print("   [提示] 要点名读其中几张：--ids ID1,ID2（显式点名的不受此上限约束）")
    # 多批并发取，打印仍按批序——输出与串行时逐字一致，只是不必等完一批再发下一批。
    # 复盘路常见 10 张近邻卡（2 批），串行两批要 6 秒上下；读没有副作用，并发上限由
    # flomo_client 的 4 次/秒共享时间表挡着，不会把自己撞成 429。
    chunks = [target[i:i + BATCH_LIMIT] for i in range(0, len(target), BATCH_LIMIT)]

    def one(chunk: list[str]) -> tuple[list[str], list[dict]]:
        res = client.tool("memo_batch_get", {"ids": chunk})
        return chunk, _result_memos(res)

    if len(chunks) > 1:
        with ThreadPoolExecutor(max_workers=min(3, len(chunks))) as pool:
            batches = list(pool.map(one, chunks))
    else:
        batches = [one(chunks[0])] if chunks else []
    for chunk, memos in batches:
        got = {m.get("id") for m in memos}
        for mid in chunk:
            if mid not in got:
                print(f"   [告警] 本批未取到 id={mid}（不重发，须人工核对）")
        for m in memos:
            tags = m.get("tags") or []
            content = m.get("content") or ""
            # 概念名打印在 ===== 行里，即使只 grep ===== 也能看到；取法见 concept_of
            concept = concept_of(content)
            print(
                f"\n===== {m.get('id')} | {m.get('word_count')} 字 | "
                f"{','.join(tags) if isinstance(tags, list) else tags} | {concept}"
            )
            print(content)


def main(argv: list[str] | None = None, client=None) -> int:
    force_utf8()
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0

    ns, _pos = parse_options(args, _OPTS)
    keywords_raw = ns["keywords_raw"]
    tag = ns["tag"]
    anchor = _resolve_anchor(ns["anchor"])
    ids_raw = ns["ids_raw"]
    limit = ns["limit"]
    full = not ns["no_full"]
    max_full = ns["max_full"]

    if not keywords_raw and not tag and not anchor and not ids_raw:
        raise UsageError("至少给 --keywords / --tag / --id / --ids 之一")
    # 末行 `[汇总]` 是「到底查了几张」的唯一依据，而它恰好在输出最末——接
    # `| head -N` 一截就没了，剩下的正文看起来完全正常，于是「查了但没读到结论」
    # 会被当成「查过、无命中」。抬头先把这件事说出来，让截断可见。
    print("[查重] 末行为 [汇总]（含命中卡数）；看不到这一行就是输出被截断，"
          "不得据此下结论", flush=True)

    if client is None:
        # 建连失败（含凭据缺失）在 main 里就收成退出码：`cli_entry` 那层是兜底，
        # 不该让「没配 token」这种可预期失败走到兜底上——消息会少掉这里的上下文。
        try:
            token, _src = load_token()
            client = FlomoClient(token)
            client.init()
        except FlomoError as exc:
            print(f"[失败] 查重未能进行：{exc}", file=sys.stderr)
            return 1

    seen: list[str] = []
    fetched: list[str] = []
    snapshots: dict[str, dict] = {}
    printed_hits: set[str] = set()
    explicit = split_keywords(ids_raw)
    try:
        if explicit:
            # 点名要读的卡一律读全：不受 --max-full 与 --no-full 影响
            fetch_full(client, explicit, len(explicit))
            fetched.extend(explicit)
        if anchor:
            # 复盘路：按本卡 id 定向推荐（memo_recommended 的参数名就是 id）
            res = client.tool("memo_recommended", {"id": anchor, "limit": limit})
            memos = _result_memos(res)
            fresh, dup = _filter_new_hits(memos, printed_hits)
            suffix = f"（已见 {dup} 条跳过）" if dup else ""
            print(f"── memo_recommended id={anchor} → {len(memos)} 条{suffix}")
            if not memos:
                print("   （无命中）")
            for m in fresh:
                print("   " + brief_line(m))
            collect(memos, seen, snapshots)
        if keywords_raw or tag:
            keywords = split_keywords(keywords_raw)
            total = len(keywords) + (1 if tag else 0)
            idx = 0
            for kw in keywords:
                idx += 1
                memos = search_one(
                    client, f"关键词 {idx}/{total}：{kw}",
                    {"keywords": kw}, limit, printed_hits
                )
                collect(memos, seen, snapshots)
            if tag:
                idx += 1
                memos = search_one(
                    client, f"标签 {idx}/{total}：{tag}",
                    {"tag": tag}, limit, printed_hits,
                    accept=lambda m: memo_has_tag(m, tag),
                )
                collect(memos, seen, snapshots)
    except ServerRefusal as exc:
        # 服务端明确拒绝（含限额类）：换关键词、换通道、原地重试都不会改变结果，
        # 所以整轮就停在这里。**必须显式说停**——此前这句只写「未完成」，
        # 读的人会顺手再跑一遍、或换个关键词接着打，把拒绝当成偶发。
        print(f"[失败] 服务端拒绝，查重已停止（不重试、不换关键词）：{exc}", file=sys.stderr)
        print("[注意] 本轮没有查重结论，禁止据此判定或写云；服务端原文见上", file=sys.stderr)
        return 1
    except FlomoError as exc:
        print(f"[失败] 查重调用未完成：{exc}", file=sys.stderr)
        print("[注意] 查重没跑完不等于无命中，禁止据此进入判定或写云", file=sys.stderr)
        return 1

    rest = [i for i in seen if i not in fetched]
    if rest:
        rest, groups, multi = aggregate_candidates(
            rest, snapshots, split_keywords(keywords_raw), tag)
        multi_note = f"，同签名多卡 {len(multi)} 组" if multi else ""
        print(f"\n── 候选聚合（概念签名 + 标签）：{len(rest)} 张 → {len(groups)} 组{multi_note}")
        for ids in multi[:10]:
            memo = snapshots.get(ids[0]) or {}
            tags = _card_tags(memo)
            print(f"   [{len(ids)} 张] {concept_of(memo.get('content'))} | "
                  f"{', '.join(tags)} | {', '.join(ids)}")
    if full:
        try:
            fetch_full(client, rest, max_full)
        except FlomoError as exc:
            # 清单已到手、正文没取到：这时候最危险的是「拿清单当读过」，故显式拦下
            print(f"[失败] 全文未取到：{exc}", file=sys.stderr)
            print("[注意] 只拿到 id 清单，未读正文不得做同事件判断", file=sys.stderr)
            return 1
    elif rest:
        print(f"\n[跳过全文] --no-full：{len(rest)} 张卡只列清单，未取正文")

    all_ids = fetched + rest
    print(f"\n[汇总] 唯一卡 {len(all_ids)} 张：{', '.join(all_ids) if all_ids else '无'}")
    if anchor:
        # 复盘凭证：第 10 步的 --id 复查跑过一次，就给这张卡留一条；exit_confirm
        # 关账时逐张核对，没有凭证即视为「没跑复盘」，不放行。
        path = postcheck_util.record(anchor)
        print(f"[复盘] 已记复盘凭证：{path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(cli_entry(main, errors=(FlomoError,), prefix="[失败] 查重未能进行：", usage_code=1))
