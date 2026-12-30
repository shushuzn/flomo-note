#!/usr/bin/env python3
"""legacy_audit.py — 旧卡体检：把存量卡按当前细则扫一遍，列出待修清单。

背景：新建与覆盖时 5.15/5.16 能拦下「以人名为题」「职务卡缺任职状态」，但存量卡
早已写进云端，闸门只盯本轮草稿，看不见它们。补一次体检，让旧卡问题在流程里被
扫出来，而不是等有人逐张翻。

用法:
  python scripts/legacy_audit.py --tag "时政/人事"
  python scripts/legacy_audit.py --tag "时政/人事" --end-date <YYYY-MM-DD> --limit 80
  python scripts/legacy_audit.py --tag "时政/人事" --auto-page
  python scripts/legacy_audit.py --ids "id1,id2"
  python scripts/legacy_audit.py --tag "时政/人事" --fix-preview
  python scripts/legacy_audit.py --tag "时政/人事" --fix-apply --confirm-fix

判据不在这里新写：格式与内容项直接跑 validate_memo.check；干部题另判
「概念名是人名」与「概念名带任职动作」，后者是事件名，不是对象名。
退出码: 0 无待修且扫描完整 / 1 有待修项（当轮按 H22b 修卡） / 2 标签簇未扫完（取数截断）。
"""

from __future__ import annotations

import contextlib
import difflib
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
    tool_data_or_none,
)
from memo_util import (  # noqa: E402
    has_tag_token,
    memo_has_tag,
    memo_signature,
    undo_render_blank,
)

