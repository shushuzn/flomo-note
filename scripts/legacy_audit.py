#!/usr/bin/env python3
"""legacy_audit.py — 旧卡体检：把存量卡按当前细则扫一遍，列出待修清单。

背景：新建与覆盖时 5.15/5.16 能拦下「以人名为题」「职务卡缺任职状态」，但存量卡
早已写进云端，闸门只盯本轮草稿，看不见它们。补一次体检，让旧卡问题在流程里被
扫出来，而不是等有人逐张翻。

用法:
  python scripts/legacy_audit.py --tag "时政/人事"
  python scripts/legacy_audit.py --tag "时政/人事" --end-date <YYYY-MM-DD> --limit 80
  python scripts/legacy_audit.py --ids "id1,id2"

判据不在这里新写：格式与内容项直接跑 validate_memo.check；干部题另判
「概念名是人名」与「概念名带任职动作」，后者是事件名，不是对象名。
退出码: 0 无待修且扫描完整 / 1 有待修项（当轮按 H22b 修卡） / 2 标签簇未扫完（取数截断）。
"""

from __future__ import annotations

import re
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import round_ledger  # noqa: E402
import validate_memo  # noqa: E402
from cli_util import Opt, UsageError, cli_entry, force_utf8, parse_options  # noqa: E402
from flomo_client import (  # noqa: E402
    BATCH_GET_MAX,
    FlomoClient,
    FlomoError,
    _result_memos,
    load_token,
    search_memos_paged,
)
from memo_util import has_tag_token, memo_signature, undo_render_blank  # noqa: E402

_OPTS = [
    Opt("--tag", "tag", default="", hint="按标签体检一簇存量卡"),
    Opt("--ids", "ids_raw", default="", hint="；多个 id 请用逗号在一次里给全"),
    Opt("--limit", "limit", "int", low=1, default=100),
    Opt("--end-date", "end_date", default="",
        hint="只扫该日期（含）之前的卡；截断后用输出给的 --end-date 分段续扫"),
    Opt("--current", "current_raw", default="",
        hint="本轮卡 id（逗号分隔）；默认取最近一次建卡关账的 id"),
]

# 任职动作词：概念名写成「某人任某职」「某职由某接任」，描述的是那一次人事动作，
# 换一个时点就不成立（H6b 第 ④ 条），不是对象名。
_APPOINT_RE = re.compile(r"(?<![主责信])任(?!务|天堂|何|性|期)|当选|履新|接任|卸任|调任|出任")
# 干部簇标签：音译名的「名·姓」形态只在这一簇里读成人名卡，避免误伤译名机构。
_CADRE_TAGS = ("人事", "反腐", "统战", "干部")
# 带省级地名的「A·B」多是活动/品牌名（如「寻美江西·橙乡有约」），不是音译人名。
_CN_REGION_RE = re.compile(
    r"北京|天津|上海|重庆|河北|山西|辽宁|吉林|黑龙江|江苏|浙江|安徽|福建|江西|山东|"
    r"河南|湖北|湖南|广东|海南|四川|贵州|云南|陕西|甘肃|青海|台湾|内蒙古|广西|西藏|"
    r"宁夏|新疆|香港|澳门"
)


def _concept(content: str) -> str:
    sig = memo_signature(content)
    return (sig or {}).get("concept", "")


def _plain(content: str) -> str:
    """把回包里的 `<br>` 换回换行。

    memo_search 的正文用 `<br>` 分隔行，memo_batch_get 用换行；同一张卡两路读回
    形态不同，不归一化会把每张卡都判成「标签行含非法字符 <>」。
    """
    # 紧贴换行的 `<br>` 先摘掉再换行，否则「标签行<br>\n」会变成两行空行、被误判成
    # 「标签段后多空行」。云端存储的形态就是标签行末尾挂一个 `<br>`。
    content = re.sub(r"<br\s*/?>\n", "\n", content)
    content = re.sub(r"\n<br\s*/?>", "\n", content)
    content = re.sub(r"<br\s*/?>", "\n", content)
    content, _ = undo_render_blank(content)
    return content


def _chunks(items: list[str], size: int) -> list[list[str]]:
    return [items[i:i + size] for i in range(0, len(items), size)]


def _fetch_all(client: FlomoClient, ids: list[str]) -> dict[str, str]:
    got: dict[str, str] = {}
    for chunk in _chunks(ids, BATCH_GET_MAX):
        res = client.tool("memo_batch_get", {"ids": chunk})
        for m in _result_memos(res):
            mid = str(m.get("id") or "")
            if mid:
                got[mid] = _plain(str(m.get("content") or ""))
    return got


def _has_tag(memo: dict, tag: str) -> bool:
    """卡上是否真的挂着这个标签（精确匹配，不做前缀包含）。"""
    raw = memo.get("tags") or []
    tags = raw if isinstance(raw, list) else list(str(raw).split(","))
    return tag in [str(t).strip().lstrip("#") for t in tags]


def audit_one(content: str) -> list[str]:
    """单张卡的待修原因；空列表即干净。"""
    content = _plain(content)
    reasons: list[str] = []
    concept = _concept(content)
    errs = validate_memo.inspect_content(content)["errors"]
    for e in errs:
        reasons.append(f"细则:{e}")
    core = re.sub(r"[（(].*?[)）]", "", concept).strip()
    if core and _APPOINT_RE.search(core):
        reasons.append("事件名: 概念名带任职动作，应换成职务名")
    cadre = has_tag_token(content.splitlines()[0], _CADRE_TAGS)
    if core and cadre and "·" in core and not _CN_REGION_RE.search(core):
        reasons.append("人名题: 概念名是音译姓名，应换成职务名")
    if cadre and core and re.fullmatch(r"[\u4e00-\u9fff·]{2,6}", core) and \
            core[0] in validate_memo.COMMON_SURNAMES and \
            not any(t in core for t in validate_memo.ROLE_OR_ORG_TOKENS):
        reasons.append("人名题: 概念名是姓名，应换成职务名")
    return reasons


