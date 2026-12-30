#!/usr/bin/env python3
"""退出留痕 —— 任何"不建卡"的决定必须经过本脚本，禁止嘴上说退出就退出。

核心防伪造：脚本自己去HTTP请求每个search_url，验证：
  1. URL能访问（不是编造的域名）
  2. 页面内容里确实包含该对象关键词
  3. 页面标题/内容里确实出现我写的title片段
这样手写假URL直接被拦。

**抓取必须走 fetch_article.py**：本脚本早期自带一份裸 urllib 抓取，UA 与请求头
都很单薄，遇到微信文章页这类反爬会被挡在「环境异常」验证页外——而
fetch_article.py 走 net_util（完整浏览器头、多通道回落、站点专用选择器）能正常
拿到全文。两套实现的后果是：**同一篇文章，写卡时抓得到、退出留痕时抓不到**，
于是每条微信公众号来源都无法通过退出闸门，报错还指向「术语取错词」，与真实
原因完全无关。故此处改为调用 fetch_article.py 取正文，不再自带抓取。
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import postcheck_util
import receipt_util
import round_ledger


def fetch_page(url: str, timeout: int = 60) -> str:
    """抓取页面正文，失败返回空串。

    复用 fetch_article.py：它自带站点选择器、出网通道回落与完整请求头，是仓库
    里唯一「能稳定抓到正文」的实现。自带一份裸抓取会与它得出不同结果——典型
    如微信文章页，fetch_article 抓得到全文，裸抓取只拿到「环境异常」验证页。
    """
    import subprocess
    import tempfile
    from pathlib import Path as _Path
    script = _Path(__file__).resolve().parent / "fetch_article.py"
    with tempfile.TemporaryDirectory() as tmp:
        out = _Path(tmp) / "page.txt"
        try:
            proc = subprocess.run(
                [sys.executable, str(script), url, "--out", str(out), "--no-ledger"],
                capture_output=True, text=True, timeout=timeout,
                encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 — 取正文是尽力而为：任何失败都只该得到空文本，
            # 由调用方按「对象名不在页内」报错，不该把取件失败伪装成别的问题
            return ""
        if proc.returncode != 0 or not out.exists():
            return ""
        try:
            return out.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""


def _nearby_runs(page_text: str, term: str, limit: int = 3) -> list[str]:
    """从页面里挑出与术语有字符交集的连续中文串，按重合度降序，供报错时建议。

    只做「提示该取哪个词」，不参与放行判定——判据仍是 chunks 必须整段命中。
    重合度用字符交集大小衡量：交得越多越可能是页面上对应的那个词。
    """
    term_chars = set(re.sub(r"[\s\W_]+", "", term))
    if not term_chars:
        return []
    runs = re.findall(r"[\u4e00-\u9fa5]{2,}", page_text[:20000])
    scored = []
    for run in runs:
        overlap = len(set(run) & term_chars)
        if overlap >= 2:
            scored.append((overlap, run))
    scored.sort(key=lambda pair: (-pair[0], len(pair[1])))
    out: list[str] = []
    for _, run in scored:
        if run not in out:
            out.append(run)
        if len(out) >= limit:
            break
    return out


def _split_csv(value: str) -> list[str]:
    return [x.strip() for x in (value or "").split(",") if x.strip()]


def _check_deferred(defer: list[str], objs: list[str], bodies: list[str]) -> str:
    """校验 --defer：必须来自本轮对象清单，且不能是已建成本体的对象。"""
    if not defer:
        return ""
    if "none" in defer:
        return "--defer 不能写 none：没有待建对象就不传该参数"
    missing = [n for n in defer if n not in objs]
    if missing:
        return f"--defer 这些不在本轮 --objects 里：{'、'.join(missing)}"
    clash = [n for n in defer if n in bodies and n != "none"]
    if clash:
        return f"--defer 不能包含本轮已建成本体的对象：{'、'.join(clash)}"
    return ""


def _apply_backlog(built_bodies: list[str], defer: list[str], done: list[str],
                   urls: list[str], articles: dict[str, str]) -> None:
    """关账成功后更新跨轮待建清单：完成的移除，未建的记入。"""
    resolved = [n for n in list(built_bodies) + list(done) if n and n != "none"]
    removed = round_ledger.remove_backlog(resolved)
    if removed:
        print(f"[待建] 已从跨轮清单移除 {len(removed)} 个：{'、'.join(removed)}")
    unknown_done = [n for n in done if n not in removed and n not in built_bodies]
    if unknown_done:
        print(f"[提示] --done 中这些不在跨轮待建清单：{'、'.join(unknown_done)}")
    if defer:
        src_url = urls[0] if urls else ""
        added = round_ledger.add_backlog(
            [{"name": n, "url": src_url, "article": articles.get(src_url, "")}
             for n in defer], url=src_url, article=articles.get(src_url, ""))
        if added:
            print(f"[待建] 已记入跨轮待建清单 {len(added)} 个：{'、'.join(added)}"
                  f"（下一轮 fetch_article 自动提醒，--resume-backlog 续作）")
    remaining = round_ledger.peek_backlog()
    if remaining:
        print(round_ledger.backlog_block_message())


def main():
    # 关账同样是写云端账的动作：版本没确认就停住，别把旧判据写进账本（退出码 8）。
    from skill_sync import write_guard
    blocked = write_guard()
    if blocked:
        return blocked
    # 关账同样要凭「这一轮读过细则」：没读就关账，等于把按记忆跑的结果记成合规轮次。
    from skill_load import guard as load_guard
    blocked = load_guard()
    if blocked:
        return blocked
    ap = argparse.ArgumentParser()
    ap.add_argument("--objects", default="", help="逗号分隔的对象清单（所有模式必填）")
    ap.add_argument("--url", required=True,
                    help="本轮素材链接（逗号分隔可多条）；关账凭它对应到抓取时开的轮次")
    ap.add_argument("--published", default="",
                    help="已建卡的 memo id（逗号分隔）；给了即表示本轮以建卡关账，跳过退出三项核验")
    ap.add_argument("--updated", default="",
                    help="--published 里属于「更新既有卡」的 id（逗号分隔），其余按新建算；"
                         "报告要求新建与更新分开写，账本不记这件事就没有判据")
    ap.add_argument("--bodies", default="",
                    help="本轮必须自成一卡的具名本体名（逗号分隔）；每个都须在 --published "
                         "里有同名卡，无本体写 none。此参数不填不许关账（H6c 本体清点）")
    ap.add_argument("--search-log", default="", help="搜索记录JSON路径（退出模式必填）")
    ap.add_argument("--dedup-log", default="", help="dedup输出文件路径（退出模式必填）")
    ap.add_argument("--reason", default="", help="退出理由（退出模式必填）")
    ap.add_argument("--defer", default="",
                    help="本轮未建完、留到下一轮的对象名（逗号分隔）；须属于 --objects，"
                         "写入跨轮待建清单")
    ap.add_argument("--done", default="",
                    help="本轮已处理完的跨轮待建对象名（逗号分隔），从清单移除")
    ap.add_argument("--skip-fetch", action="store_true", help="跳过HTTP校验（仅离线调试用）")
    args = ap.parse_args()

    urls = [u.strip() for u in args.url.split(",") if u.strip()]
    published = [x.strip() for x in args.published.split(",") if x.strip()]
    updated = [x.strip() for x in args.updated.split(",") if x.strip()]
    defer = _split_csv(args.defer)
    done = _split_csv(args.done)
    articles = {r.get("url", ""): r.get("article", "") for r in round_ledger.pending()}
    if not urls:
        print("[退出拦截] --url 为空——关账必须落到具体素材链接", file=sys.stderr)
        return 1

    # 建卡关账：本轮已经产出卡片，三项退出核验不适用；只核 id 形态并关账。
    if published:
        # 对象清单在建卡路径同样必填。此前只有「退出不建卡」分支校验 --objects，
        # 建卡路径可以完全不列对象，于是「先列对象再查重」这一步没有任何机械落点：
        # 拿标题词（`智商税` 这类泛概念）当对象去查，命中一堆同主题噪音，从输出上
        # 看不出少了一步。所以这里只做一件事：不给对象名单，不许关账。
        objs = [o.strip() for o in args.objects.split(",") if o.strip()]
        if not objs:
            print("[退出拦截] 建卡关账也要给 --objects：先把本轮对象逐个列出来再查重，"
                  "不能拿标题词当对象", file=sys.stderr)
            return 1
        bad = [x for x in published if not re.fullmatch(r"[A-Za-z0-9]{8,}", x)]
        if bad:
            print(f"[退出拦截] --published 里有不像 memo id 的值：{', '.join(bad)}",
                  file=sys.stderr)
            return 1
        # H6c 本体清点：只拆机制卡、把本体当背景，是这套流程里最难自查的一种漏建——
        # 卡片本身都合规、报告也能对上账，唯独「条例/型号/产品」这类具名本体没有卡。
        # 光靠正文写一句「本体必成一卡」挡不住，因为没人会在自己漏写时主动承认漏写。
        # 所以把「本轮有哪些本体」变成必填项，再拿云端标题逐个比对：
        # 说无本体要显式写 none，留空即拦——空值正是这条要堵的形态。
        bodies = [b.strip() for b in args.bodies.split(",") if b.strip()]
        if not bodies:
            print("[退出拦截] 缺 --bodies：本轮对象清单里的具名本体必须逐个列出来关账"
                  "（条例/标准/型号/产品/机构这类能独立回答「这是什么」的对象），"
                  "确认本轮没有本体才写 `--bodies none`。", file=sys.stderr)
            return 1
        defer_err = _check_deferred(defer, objs, bodies)
        if defer_err:
            print(f"[退出拦截] {defer_err}", file=sys.stderr)
            return 1
        if bodies != ["none"]:
            # 标题来源：线上优先批量回读；离线用例用 FLOMO_TITLE_STUB 注入
            # （{"id": "标题"}），否则每跑一次校验都要联网，用例没法钉这条判据。
            stub = os.environ.get("FLOMO_TITLE_STUB")
            from verify_card import card_concept as _concept
            from verify_card import fetch_many as _fetch_many
            from verify_card import run as _vrun
            titles: dict[str, str] = {}
            if stub:
                try:
                    stub_titles = json.loads(stub)
                except json.JSONDecodeError:
                    print("[退出拦截] FLOMO_TITLE_STUB 不是合法 JSON", file=sys.stderr)
                    return 1
                titles = {mid: (stub_titles.get(mid) or "").strip() for mid in published}
            else:
                try:
                    batch = _fetch_many(published)
                except Exception:  # noqa: BLE001 — 批量失败走下方逐张路径，保留单张诊断
                    batch = {}
                for mid in published:
                    memo = batch.get(mid)
                    if memo is not None:
                        titles[mid] = _concept(memo).strip()
                        continue
                    try:
                        _checks, info = _vrun(mid)
                    except Exception as exc:  # noqa: BLE001  回读失败已在 verify 阶段报过，这里不重复判
                        # 按 id 读不到 ≠ 卡片不存在：常见成因是 id 抄错一位（尾字符最像），
                        # 少数是账号侧不可见。标题清点只认概念名，故用本轮声明的对象名
                        # 逐个检索复核——命中同 id 说明卡在、读层有问题；命中别的 id 说明
                        # 业务对象另有其卡（这时该核的是 id，不是重写）。
                        info = None
                        for cand in list(bodies) + list(objs):
                            if cand == "none":
                                continue
                            try:
                                _checks, info = _vrun(mid, hint=cand)
                                break
                            except Exception:  # noqa: BLE001
                                continue
                        if info is None:
                            print(f"[退出拦截] 本体清点取不到卡片标题 {mid}：{exc}"
                                  f"\n  已按本轮对象名检索复核仍未命中。先逐字核对 id"
                                  f"（base64 尾部 3/z、6/y 最易抄混），再确认该卡是否在云端；"
                                  f"不得据此重写这张卡。",
                                  file=sys.stderr)
                            return 1
                    titles[mid] = (info.get("second") or "").strip()
            missing = [b for b in bodies if b not in titles.values()]
            if missing:
                print(f"[退出拦截] 这些本体没有同名卡：{'、'.join(missing)}"
                      f"\n  本轮已建/更新的卡：{'、'.join(sorted(set(titles.values())))}"
                      f"\n  本体不得由机制卡代偿（H6c）：先给本体建卡或更新本体卡再关账；"
                      f"确属同一对象可用既有卡名。", file=sys.stderr)
                return 1
        # --updated 必须是 --published 的子集：写错一个 id 会让报告闸门把新建卡
        # 判成更新卡，两边都「看起来对」，只有对账时才发现分类错了。
        stray = [x for x in updated if x not in published]
        if stray:
            print(f"[退出拦截] --updated 里有不在 --published 里的 id：{', '.join(stray)}",
                  file=sys.stderr)
            return 1
        bad_up = [x for x in updated if not re.fullmatch(r"[A-Za-z0-9]{8,}", x)]
        if bad_up:
            print(f"[退出拦截] --updated 里有不像 memo id 的值：{', '.join(bad_up)}",
                  file=sys.stderr)
            return 1
        # 本轮新建、十分钟内又改写的卡按新建计（H39）：模型写完一张卡常因回读
        # 发现措辞失实就地覆写一次，人手会把这类 id 写进 --updated，报告于是把
        # 本轮才出现的卡说成「更新」。判据取建卡时间戳（publish 建卡那一手已留痕）。
        recent = [x for x in updated if round_ledger.created_within(x)]
        if recent:
            updated = [x for x in updated if x not in recent]
            print(f"[提示] 这些卡本轮新建后十分钟内又改写，按新建计：{', '.join(recent)}")
        # 本轮真的走过覆盖更新（publish 的 --update-id 分支已留痕），却在 --updated
        # 里没写：账本会把更新卡记成新建，报告只能把它塞进「新建：」段——读起来就是
        # 「这张是新卡」，与事实相反。这类错云端看不出来，只能在这一手拦住。
        forgot = [x for x in round_ledger.peek_updates()
                  if x in published and x not in updated
                  and not round_ledger.created_within(x)]
        if forgot:
            print(f"[退出拦截] 这些 id 本轮是覆盖更新，但 --updated 没写：{', '.join(forgot)}"
                  f"\n  账本会把它们记成新建，报告就会把更新卡写进「新建：」段。"
                  f"\n  补上 `--updated {','.join(forgot)}` 再关账。",
                  file=sys.stderr)
            return 1
        # 复盘（第 10 步）是阻塞项，此前没有任何东西检查它跑没跑：publish 与
        # verify_card 都过、关账照常打印「已关闭」，漏跑复盘与跑完复盘外观相同。
        # 判据取 dedup.py --id 落的凭证，逐张核对本轮 --published。
        not_reviewed = postcheck_util.missing(published)
        if not_reviewed:
            print(f"[退出拦截] 这些卡还没跑复盘（dedup.py --id 无凭证）："
                  f"{', '.join(not_reviewed)}"
                  f"\n  第 10 步复盘是阻塞项：逐张 `python3 scripts/dedup.py --id <id>`"
                  f"（并现查标签簇）跑完再关账。", file=sys.stderr)
            return 1
        updated_arg = ",".join(updated)
        backfilled, missed, repeat = [], [], []
        for u in urls:
            if round_ledger.close_round(
                    u, "published", ",".join(published), updated_arg) is not None:
                continue
            # 已经结过账、又没有新的未结轮次：这是重复关账。再往下就会「补开一轮再关」，
            # 账本多一条同名记录，而屏幕上照样打印「已关闭」——重复执行的错被成功文案盖住。
            if round_ledger.closed_before(u) is not None:
                repeat.append(u)
                continue
            # 账上没有这条素材：本轮没走抓取开账（直接粘贴全文），或旧轮次已被裁掉。
            # 补开一轮再关，否则 report_check 取不到 id，报告闸门对这类素材整体失效。
            round_ledger.open_round(u)
            if round_ledger.close_round(
                    u, "published", ",".join(published), updated_arg) is not None:
                backfilled.append(u)
            else:
                missed.append(u)
        split = (f"（新建 {len(published) - len(updated)} / 更新 {len(updated)}）"
                 if updated else "")
        print(f"[关账] 建卡 {len(published)} 张{split}，对象 {len(objs)} 个"
              f"（{'、'.join(objs)}），素材 {len(urls)} 条已关闭")
        round_ledger.clear_updates()
        round_ledger.clear_creates()
        if backfilled:
            print("[提示] 这些素材账上原本没有开账记录（直接粘贴全文或旧轮次已裁），"
                  f"已补录一条并关闭：{'、'.join(backfilled)}")
        if repeat:
            print(f"[退出拦截] 这些素材本轮已关账，不再重复关账：{'、'.join(repeat)}"
                  f"\n  同一素材一轮只结一次；确需重开，先重新抓取开账（fetch_article）。",
                  file=sys.stderr)
            return 2
        if missed:
            print(f"[退出拦截] 补录后仍关不上：{'、'.join(missed)}", file=sys.stderr)
            return 1
        built_bodies = [] if bodies == ["none"] else list(bodies)
        _apply_backlog(built_bodies, defer, done, urls, articles)
        return 0

    missing = [n for n, v in (("--objects", args.objects),
                              ("--search-log", args.search_log),
                              ("--dedup-log", args.dedup_log),
                              ("--reason", args.reason)) if not v]
    if missing:
        print(f"[退出拦截] 退出模式缺参数：{'、'.join(missing)}", file=sys.stderr)
        return 1

    errors = []

    # 1. 对象清单
    objs = [o.strip() for o in args.objects.split(",") if o.strip()]
    if not objs:
        errors.append("对象清单为空——必须先列对象清单，逐个审视")
    defer_err = _check_deferred(defer, objs, [])
    if defer_err:
        errors.append(defer_err)

    # 2. 读search_log
    sp = Path(args.search_log)
    if not sp.exists():
        errors.append(f"搜索记录不存在: {sp}")
        data = None
    else:
        try:
            data = json.loads(sp.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001 — 记录文件损坏本身就是要在报告里说的一条错误
            errors.append(f"搜索记录解析失败: {e}")
            data = None

    if data is not None:
        if not data.get("searched"):
            errors.append("搜索记录里 searched 不为 true——必须真的搜过")
        terms = data.get("terms", [])
        if not terms:
            errors.append("搜索记录里 terms 为空——至少搜过一个对象")

        for t in terms:
            term = t.get("term", "?")
            url = t.get("search_url", "")
            title = t.get("title", "")
            if not url:
                errors.append(f"术语 {term} 缺 search_url")
                continue
            if not title:
                errors.append(f"术语 {term} 缺 title")
                continue

            ok, why = receipt_util.find_url(url)
            if not ok:
                errors.append(
                    f"术语 {term} 的search_url 不在检索回执里（{why}）: {url}——"
                    f"先把查询真跑一遍 search_web.py（平台结果用 --import 记入）再留痕"
                )
                continue

            if args.skip_fetch:
                continue

            # 真去抓URL，验证不是编造
            page_text = fetch_page(url)
            if not page_text or len(page_text) < 200:
                errors.append(
                    f"术语 {term} 的search_url抓不到内容（可能是编造的URL）: {url}——"
                    f"必须填真实可访问的文章页"
                )
                continue

            # 页面内容里必须包含对象关键词（去掉标点后比对）
            def normalize(s):
                return re.sub(r"[\s\W_]+", "", s).lower()

            page_norm = normalize(page_text[:20000])
            chunks = re.findall(r"[\u4e00-\u9fa5]{2,}", term)
            hit = False
            for c in chunks:
                if normalize(c) and normalize(c) in page_norm:
                    hit = True
                    break
            if not hit and chunks:
                # 报错要能直接改：给出页面里与术语有字符交集的连续中文串，让人一眼
                # 看出该取哪一个。此前只报 chunks[0] 并说「疑似编造」——术语是自己
                # 组织的语言时（如「车辆占用公共充电桩」对页面的「充电位都被无人驾驶
                # 出租车占了」），那条提示既吓人又指不到改正方向，只能靠反复试。
                near = _nearby_runs(page_text, term)
                hint = ("；页面里相关的词有：" + "、".join(near)) if near else ""
                errors.append(
                    f"术语 {term} 在 search_url 页面里找不到对应的中文词——"
                    f"术语要取页面原词的连续片段，不能自己组织语言{hint}"
                )

    # 3. dedup
    dp = Path(args.dedup_log)
    if not dp.exists():
        errors.append(f"dedup记录不存在: {dp}")
    else:
        content = dp.read_text(encoding="utf-8", errors="replace")
        if "关键词" not in content:
            errors.append("dedup输出里没有'关键词'段——dedup没有真的跑过")

    if len(args.reason) < 10:
        errors.append("退出理由太短")

    if errors:
        print("[退出拦截] 不允许就这样退出：", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        print(file=sys.stderr)
        print("正确流程：", file=sys.stderr)
        print("  1. fetch_article 抓取并读回全文", file=sys.stderr)
        print("  2. 列出全部对象清单", file=sys.stderr)
        print("  3. 对每个对象调 general_search，把返回的 title/snippet/url 原样写入 search_log", file=sys.stderr)
        print("  4. 跑dedup.py查重，保存输出到文件", file=sys.stderr)
        print("  5. 确认确实无建卡价值，再跑本脚本留痕", file=sys.stderr)
        return 1

    backfilled, missed = [], []
    for u in urls:
        if round_ledger.close_round(u, "exit", f"{len(objs)} 个对象") is not None:
            continue
        round_ledger.open_round(u)
        if round_ledger.close_round(u, "exit", f"{len(objs)} 个对象") is not None:
            backfilled.append(u)
        else:
            missed.append(u)
    print(f"[退出留痕] 已记录：{len(objs)}个对象审视完毕，HTTP校验通过；素材 {len(urls)} 条已关账")
    if backfilled:
        print("[提示] 这些素材账上原本没有开账记录（直接粘贴全文或旧轮次已裁），"
              f"已补录一条并关闭：{'、'.join(backfilled)}")
    if missed:
        print(f"[退出拦截] 补录后仍关不上：{'、'.join(missed)}", file=sys.stderr)
        return 1
    _apply_backlog([], defer, done, urls, articles)
    return 0


if __name__ == "__main__":
    sys.exit(main())