_OPTS = [
    Opt("--tag", "tag", default="", hint="按标签体检一簇存量卡"),
    Opt("--ids", "ids_raw", default="", hint="；多个 id 请用逗号在一次里给全"),
    Opt("--limit", "limit", "int", low=1, default=100),
    Opt("--end-date", "end_date", default="",
        hint="只扫该日期（含）之前的卡；截断后用输出给的 --end-date 分段续扫"),
    Opt("--current", "current_raw", default="",
        hint="本轮卡 id（逗号分隔）；默认取最近一次建卡关账的 id"),
    Opt("--auto-page", "auto_page", "flag",
        hint="配合 --tag：按 --limit 自动按日期游标续扫到穷尽，不再手工抄 --end-date"),
    Opt("--fix-preview", "fix_preview", "flag",
        hint="只读预览存量格式的安全机械修复清单（不写云）"),
    Opt("--fix-apply", "fix_apply", "flag",
        hint="执行 --fix-preview 列出的机械修复（须同时给 --confirm-fix）"),
    Opt("--confirm-fix", "confirm_fix", "flag",
        hint="确认批量写云执行存量格式修复"),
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


_STATE_LABEL_RE = re.compile(
    r"(?:[-*~\u2022]\s*)?(?:\d{1,2}[.、)]\s*)?"
    r"(?:当前|进展|最新|追踪|更新|既往)?状态"
)


def _reason_key(reason: str) -> str:
    """比较修复前后是否新增问题类别：行号会因删行/插行漂移，比较时抹掉。"""
    return re.sub(r"第\s*\d+\s*行", "第N行", reason or "")


def _split_glued_bullet(line: str) -> tuple[list[str], int]:
    """把验证器判为粘连的要点拆成多行；返回 (新行列表, 拆出的要点数)。"""
    s = line.strip()
    if not s:
        return [line], 0
    positions = []
    for m in validate_memo._GLUE_BULLET.finditer(s):
        pos = m.start() + 1
        if pos > 0 and pos < len(s):
            positions.append(pos)
    if not positions:
        return [line], 0
    parts = []
    start = 0
    for pos in positions:
        parts.append(s[start:pos].rstrip())
        start = pos
    parts.append(s[start:].strip())
    parts = [x for x in parts if x]
    return parts, len(parts) - 1


def safe_fix(content: str) -> tuple[str, list[str]]:
    """只做机械格式修复，返回 (修复后的正文, 变更说明)；无可安全修复时返回原文。

    只处理能由验证器逐条复验的硬伤：缺「要点：」引导行、粘连要点、加粗 / 斜体 /
    删除线 / 反引号、水平分隔线、裸状态行。任何会新增或未减少验证器 ERR 的改动都
    整体回退——本函数不改写事实、不做语义删改，也不处理需要人判断的事件名 / 人名题。
    """
    text = _plain(content)
    before = audit_one(text)
    if not before:
        return text, []
    changes: list[str] = []
    raw_lines = text.split("\n")
    lines: list[str] = []
    removed_rules = removed_status = 0
    for ln in raw_lines:
        s = ln.strip()
        if s and validate_memo._RULE_RE.match(s):
            removed_rules += 1
            continue
        if s:
            m = validate_memo.META_STATUS_LINE_RE.match(s)
            if m:
                label = m.group(0).strip().rstrip("：:").strip()
                if _STATE_LABEL_RE.fullmatch(label):
                    removed_status += 1
                    continue
        lines.append(ln)
    if removed_rules:
        changes.append(f"删除水平分隔线 {removed_rules} 行")
    if removed_status:
        changes.append(f"删除裸状态行 {removed_status} 行")

    backticks = sum(ln.count("`") for ln in lines)
    if backticks:
        lines = [ln.replace("`", "") for ln in lines]
        changes.append(f"删除反引号 {backticks} 个")

    bold = italic = deletion = 0
    new_lines: list[str] = []
    for idx, ln in enumerate(lines):
        if idx == 0:
            new_lines.append(ln)
            continue
        s = ln
        s, n = validate_memo._BOLD_ITALIC_RE.subn(lambda m: m.group(0)[3:-3], s)
        bold += n
        s, n = validate_memo._BOLD_RE.subn(lambda m: m.group(0)[2:-2], s)
        bold += n
        s, n = validate_memo._DELETION_RE.subn(lambda m: m.group(0)[2:-2], s)
        deletion += n
        s, n = validate_memo._ITALIC_RE.subn(lambda m: m.group(1), s)
        italic += n
        s, n = validate_memo._ITALIC_ASCII_RE.subn(lambda m: m.group(1), s)
        italic += n
        new_lines.append(s)
    lines = new_lines
    if bold:
        changes.append(f"删除加粗/粗斜体标记 {bold} 处")
    if italic:
        changes.append(f"删除斜体标记 {italic} 处")
    if deletion:
        changes.append(f"删除删除线标记 {deletion} 处")

    split_lines: list[str] = []
    glued = 0
    for ln in lines:
        pieces, n = _split_glued_bullet(ln)
        split_lines.extend(pieces)
        glued += n
    lines = split_lines
    if glued:
        changes.append(f"拆分粘连要点 {glued} 处")

    filled = [i for i, ln in enumerate(lines) if ln.strip()]
    if len(filled) >= 3:
        concept_at = filled[1]
        has_heading = any(validate_memo._HEADING_RE.match(ln)
                          for ln in lines[concept_at + 1:])
        bullet_at = next((i for i in range(concept_at + 1, len(lines))
                          if lines[i].lstrip().startswith("- ")), None)
        if not has_heading and bullet_at is not None:
            insert = ["要点："]
            if bullet_at > 0 and lines[bullet_at - 1].strip():
                insert.insert(0, "")
            lines[bullet_at:bullet_at] = insert
            changes.append("补「要点：」引导行")

    fixed = "\n".join(lines)
    fixed = re.sub(r"\n{3,}", "\n\n", fixed).strip("\n")
    if not changes or fixed == text:
        return text, []
    after = audit_one(fixed)
    before_keys = {_reason_key(r) for r in before}
    new_kinds = [r for r in after if _reason_key(r) not in before_keys]
    if new_kinds or len(after) >= len(before):
        return text, []
    return fixed, changes


def _apply_fix(client: FlomoClient, memo_id: str, expected: str,
               fixed: str) -> tuple[bool, str]:
    """写前重读确认正文未变，写入后立即回读逐字验收；写请求只发一次。

    单卡异常只返回失败原因，不向上抛：一张失败不能截断整批后续卡；写请求异常
    还可能是「已落库但没收到确认」，必须提示先回读确认，绝不自动重发。
    """
    try:
        current = _fetch_all(client, [memo_id])
    except Exception as exc:  # noqa: BLE001 — 单卡异常不中断整批
        return False, f"写前重读异常，未写云：{exc}"
    if memo_id not in current:
        return False, "写前重读取不到全文"
    if current[memo_id] != expected:
        return False, "正文已变化，未写入"
    try:
        result = client.tool("memo_update", {"id": memo_id, "content": fixed})
    except Exception as exc:  # noqa: BLE001 — 写云异常一律按是否可能落库分类，不中断整批
        if getattr(exc, "request_sent", None) is False:
            return False, f"写入请求未发出，未写云：{exc}"
        return False, ("写入请求异常，状态未知（可能已落库）——"
                       f"先回读该卡确认，禁止直接重发：{exc}")
    got_id = str((tool_data_or_none(result) or {}).get("id") or "")
    if got_id != memo_id:
        return False, "写响应未确认 id"
    try:
        got = _fetch_all(client, [memo_id])
    except Exception as exc:  # noqa: BLE001
        return False, f"已写入但回读异常（先回读确认，禁止重发）：{exc}"
    if memo_id not in got:
        return False, "回读取不到全文"
    if _plain(got[memo_id]) != fixed:
        return False, "回读正文与修复稿不一致"
    with contextlib.suppress(Exception):
        import sop_gate
        sop_gate.invalidate_read_caches()
    return True, ""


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
    page = search_memos_paged(client, params, limit, accept=lambda m: memo_has_tag(m, tag))
    ids = [str(m.get("id")) for m in page.memos if m.get("id")]
    return ids, page.stop_reason, page.oldest_date


def _collect_tag_auto(client: FlomoClient, tag: str, limit: int,
                      end_date: str = "") -> tuple[list[str], bool, int, str, str]:
    """`--auto-page`：反复按日期游标取下一页，去重累计到扫完或游标卡死。"""
    ids: list[str] = []
    seen: set[str] = set()
    cursor = end_date
    pages = 0
    while True:
        batch, stop_reason, oldest = _collect_tag_ids(client, tag, limit, cursor)
        pages += 1
        added = 0
        for mid in batch:
            if mid not in seen:
                seen.add(mid)
                ids.append(mid)
                added += 1
        if stop_reason == "exhausted":
            return ids, False, pages, stop_reason, oldest
        if stop_reason == "stalled" or not oldest or oldest == cursor or added == 0:
            return ids, True, pages, stop_reason, oldest
        cursor = oldest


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
    if ns["auto_page"] and not tag:
        raise UsageError("--auto-page 只能配合 --tag 使用")
    if ns["confirm_fix"] and not ns["fix_apply"]:
        raise UsageError("--confirm-fix 只能配合 --fix-apply 使用")
    if ns["fix_apply"] and not ns["confirm_fix"]:
        raise UsageError("--fix-apply 会写云，必须同时给 --confirm-fix（先跑 --fix-preview 核对清单）")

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
        if ns["auto_page"]:
            tag_ids, truncated, auto_pages, stop_reason, oldest_date = _collect_tag_auto(
                client, tag, ns["limit"], end_date)
            for mid in tag_ids:
                if mid not in ids:
                    ids.append(mid)
            print(f"[自动续扫] {auto_pages} 页，取到 {len(tag_ids)} 张"
                  + ("（未扫完）" if truncated else ""), file=sys.stderr)
            if truncated:
                why = ("日期游标无法前进（同一天卡片超过单页上限 50）"
                       if stop_reason == "stalled" else f"达到 --limit {ns['limit']}")
                print(f"[截断] 标签「{tag}」{why}：自动续扫已停，"
                      "簇内可能还有卡未扫到，本次结果不得当作全簇干净",
                      file=sys.stderr)
                if stop_reason == "limit" and oldest_date:
                    print(f"[提示] 自动续扫停在第 {auto_pages} 页，截止日 {oldest_date} 内"
                          f"命中卡片超过 --limit {ns['limit']}；请调大 --limit 后重跑 --auto-page",
                          file=sys.stderr)
        else:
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

    fix_rows: list[tuple[str, str, str, str, list[str]]] = []
    if ns["fix_preview"] or ns["fix_apply"]:
        for mid in ids:
            if mid not in full:
                continue
            fixed, changes = safe_fix(full[mid])
            if changes:
                fix_rows.append((mid, _concept(full[mid]), full[mid], fixed, changes))
        print(f"[修复预览] 可机械修复 {len(fix_rows)} 张")
        for mid, concept, before, fixed, changes in fix_rows:
            print(f"[可修] {mid} | {concept}")
            for change in changes:
                print(f"   - {change}")
            diff = list(difflib.unified_diff(
                before.splitlines(), fixed.splitlines(),
                fromfile="改前", tofile="修复后", lineterm="", n=0))
            shown = diff[2:22]
            for line in shown:
                print(f"      {line}")
            remaining = len(diff) - 2 - len(shown)
            if remaining > 0:
                print(f"      …另有 {remaining} 行差异")
        if not fix_rows:
            print("   （没有符合安全规则的机械修复项）")

    apply_failed = 0
    if ns["fix_apply"]:
        for mid, concept, before, fixed, _changes in fix_rows:
            try:
                ok, why = _apply_fix(client, mid, before, fixed)
            except Exception as exc:  # noqa: BLE001 — 单卡异常不中断整批
                ok, why = False, f"修复过程异常：{exc}"
            if ok:
                full[mid] = fixed
                print(f"[已修复] {mid} | {concept}")
            else:
                apply_failed += 1
                print(f"[失败] {mid} 修复未通过：{why}", file=sys.stderr)
        print(f"[修复汇总] 成功 {len(fix_rows) - apply_failed} 张，"
              f"失败 {apply_failed} 张")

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
    if apply_failed or bad:
        return 1
    return 2 if truncated else 0

if __name__ == "__main__":
    sys.exit(cli_entry(main, errors=(FlomoError,), prefix="[失败] 体检未能进行：", usage_code=1))