GROUP_ORDER = ("本轮卡", "存量事件名", "存量人名", "存量格式")


def classify_findings(ids: list[str], contents: dict[str, str],
                      current_ids: list[str] | None = None) -> dict[str, list[tuple[str, str, list[str]]]]:
    """把待修卡分层：本轮卡 / 存量事件名 / 存量人名 / 存量格式。

    `contents` 只放取到全文的卡；取不到的卡不在这里分类，由调用方单独报。
    """
    current = set(current_ids or [])
    groups: dict[str, list[tuple[str, str, list[str]]]] = {k: [] for k in GROUP_ORDER}
    for mid in ids:
        content = contents.get(mid)
        if content is None:
            continue
        reasons = audit_one(content)
        if not reasons:
            continue
        if mid in current:
            key = "本轮卡"
        elif any(r.startswith("事件名:") for r in reasons):
            key = "存量事件名"
        elif any(r.startswith("人名题:") for r in reasons):
            key = "存量人名"
        else:
            key = "存量格式"
        groups[key].append((mid, _concept(content), reasons))
    return groups


def _collect_tag_ids(client: FlomoClient, tag: str, limit: int,
                     end_date: str = "") -> tuple[list[str], str, str]:
    """按标签精确取卡 id（服务端按前缀返回，翻页后仍逐张核精确标签）。

    分页与终止原因走 `search_memos_paged`；返回 `(ids, stop_reason, oldest_date)`，
    `stop_reason != "exhausted"` 时必须明说「没扫完」，不能把截断当成「全簇干净」。
    """
    params: dict[str, object] = {"tag": tag}
    if end_date:
        params["end_date"] = end_date
    page = search_memos_paged(client, params, limit, accept=lambda m: _has_tag(m, tag))
    ids = [str(m.get("id")) for m in page.memos if m.get("id")]
    return ids, page.stop_reason, page.oldest_date


def main(argv: list[str] | None = None, client=None) -> int:
    force_utf8()
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    ns, _pos = parse_options(args, _OPTS)
    tag = ns["tag"]
    ids_raw = ns["ids_raw"]
    if not tag and not ids_raw:
        raise UsageError("至少给 --tag 或 --ids 之一")

    end_date = ns["end_date"]
    if end_date:
        try:
            date.fromisoformat(end_date)
        except ValueError as exc:
            raise UsageError("--end-date 须为 YYYY-MM-DD 日期") from exc

    if client is None:
        try:
            token, _src = load_token()
            client = FlomoClient(token)
            client.init()
        except FlomoError as exc:
            print(f"[失败] 体检未能进行：{exc}", file=sys.stderr)
            return 1

    ids = [s.strip() for s in ids_raw.split(",") if s.strip()]
    truncated = False
    if tag:
        tag_ids, stop_reason, oldest_date = _collect_tag_ids(
            client, tag, ns["limit"], end_date)
        for mid in tag_ids:
            if mid not in ids:
                ids.append(mid)
        truncated = stop_reason != "exhausted"
        if truncated:
            why = ("日期游标无法前进（同一天卡片超过单页上限 50）"
                   if stop_reason == "stalled" else f"达到 --limit {ns['limit']}")
            print(f"[截断] 标签「{tag}」{why}：只体检到这部分，"
                  "簇内可能还有卡未扫到，本次结果不得当作全簇干净",
                  file=sys.stderr)
            if stop_reason == "limit" and oldest_date:
                if oldest_date == end_date:
                    print(f"[提示] 截止日 {end_date} 内命中卡片已超过 --limit {ns['limit']}，"
                          "日期游标无法继续前移；请调大 --limit 后重跑", file=sys.stderr)
                else:
                    print(f"[续扫] python scripts/legacy_audit.py --tag \"{tag}\" "
                          f"--end-date {oldest_date}（截止日含，边界日期可能重报；"
                          "同日卡多时把 --limit 调到 50 以上）", file=sys.stderr)

    full = _fetch_all(client, ids)
    for mid in ids:
        if mid not in full:
            print(f"   {mid} | 取不到全文，跳过")
    current_ids = [x.strip() for x in ns["current_raw"].split(",") if x.strip()]
    if not current_ids:
        current_ids = round_ledger.latest_published_ids()
    groups = classify_findings(ids, full, current_ids)
    bad = sum(len(v) for v in groups.values())
    if bad:
        summary = " / ".join(f"{k} {len(groups[k])}" for k in GROUP_ORDER if groups[k])
        print(f"[分层] {summary}")
    for key in GROUP_ORDER:
        rows = groups[key]
        if not rows:
            continue
        print(f"\n── {key}（{len(rows)} 张）")
        for mid, concept, reasons in rows:
            print(f"   {mid} | {concept}")
            for r in reasons:
                print(f"      - {r}")
    print(f"[批量] 体检 {len(ids)} 张，待修 {bad} 张"
          + ("（" + " / ".join(f"{k} {len(groups[k])}" for k in GROUP_ORDER if groups[k]) + "）"
             if bad else "")
          + ("；扫描未完整" if truncated else ""))
    if bad:
        return 1
    return 2 if truncated else 0


if __name__ == "__main__":
    sys.exit(cli_entry(main, errors=(FlomoError,), prefix="[失败] 体检未能进行：", usage_code=1))
