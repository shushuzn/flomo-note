#!/usr/bin/env python3
"""scan_truncated.py — 扫存量卡是否被「检索回包截断版正文」覆盖过。

为什么要有它：
`memo_search` / `memo_recommended` 会把长正文的**中段**挖掉，替换成
`...[此处省略N字]...`。若把这种回包当正文写回云端，卡里就会永久缺一段，而
此前所有判据都发现不了：结尾是完好的、字数够、写后逐字对账又拿同一段坏文本
比同一段坏文本，必然「一致」。上一轮批量改名即由此覆盖了 8 张卡。

写前的两道闸（`validate_memo` 的 ERR、`flomo_client` 的写前拒绝）只拦**新**写入；
本脚本补的是**存量**：把库里已经被覆盖过的卡找出来。

两条口径，写死在本脚本里，改之前先读：
1. **候选只能从检索回包取 id，绝不读它的 content**——它的 content 本身就可能是截断的，
   拿它判「有没有占位符」会得到 41 张假阳性（实测：关键词搜「此处省略」命中 41 张，
   用 `memo_batch_get` 复核真实正文，命中 0 张）。
2. **判定只看 `memo_batch_get` 的真实正文**。搜索接口的匹配是模糊的（「不可省略」也会命中
   「此处省略」），不能当索引使用。

用法：
  python scripts/scan_truncated.py                     # 按标签树逐标签枚举（默认，全库）
  python scripts/scan_truncated.py --tags "时政/反腐,产业/消费电子"
  python scripts/scan_truncated.py --ids ID1,ID2        # 点名核这几张
  python scripts/scan_truncated.py --json out.json      # 另存机器可读结果

退出码：
  0  扫完且 0 命中
  1  扫到命中（需修复）——命中卡逐张列出 id / 字数 / 标签 / 概念名 / 标记
  2  有云端调用失败或标签取数被截断，扫描**不完整**：此时不得把「没报出来的」当成干净
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from cli_util import Opt, UsageError, cli_entry, force_utf8, parse_options  # noqa: E402
from flomo_client import (  # noqa: E402
    BATCH_GET_MAX,
    FlomoClient,
    FlomoError,
    _result_memos,
    load_token,
    search_memos_paged,
    tool_data,
)
from memo_util import find_truncation, memo_has_tag, memo_signature  # noqa: E402
from tag_index import fetch_top  # noqa: E402

BATCH_LIMIT = BATCH_GET_MAX  # 取全文每批张数，口径见 flomo_client.BATCH_GET_MAX
_OPTS = [
    Opt("--ids", "ids_raw", default="", hint="；多个 id 用逗号在一次里给全"),
    Opt("--tags", "tags_raw", default="", hint="；多个标签路径用逗号给全，如 时政/反腐,产业/消费电子"),
    Opt("--limit", "limit", "int", low=0, default=0,
        hint="；每个标签最多取多少条（0=按日期游标翻页取尽）"),
    Opt("--json", "json_out", default=""),
]


def split_list(raw: str) -> list[str]:
    out: list[str] = []
    for part in raw.replace("，", ",").replace("、", ",").replace("；", ",").replace(
        ";", ",").replace("\n", ",").split(","):
        s = part.strip()
        if s and s not in out:
            out.append(s)
    return out


def write_json(path: str, payload: dict) -> None:
    """同目录临时文件 + `os.replace` 原子写，失败清理临时文件并保留旧文件。"""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=out.name + ".", suffix=".tmp", dir=str(out.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, indent=1) + "\n")
        os.replace(tmp_name, out)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def all_tags(client) -> tuple[list[str], list[str]]:
    """取标签树里的全部标签路径；返回 `(标签列表, 取数不完整说明)`。

    第二个返回值不能丢：顶层补全失败或被截断时，枚举结果只是下界，
    调用方必须把它计入「扫描不完整」，不能拿着残缺标签集输出「干净」。

    注意：`tag_tree` 只给标签名，**不给每个标签下的卡片数**（本项目实测），所以拿不到
    「该扫多少张」的期望值——扫描规模只能报「扫到了多少」，不能报「覆盖率」。

    一次拉全库会被服务端封顶 1000 条（实测 total 1025）。缺的不是随机尾部，而是
    排序靠后的簇——那些簇下的卡将一张都不进候选，扫描结果却照旧打「干净」。
    故条数不足时按顶层逐个 `prefix` 拼（顶层几十个，巡检本来就要逐标签取卡，
    这点往返不算什么）。拼不全返回问题说明，不假装全量。
    """
    res = client.tool("tag_tree", {"limit": 2000})
    data = tool_data(res) or {}
    out: list[str] = []
    for t in data.get("tags") or []:
        # 回包里 tags 可能是字符串（标签路径）也可能是带 path/name 的对象——
        # 两种形态都见过，按对象取会在字符串上报 AttributeError。
        path = t if isinstance(t, str) else (t.get("path") or t.get("name") or "")
        if path and path not in out:
            out.append(path)
    total = data.get("total")
    if total is None or len(out) >= int(total):
        return out, []
    print(f"  [标签树] total {total}，一次只回 {len(out)} 条（服务端封顶 1000），按顶层逐个拼")
    tops: list[str] = []
    for path in out:
        top = path.split("/")[0]
        if top and top not in tops:
            tops.append(top)
    short = []
    for top in tops:
        sl = fetch_top(client, top)
        if sl.error:
            short.append(f"{top}（取数失败：{sl.error}）")
        elif sl.truncated:
            short.append(f"{top}（返回 {len(sl.names)}/{sl.total}）")
        for n in sl.names:
            if n not in out:
                out.append(n)
    problems = ["标签树未取全：" + "、".join(short)] if short else []
    note = f"（{len(short)} 个顶层没拼全：{'、'.join(short)}，这是下界）" if short else ""
    print(f"  [标签树] 枚举自 {len(tops)} 个顶层、{len(out)} 个标签{note}")
    return out, problems


def scan_tag_ids(client, tag: str, limit: int) -> tuple[list[str], str]:
    """单个标签下的 memo id 与分页终止原因。

    只取 id：返回的 content 可能是截断的，读它判正文就是本脚本要防的那个错。
    `limit=0` 表示不限条数、按日期游标翻页取尽；服务端按模糊/前缀返回的
    非本标签命中在此按卡片 tags 精确剔除。
    """
    page = search_memos_paged(
        client, {"tag": tag}, None if limit <= 0 else limit,
        accept=lambda m: memo_has_tag(m, tag),
    )
    ids = [str(m.get("id")) for m in page.memos if m.get("id")]
    return ids, page.stop_reason


def ids_by_tag(client, tag: str, limit: int) -> list[str]:
    """单个标签下的 memo id（兼容 `scan_rule_lines` 的旧调用形态）。"""
    ids, _reason = scan_tag_ids(client, tag, limit)
    return ids


def _fetch_chunk(client, chunk):
    """取一批正文，返回 (id -> memo, 错误说明或空串)。"""
    try:
        res = client.tool("memo_batch_get", {"ids": chunk})
    except FlomoError as exc:
        return {}, f"{chunk[0]}…（{len(chunk)} 张）：{exc}"
    got = _result_memos(res)
    if not got:
        # 单张取不到**不是调用失败**：那是「卡已不在」的形态，由调用方归入 missing。
        # 混成失败会让「删除/漏读」两条完全不同的结论变成同一条报错，而且
        # 「未完成的候选清单」永远不会出现——恰恰是最该被点名的东西。
        if len(chunk) == 1:
            return {}, ""
        return {}, f"{chunk[0]}…（{len(chunk)} 张）：回包无 memos"
    return {m["id"]: m for m in got if m.get("id")}, ""


def fetch_all(client, ids: list[str]) -> tuple[dict, list[str], list[str]]:
    """按 id 取真实正文。返回 (id -> memo, 失败批次说明, 请求了但没返回的 id)。

    第三项不可省：云端可能**静默少回**——回包成功，但里面没有某几条。两种成因都实测过：
    ① 一次要 10 张正文很长的卡时，回包挤不下，只回来 8 张；
    ② id 对应的卡已被删除。
    两种在回包上长得一模一样，所以缺的先**逐张补取**：补到了就是①（数据没丢，是我们
    要得太多），补不到才归入「读不回」。不补取就直接报「未完成」，等于把一条可行路径
    当成死路；反过来，只统计「读回几张」而不点名缺哪几张，读者也无从判断那是删掉的卡
    还是漏读的真卡。
    """
    out: dict = {}
    failed: list[str] = []
    for i in range(0, len(ids), BATCH_LIMIT):
        got, err = _fetch_chunk(client, ids[i:i + BATCH_LIMIT])
        if err:
            failed.append(err)
        out.update(got)

    missing = [mid for mid in ids if mid not in out]
    still: list[str] = []
    for mid in missing:
        got, err = _fetch_chunk(client, [mid])
        if err:
            failed.append(err)
        if mid in got:
            out[mid] = got[mid]
        else:
            still.append(mid)
    return out, failed, still


def run(client, ids: list[str], tags: list[str], limit: int):
    """返回 (命中列表, 候选数, 实际取回正文的张数, 失败说明)。

    `取回张数` 必须单独返回：候选 200 张、只取回 8 张时，若只报「0 命中」，
    读者会把它当成「200 张都干净」，而真相是 192 张根本没读到。
    """
    candidates: list[str] = list(ids)
    failed: list[str] = []
    truncated: list[str] = []

    def _collect(tag: str) -> None:
        found, reason = scan_tag_ids(client, tag, limit)
        if reason != "exhausted":
            why = (f"达到 --limit {limit}" if reason == "limit"
                   else "日期游标无法前进（同一天卡片超过单页上限 50）")
            truncated.append(f"标签 {tag}：{why}")
        suffix = "（截断）" if reason != "exhausted" else ""
        print(f"  [标签] {tag} → {len(found)} 张{suffix}")
        for mid in found:
            if mid not in candidates:
                candidates.append(mid)

    if tags:
        for tag in tags:
            try:
                _collect(tag)
            except FlomoError as exc:
                failed.append(f"标签 {tag}：{exc}")
    elif not ids:
        try:
            tags, tree_problems = all_tags(client)
        except FlomoError as exc:
            tags = []
            tree_problems = []
            failed.append(f"标签树：{exc}")
        truncated.extend(tree_problems)
        if not tags:
            failed.append("标签树为空或取不到，无法枚举（不做全量扫描）")
        scope = "翻页取尽" if limit <= 0 else f"最多取 {limit} 条"
        print(f"  按标签树枚举：{len(tags)} 个标签，每标签{scope}")
        for n, tag in enumerate(tags, 1):
            try:
                _collect(tag)
            except FlomoError as exc:
                failed.append(f"标签 {tag}：{exc}")
            if n % 50 == 0:
                print(f"    …{n}/{len(tags)} 个标签，累计 {len(candidates)} 张候选", flush=True)

    print(f"  候选 {len(candidates)} 张，按 id 取真实正文复核")
    memos, batch_failed, missing = fetch_all(client, candidates)
    failed += batch_failed

    hits = []
    for mid, m in memos.items():
        content = m.get("content") or ""
        marks = find_truncation(content)
        if not marks:
            continue
        sig = memo_signature(content) or {}
        hits.append({
            "id": mid,
            "chars": len(content),
            "word_count": m.get("word_count"),
            "tags": m.get("tags") or [],
            "concept": sig.get("concept") or "",
            "marks": marks,
        })
    return hits, len(candidates), len(memos), failed, missing, truncated


def main(argv=None, client=None) -> int:
    force_utf8()
    args = list(sys.argv[1:] if argv is None else argv)
    # 无参数 = 全库扫描（默认行为），只有显式要帮助才打 usage——
    # 「不给参数就只打帮助」会让「默认全扫」这条写在文档里的用法变成空转。
    if args and args[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0

    ns, _pos = parse_options(args, _OPTS)
    ids = split_list(ns["ids_raw"])
    tags = split_list(ns["tags_raw"])
    limit = ns["limit"]

    if client is None:
        token, _src = load_token()
        client = FlomoClient(token)
        client.init()

    hits, n_cand, n_read, failed, missing, truncated = run(client, ids, tags, limit)

    print()
    if hits:
        print(f"[命中] {len(hits)} 张卡的真实正文含截断占位符：")
        for h in hits:
            tag = h["tags"][0] if h["tags"] else "(无标签)"
            print(f"  {h['id']}  {h['chars']:>5}字  {tag:<18} {h['concept'][:26]:<26} {h['marks'][0]}")
        print("  修复口径：按 id 取原文备份 → 联网找原文补齐中段 → publish --update-id 覆盖；"
              "补不到就清空，不留「缺一段」的卡。")
    elif failed or missing or truncated:
        # 「没读到」不等于「没问题」：只要没扫全，就不许出现「干净」这个词。
        print(f"[未完成] 候选 {n_cand} 张，实际读回 {n_read} 张，未见占位符——"
              "但扫描不完整，**不得据此判干净**")
    else:
        print(f"[干净] 候选 {n_cand} 张，真实正文均无截断占位符")

    if failed:
        print(f"\n[未完成] {len(failed)} 处调用失败，本次扫描**不完整**——"
              "没报出来的不能当成干净：")
        for f in failed[:10]:
            print(f"  {f}")
    elif missing:
        # 「没返回」不等于「没问题」：这些 id 是检索接口给的，却取不回正文。
        # 要么卡已被删除/清空（无害），要么读数出了别的问题（有害）——本脚本不猜，
        # 一律按未完成处理，并点名，让下一个动作有落点。
        print(f"\n[未完成] {len(missing)} 张候选没取回正文，无法判定（退出码 2）：")
        for mid in missing[:20]:
            print(f"  {mid}")
    elif truncated:
        print(f"\n[未完成] {len(truncated)} 处取数被截断或标签枚举不完整，扫描**不完整**，"
              "未覆盖的卡不能当成干净（退出码 2）：")
        for item in truncated[:20]:
            print(f"  {item}")

    code = 2 if (failed or missing or truncated) else (1 if hits else 0)
    if ns["json_out"]:
        write_json(ns["json_out"], {
            "candidates": n_cand, "read": n_read, "missing": missing,
            "failed": failed, "truncated": truncated, "hits": hits,
        })
        print(f"\n已写入 {ns['json_out']}")
    return code


if __name__ == "__main__":
    sys.exit(cli_entry(main, errors=(FlomoError, UsageError)))
