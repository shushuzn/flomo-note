#!/usr/bin/env python3
"""report_check.py 回归用例（离线，不联网）。

两次事故各钉一组判据：
  1. 卡片全做对、关账也做了，末条回复却只发「建了 2 张卡。」——逐卡明细整段
     缺失，报告是流水线里唯一没有校验器的一段，机器侧看不见；
  2. 新建 3 张、更新 1 张混在一句「建了 4 张卡」里——明细齐全，但读者分不出
     哪几张是这轮新落的、哪几张是改既有卡。云端也分不出（新建卡的 created_at
     可能就是今天），所以分类只能由账本 `updated` 给出。

本用例钉住：明细条数、id 归属、字数/标签/概念名对账、说明段字数上限、
「新建」「更新」两段分写与归类正确。

账本与云端都用假数据注入：`round_ledger.ledger_path` 指到临时文件，
`verify_card.fetch` 换成返回固定 word_count 的假函数——用例不碰真实云、不联网。
退出码 0 = 全部通过。
"""

COVERS = ("report_check",)

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

RESULTS = []


def check(label, ok, detail=""):
    RESULTS.append(ok)
    line = f"{'PASS' if ok else 'FAIL'}  {label}"
    if not ok and detail:
        line += f"\n      {detail}"
    print(line)


CARDS = {
    "MjY0MTIzNTAw": {"word_count": 444, "tags": ["a", "b"],
                     "content": "#产业/游戏<br>\n蓝图（Blueprints）<br>\n\n正文\n"},
    "MjY0MTIzNTMw": {"word_count": 479, "tags": ["a"],
                     "content": "#科技/编程语言 #产业/游戏<br>\nVerse<br>\n\n正文\n"},
    "MjY0MTIzNTQw": {"word_count": 512, "tags": ["a"],
                     "content": "#产业/游戏<br>\n场景图<br>\n\n正文\n"},
    "MjY0MTIzNTgw": {"word_count": 300, "tags": ["a"],
                     "content": "#产业/游戏<br>\n蓝图（Blueprints）甲<br>\n\n"
                                "同一段正文讲的是同一个对象与同一条结论\n"},
    "MjY0MTIzNTkw": {"word_count": 300, "tags": ["a"],
                     "content": "#产业/游戏<br>\n蓝图（Blueprints）乙<br>\n\n"
                                "同一段正文讲的是同一个对象与同一条结论\n"},
    "MjY0MTIzNTYw": {"word_count": 320, "tags": ["a"],
                     "content": "#产业/游戏<br>\n蓝图（Blueprints）<br>\n\n正文\n"},
    "MjY0MTIzNTUw": {"word_count": 600, "tags": ["a"],
                     "content": "#AI/智能体<br>\nDots：常驻智能体<br>\n\n正文\n"},
}
URL = "https://example.com/a"


def _prepare(ids, outcome="published", updated=()):
    tmp = tempfile.mkdtemp(prefix="rc_")
    ledger = Path(tmp) / "rounds.json"
    ledger.write_text(json.dumps({
        "rounds": [{
            "url": URL, "article": "", "opened_at": "t", "closed_at": "t",
            "outcome": outcome, "detail": ",".join(ids),
            "updated": ",".join(updated),
        }]
    }, ensure_ascii=False), encoding="utf-8")
    os.environ["FLOMO_ROUND_LEDGER"] = str(ledger)


_REAL_FETCH = None
_REAL_FETCH_MANY = None


def _install_fake_fetch():
    """换掉 fetch / fetch_many 取假卡片；必须在 main 里成对还原——本仓库的用例是被当脚本
    在同一进程里执行的，漏还原会让后面 test_verify_card 拿到假取件而 KeyError。"""
    global _REAL_FETCH, _REAL_FETCH_MANY
    import verify_card
    if _REAL_FETCH is None:
        _REAL_FETCH = verify_card.fetch
    if _REAL_FETCH_MANY is None:
        _REAL_FETCH_MANY = verify_card.fetch_many
    verify_card.fetch = lambda memo_id, client=None: dict(CARDS[memo_id], id=memo_id)
    verify_card.fetch_many = lambda memo_ids, client=None: {
        mid: dict(CARDS[mid], id=mid) for mid in memo_ids if mid in CARDS
    }


def _restore_fetch():
    import verify_card
    if _REAL_FETCH is not None:
        verify_card.fetch = _REAL_FETCH
    if _REAL_FETCH_MANY is not None:
        verify_card.fetch_many = _REAL_FETCH_MANY


def _run(text):
    import report_check
    return report_check.main(["--text", text, "--url", URL])


def _run_emit(text, path):
    import report_check
    return report_check.main(["--text", text, "--url", URL, "--emit", str(path)])


def main() -> int:
    global _LEDGER_ENV
    _LEDGER_ENV = os.environ.get("FLOMO_ROUND_LEDGER")
    _install_fake_fetch()
    try:
        return _run_all()
    finally:
        _restore_fetch()
        if _LEDGER_ENV is None:
            os.environ.pop("FLOMO_ROUND_LEDGER", None)
        else:
            os.environ["FLOMO_ROUND_LEDGER"] = _LEDGER_ENV


def _run_all() -> int:

    # 1. 事故原形：只有一句「建了 2 张卡。」→ 必须拦
    _prepare(list(CARDS)[:2])
    rc = _run("建了 2 张卡。")
    check("只发半句的报告被拦（事故原形）", rc == 1, f"退出码 {rc}")

    # 2. 全新建 + 独立「新建」段 → 放行
    good = (
        "建了 2 张卡。\n\n"
        "新建：\n\n"
        "- 蓝图（Blueprints）：引擎里搭逻辑的节点图，这轮记它与 Verse 的分工。"
        "MjY0MTIzNTAw，#产业/游戏，实测 444 字\n"
        "- Verse：新语言，这轮记它的类型系统与场景图接法。"
        "MjY0MTIzNTMw，#科技/编程语言 #产业/游戏，实测 479 字"
    )
    rc = _run(good)
    check("明细齐全且对账一致时放行", rc == 0, f"退出码 {rc}")

    # 2a. 一句话列成一坨、数据行统一收在末尾 → 必须拦（第四节要的是逐卡成组）
    stacked = (
        "建了 2 张卡。\n\n"
        "新建：\n\n"
        "- 蓝图（Blueprints）：引擎里搭逻辑的节点图。\n"
        "- Verse：新语言，记它的类型系统。\n\n"
        "蓝图（Blueprints）：MjY0MTIzNTAw，#产业/游戏，实测 444 字\n"
        "Verse：MjY0MTIzNTMw，#科技/编程语言 #产业/游戏，实测 479 字"
    )
    rc = _run(stacked)
    check("一张卡拆成两行（旧写法）被拦", rc == 1, f"退出码 {rc}")

    # 2c. 数据行跟在另一张卡的话后面 → 必须拦（成组连错对象）
    swapped = (
        "建了 2 张卡。\n\n"
        "新建：\n\n"
        "- 蓝图（Blueprints）：引擎里搭逻辑的节点图。MzY0MTIzNTAw，#产业/游戏，实测 444 字\n"
        "- Verse：新语言，记它的类型系统。\n"
        "Verse：MjY0MTIzNTMw，#科技/编程语言 #产业/游戏，实测 479 字"
    )
    rc = _run(swapped)
    check("条目里不带本卡 id 被拦", rc == 1, f"退出码 {rc}")

    # 2d. 执行侧步骤不外发（H6g）：把对象清单抖进报告 → 必须拦
    _prepare(list(CARDS)[:2])
    leak = good + "\n先说对象清单：蓝图、Verse 两个都建了。"
    rc = _run(leak)
    check("报告里写对象清单被拦", rc == 1, f"退出码 {rc}")

    # 2e. 请示语同理：把执行者该定的判回给用户 → 必须拦
    ask = good + "\n需要我把这两张也挂到同一个标签下吗。"
    rc = _run(ask)
    check("报告里请示用户被拦", rc == 1, f"退出码 {rc}")

    # 2f. 段标题与明细之间只隔一个换行 → 必须拦（渲染会把两行并成
    # 「新建：- 概念……」一行，实发事故的形态）
    glued = good.replace("新建：\n\n", "新建：\n")
    rc = _run(glued)
    check("段标题下不空一行被拦", rc == 1, f"退出码 {rc}")

    # 2b. 全新建却没写「新建」段（都并进开头句）→ 必须拦
    flat = good.replace("新建：\n\n", "")
    rc = _run(flat)
    check("全新建但缺「新建」段被拦", rc == 1, f"退出码 {rc}")

    # 2c. 概念名本身含全角冒号：明细行要按最后一个冒号切出 id → 放行
    _prepare(["MjY0MTIzNTUw"])
    colon_name = (
        "建了 1 张卡。\n\n"
        "新建：\n\n"
        "- Dots：常驻智能体：这轮记它的常驻形态。"
        "MjY0MTIzNTUw，#AI/智能体，实测 600 字"
    )
    rc = _run(colon_name)
    check("概念名含冒号时明细仍可解析", rc == 0, f"退出码 {rc}")

    # 3. 字数抄错 → 必须拦
    bad_n = good.replace("实测 444 字", "实测 450 字")
    rc = _run(bad_n)
    check("字数与云端不符被拦", rc == 1, f"退出码 {rc}")

    # 4. 标签少写 → 必须拦
    bad_tag = good.replace("#科技/编程语言 #产业/游戏，实测 479", "#科技/编程语言，实测 479")
    rc = _run(bad_tag)
    check("标签少写被拦", rc == 1, f"退出码 {rc}")

    # 5. 概念名写错 → 必须拦
    bad_name = good.replace("Verse：MjY0MTIzNTMw", "Varse：MjY0MTIzNTMw")
    rc = _run(bad_name)
    check("概念名不符被拦", rc == 1, f"退出码 {rc}")

    # 6. 明细里混入不属于本轮的 id → 必须拦
    extra = good + "\n- 别的卡：混进来的另一张。MjYwMDAwMDAw，#产业/游戏，实测 300 字"
    rc = _run(extra)
    check("混入非本轮 id 被拦", rc == 1, f"退出码 {rc}")

    # 7. 说明段超限（2 张卡上限 150 字）→ 必须拦
    long_prose = "字" * 151
    rc = _run(long_prose + "\n\n新建：\n\n"
              + good.split("\n\n")[-1])
    check("说明段超字数上限被拦", rc == 1, f"退出码 {rc}")

    # 7b. 逐卡那句话超过 40 字 → 必须拦（报告不许复述卡片内容）
    _prepare(list(CARDS)[:2])
    fat_line = "这" * 41
    rc = _run(good.replace("引擎里搭逻辑的节点图，这轮记它与 Verse 的分工。", fat_line))
    check("单卡一句话超过 40 字被拦", rc == 1, f"退出码 {rc}")

    # 7c. 明细行之后再追加补充说明 → 必须拦（尾部说明没有边界，会长成流水账）
    rc = _run(good + "\n\n补充一句：这两张卡都跟同一篇报道有关。")
    check("明细行后的补充说明被拦", rc == 1, f"退出码 {rc}")

    # 7d. 一行「异常：…」是合法收尾 → 放行
    _prepare(list(CARDS)[:2])
    rc = _run(good + "\n\n异常：VT 一直没回，按原文放行。")
    check("一行异常收尾放行", rc == 0, f"退出码 {rc}")

    # 7e. 一行「PS：…」是合法收尾（且可与异常并存、排在异常之后）→ 放行
    _prepare(list(CARDS)[:2])
    rc = _run(good + "\n\nPS：这条素材立住了两个对象，值得留意的是它的边界。")
    check("一行 PS 收尾放行", rc == 0, f"退出码 {rc}")
    rc = _run(good + "\n\n异常：VT 一直没回，按原文放行。\n\nPS：值得留意的是它的边界。")
    check("PS 排在异常之后放行", rc == 0, f"退出码 {rc}")

    # 7f. PS 写两行、或超过 60 字 → 必须拦（它是定长收尾句，不是第二段说明）
    rc = _run(good + "\n\nPS：第一句。\nPS：第二句。")
    check("PS 写两行被拦", rc == 1, f"退出码 {rc}")
    rc = _run(good + "\n\nPS：" + "这" * 60)
    check("PS 超过 60 字被拦", rc == 1, f"退出码 {rc}")

    # 8. 退出轮（无卡）：明细为空、只写说明段 → 放行
    _prepare([], outcome="exit")
    rc = _run("这篇没有建卡：对象都只有一两句提及，已按退出留痕关账。")
    check("退出轮只写说明段即放行", rc == 0, f"退出码 {rc}")

    # 8b. 两张卡同名 → 严格拦下（新建卡不得与任何卡逐字同名）
    _prepare(["MjY0MTIzNTAw", "MjY0MTIzNTYw"])
    same_name = (
        "建了 2 张卡。\n\n"
        "新建：\n\n"
        "- 蓝图（Blueprints）：甲卡的读法。MjY0MTIzNTAw，#产业/游戏，实测 444 字\n"
        "- 蓝图（Blueprints）：乙卡的读法。MjY0MTIzNTYw，#产业/游戏，实测 320 字"
    )
    rc = _run(same_name)
    check("两张卡同名严格拦下", rc == 1, f"退出码 {rc}")

    # 9. 混合轮：2 新建 + 1 更新，分两段写 → 放行
    mixed_ids = ["MjY0MTIzNTAw", "MjY0MTIzNTMw", "MjY0MTIzNTQw"]
    _prepare(mixed_ids, updated=["MjY0MTIzNTQw"])
    mixed = (
        "新建 2 张，更新 1 张。\n\n"
        "新建：\n\n"
        "- 蓝图（Blueprints）：引擎里搭逻辑的节点图。MjY0MTIzNTAw，#产业/游戏，实测 444 字\n"
        "- Verse：新语言，记它的类型系统。"
        "MjY0MTIzNTMw，#科技/编程语言 #产业/游戏，实测 479 字\n\n"
        "更新：\n\n"
        "- 场景图：补了新的渲染管线，删掉旧的两行。MjY0MTIzNTQw，#产业/游戏，实测 512 字"
    )
    rc = _run(mixed)
    check("新建与更新分段写时放行", rc == 0, f"退出码 {rc}")

    # 9.0 旧开头句把更新并进总卡数 → 必须拦（文档模板不得再写回这种句式）
    rc = _run(mixed.replace("新建 2 张，更新 1 张。", "建了 3 张卡，更新 1 张。"))
    check("混合轮把更新并进「建了 N 张」被拦", rc == 1, f"退出码 {rc}")
    skill_text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    check("SKILL 报告样板使用新建/更新分写",
          "新建 3 张，更新 1 张。" in skill_text
          and "建了 N 张卡，更新 M 张。" not in skill_text,
          "SKILL.md 开头句仍与 report_check 相反")

    # 9a2. 组标题前漏空行：`更新：` 紧贴在上一条明细下面 → 必须拦
    #      （实际发出去的报告就是这样，读者会把更新卡看成新建卡的下级）
    rc = _run(mixed.replace("字\n\n更新：", "字\n更新："))
    check("组标题前缺空行被拦", rc == 1, f"退出码 {rc}")

    # 9b. 混合轮都并进开头句、不分段 → 必须拦
    rc = _run(mixed.replace("新建：\n\n", "").replace("更新：\n\n", ""))
    check("混合轮不分段被拦", rc == 1, f"退出码 {rc}")

    # 9c. 更新卡写进「新建」段 → 必须拦（等于把改动说成新建）
    upd_line = next(ln for ln in mixed.split("\n") if ln.startswith("- 场景图"))
    misplaced = mixed.replace(upd_line + "\n", "")
    misplaced = misplaced.replace(
        "- Verse：新语言，记它的类型系统。",
        "- Verse：新语言，记它的类型系统。\n" + upd_line)
    rc = _run(misplaced)
    check("更新卡写进新建段被拦", rc == 1, f"退出码 {rc}")

    # 9c2. 一句话写在「更新」段、明细行却留在「新建」段 → 必须拦
    #      段落层面名字与条数都对得上，只有按段读卡才露馅——真实发过的形态
    lines = mixed.split("\n")
    detail_line = next(ln for ln in lines if ln.startswith("- 场景图"))
    lines = [ln for ln in lines if not ln.startswith("- 场景图")]
    idx_update = lines.index("更新：")
    lines.insert(idx_update, detail_line)
    rc = _run("\n".join(lines))
    check("更新卡整行抄进新建段被拦", rc == 1, f"退出码 {rc}")

    # 9d. 只有更新的一轮写了空「新建」段 → 必须拦
    _prepare(["MjY0MTIzNTQw"], updated=["MjY0MTIzNTQw"])
    empty_new = (
        "更新 1 张卡。\n\n"
        "新建：\n\n"
        "更新：\n\n"
        "- 场景图：补了新的渲染管线，删掉旧的两行。"
        "MjY0MTIzNTQw，#产业/游戏，实测 512 字"
    )
    rc = _run(empty_new)
    check("空的新建段被拦", rc == 1, f"退出码 {rc}")

    # 9e. 只有更新、只写「更新」段 → 放行
    rc = _run(empty_new.replace("新建：\n\n", ""))
    check("只更新时只写更新段即放行", rc == 0, f"退出码 {rc}")

    # 10. 校验通过后落一份定稿：内容与校验文本逐字相同，供末条回复照抄
    _prepare(list(CARDS)[:2])
    emit = Path(tempfile.mkdtemp(prefix="rc_emit_")) / "send.txt"
    rc = _run_emit(good, emit)
    same = rc == 0 and emit.exists() and emit.read_text(encoding="utf-8").strip() == good
    check("--emit 落定稿且与校验文本逐字一致", same, f"退出码 {rc}")

    # 10b. 省掉冒号（写成「享界是……」）→ 必须拦：这正是发出文本被改写后的形态
    rc = _run(good.replace("- 蓝图（Blueprints）：", "- 蓝图（Blueprints）是"))
    check("省掉概念名后的冒号被拦", rc == 1, f"退出码 {rc}")

    # 10d. 待发文本与定稿不一致 → 退出码 3，并逐行点出差异（H30 的机械落点）
    reply = Path(tempfile.mkdtemp(prefix="rc_reply_")) / "reply.txt"
    _prepare(list(CARDS)[:2])
    rc = _run_emit(good, emit)
    _rewritten = good.replace("：", "是", 1)
    reply.write_text(_rewritten, encoding="utf-8")
    import report_check as _rcmod
    rc3 = _rcmod.main(["--text", good, "--url", URL, "--reply-file", str(reply)])
    check("待发文本被改写 → 退出码 3", rc3 == 3, f"退出码 {rc3}")

    # 10e. 逐字相同 → 放行
    reply.write_text(good, encoding="utf-8")
    rc0 = _rcmod.main(["--text", good, "--url", URL, "--reply-file", str(reply)])
    check("待发文本与定稿逐字一致 → 放行", rc0 == 0, f"退出码 {rc0}")

    # 10c. 校验不通过时不落定稿：定稿只在全过之后生成
    emit2 = Path(tempfile.mkdtemp(prefix="rc_emit_")) / "send.txt"
    rc = _run_emit(good.replace("实测 444 字", "实测 445 字"), emit2)
    check("校验不过时不留定稿", rc == 1 and not emit2.exists(), f"退出码 {rc}")

    # 11. 本地预检：不读账本/云端，提前拦住句长、PS 与格式问题
    import report_check as _rcpre
    _pre = ("建了 1 张卡。\n\n新建：\n\n"
            "- 蓝图（Blueprints）：引擎里搭逻辑的节点图。"
            "MjY0MTIzNTAw，#产业/游戏，实测 444 字\n\nPS：值得留意的是边界。")
    rc = _rcpre.main(["--preflight", "--text", _pre])
    check("预检：格式与字数合规放行", rc == 0, f"退出码 {rc}")
    rc = _rcpre.main(["--preflight", "--text", _pre.replace(
        "引擎里搭逻辑的节点图。", "这" * 41)])
    check("预检：单卡一句话超 40 字被拦", rc == 1, f"退出码 {rc}")
    rc = _rcpre.main(["--preflight", "--text", _pre + "\n\nPS：" + "这" * 60])
    check("预检：PS 超 60 字被拦", rc == 1, f"退出码 {rc}")

    # 12. 报告骨架：按账本 id + 云端元数据自动生成，占位未补不得过预检
    _prepare(mixed_ids, updated=["MjY0MTIzNTQw"])
    skel_path = Path(tempfile.mkdtemp(prefix="rc_skel_")) / "report.txt"
    rc = _rcpre.main(["--skeleton", "--url", URL, "--out", str(skel_path)])
    skel = skel_path.read_text(encoding="utf-8") if skel_path.exists() else ""
    check("--skeleton 生成报告骨架",
          rc == 0 and "新建 2 张，更新 1 张。" in skel
          and "MjY0MTIzNTAw，#产业/游戏，实测 444 字" in skel
          and "MjY0MTIzNTMw，#科技/编程语言 #产业/游戏，实测 479 字" in skel
          and "MjY0MTIzNTQw，#产业/游戏，实测 512 字" in skel
          and "更新：\n\n- 场景图：" in skel, skel[:500])
    rc = _rcpre.main(["--preflight", "--text", skel])
    check("骨架占位文本不能原样过预检", rc == 1, f"退出码 {rc}")
    filled = skel.replace("待补一句话", "引擎里搭逻辑的节点图，记它的边界").replace(
        "待补一句评价", "值得留意的是边界")
    rc = _rcpre.main(["--preflight", "--text", filled])
    check("补全骨架后预检通过", rc == 0, f"退出码 {rc}")
    rc = _run(filled)
    check("补全骨架后正式校验通过", rc == 0, f"退出码 {rc}")

    # 13. 骨架落盘后的下一步命令、stdout 模式与失败分支
    nested = Path(tempfile.mkdtemp(prefix="rc_skel2_")) / "sub" / "report.txt"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = _rcpre.main(["--skeleton", "--url", URL, "--out", str(nested)])
    msg = buf.getvalue()
    check("骨架输出目录自动创建并给出两条下一步命令",
          rc == 0 and nested.exists()
          and f"python scripts/report_check.py --report {nested} --preflight" in msg
          and f"python scripts/report_check.py --url {URL} --report {nested} "
              "--emit _tmp/report_<slug>.send.txt" in msg, msg[:600])

    import shlex
    spaced = Path(tempfile.mkdtemp(prefix="rc space_")) / "报 告 目 录" / "report final.txt"
    buf_sp = io.StringIO()
    with contextlib.redirect_stdout(buf_sp):
        rc = _rcpre.main(["--skeleton", "--url", URL, "--out", str(spaced)])
    msg_sp = buf_sp.getvalue()
    q_spaced = shlex.quote(str(spaced))
    check("含空格路径的下一步命令按 shell 规则引用",
          rc == 0 and spaced.exists()
          and f"--report {q_spaced} --preflight" in msg_sp
          and f"--report {q_spaced} --emit" in msg_sp
          and f"--report {spaced} --preflight" not in msg_sp, msg_sp[:600])

    buf2, err2 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf2), contextlib.redirect_stderr(err2):
        rc = _rcpre.main(["--skeleton", "--url", URL])
    check("骨架省略 --out 打到 stdout 并在 stderr 提示落盘",
          rc == 0 and "新建 2 张，更新 1 张。" in buf2.getvalue()
          and "--out" in err2.getvalue() and "--report" in err2.getvalue(),
          (buf2.getvalue()[:120], err2.getvalue()))

    buf3, err3 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf3), contextlib.redirect_stderr(err3):
        rc = _rcpre.main(["--skeleton"])
    check("骨架缺 --url 被拦", rc == 1 and "缺 --url" in err3.getvalue(), err3.getvalue())

    buf4, err4 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf4), contextlib.redirect_stderr(err4):
        rc = _rcpre.main(["--skeleton", "--url", "https://example.com/unknown"])
    check("骨架遇到未入账 URL 被拦",
          rc == 1 and "账本里没有这条素材" in err4.getvalue(), err4.getvalue())

    unclosed_dir = tempfile.mkdtemp(prefix="rc_skel3_")
    unclosed = Path(unclosed_dir) / "rounds.json"
    unclosed.write_text(json.dumps({
        "rounds": [{
            "url": URL, "article": "", "opened_at": "t", "closed_at": "",
            "outcome": "published", "detail": "MjY0MTIzNTAw", "updated": "",
        }]
    }, ensure_ascii=False), encoding="utf-8")
    os.environ["FLOMO_ROUND_LEDGER"] = str(unclosed)
    buf5, err5 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf5), contextlib.redirect_stderr(err5):
        rc = _rcpre.main(["--skeleton", "--url", URL])
    check("骨架遇到未关账被拦", rc == 1 and "还没关账" in err5.getvalue(), err5.getvalue())

    _prepare(["MjY0MTIzNTAw"], outcome="skipped")
    buf6, err6 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf6), contextlib.redirect_stderr(err6):
        rc = _rcpre.main(["--skeleton", "--url", URL])
    check("骨架遇到无已建卡轮次被拦",
          rc == 1 and "没有已建卡" in err6.getvalue(), err6.getvalue())

    import verify_card
    orig_fetch, orig_many = verify_card.fetch, verify_card.fetch_many

    def _skeleton_with(make_memo):
        _prepare(["MjY0MTIzNTAw"])
        verify_card.fetch_many = lambda memo_ids, client=None: {
            mid: make_memo(mid) for mid in memo_ids}
        verify_card.fetch = lambda memo_id, client=None: make_memo(memo_id)
        out_s, err_s = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out_s), contextlib.redirect_stderr(err_s):
                code = _rcpre.main(["--skeleton", "--url", URL])
        finally:
            verify_card.fetch, verify_card.fetch_many = orig_fetch, orig_many
        return code, err_s.getvalue()

    code, err = _skeleton_with(
        lambda mid: (_ for _ in ()).throw(RuntimeError("远端超时")))
    check("骨架云端回读失败时报具体 id",
          code == 1 and "回读失败" in err and "远端超时" in err, err)

    code, err = _skeleton_with(
        lambda mid: {"id": mid, "content": "#产业/游戏<br>\n<br>\n正文\n",
                     "word_count": 10})
    check("骨架缺概念名行时报错", code == 1 and "概念名行" in err, err)

    code, err = _skeleton_with(
        lambda mid: {"id": mid, "content": "正文<br>\n蓝图<br>\n",
                     "word_count": 10})
    check("骨架缺标签时报错", code == 1 and "没有标签" in err, err)

    code, err = _skeleton_with(
        lambda mid: {"id": mid, "content": "#产业/游戏<br>\n蓝图<br>\n正文\n",
                     "word_count": None})
    check("骨架缺实测字数时报错", code == 1 and "未给实测字数" in err, err)

    # 14. --report 文件入口：预检与正式校验均直接读文件
    _prepare(list(CARDS)[:2])
    report_dir = Path(tempfile.mkdtemp(prefix="rc_report_"))
    good_file = report_dir / "report.txt"
    good_file.write_text(good, encoding="utf-8")
    bad_file = report_dir / "bad.txt"
    bad_file.write_text("建了 2 张卡。\n\nPS：待补一句评价。", encoding="utf-8")
    out_s, err_s = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out_s), contextlib.redirect_stderr(err_s):
        rc = _rcpre.main(["--report", str(good_file), "--preflight"])
    check("--report 文件预检通过", rc == 0, (rc, err_s.getvalue()))
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        rc = _rcpre.main(["--report", str(bad_file), "--preflight"])
    check("--report 文件预检能拦住占位文本", rc == 1, rc)
    out_s, err_s = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out_s), contextlib.redirect_stderr(err_s):
        rc = _rcpre.main(["--report", str(good_file), "--url", URL])
    check("--report 文件正式校验通过", rc == 0, (rc, err_s.getvalue()))
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        rc = _rcpre.main(["--report", str(bad_file), "--url", URL])
    check("--report 文件正式校验拦半句报告", rc == 1, rc)

    buf7, err7 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf7), contextlib.redirect_stderr(err7):
        rc = _rcpre.main(["--url", URL])
    check("既无 --report 也无 --text 被拦", rc == 1 and "缺 --report 或 --text" in err7.getvalue(),
          err7.getvalue())

    buf8, err8 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf8), contextlib.redirect_stderr(err8):
        rc = _rcpre.main(["--text", good])
    check("正式校验缺 --url 被拦", rc == 1 and "缺 --url" in err8.getvalue(),
          err8.getvalue())

    os.environ["FLOMO_ROUND_LEDGER"] = str(unclosed)
    buf9, err9 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf9), contextlib.redirect_stderr(err9):
        rc = _rcpre.main(["--text", good, "--url", URL])
    check("正式校验遇到未关账被拦", rc == 1 and "还没关账" in err9.getvalue(),
          err9.getvalue())

    # 15. 参数互斥/依赖校验与文件读写失败兜底
    def _capture(argv):
        o, e = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
            c = _rcpre.main(argv)
        return c, o.getvalue(), e.getvalue()

    _prepare(list(CARDS)[:2])
    c, _o, e = _capture(["--report", str(good_file), "--text", good])
    check("--report 与 --text 同给被拦",
          c == 1 and "只能给一个" in e, (c, e))
    c, _o, e = _capture(["--out", str(report_dir / "x.txt")])
    check("--out 脱离 --skeleton 被拦",
          c == 1 and "--skeleton" in e, (c, e))
    c, _o, e = _capture(["--skeleton", "--url", URL, "--preflight"])
    check("--skeleton 与 --preflight 同用被拦",
          c == 1 and "--skeleton 不能与" in e and "--preflight" in e, (c, e))
    c, _o, e = _capture(["--skeleton", "--url", URL, "--emit", str(report_dir / "e.txt")])
    check("--skeleton 与 --emit 同用被拦",
          c == 1 and "--skeleton 不能与" in e and "--emit" in e, (c, e))
    c, _o, e = _capture(["--preflight", "--text", good, "--emit", str(report_dir / "e.txt")])
    check("--preflight 与 --emit 同用被拦",
          c == 1 and "--emit" in e and "--preflight" in e, (c, e))
    c, _o, e = _capture(["--preflight", "--text", good,
                         "--reply-file", str(report_dir / "reply.txt")])
    check("--preflight 与 --reply-file 同用被拦",
          c == 1 and "--reply-file" in e and "--preflight" in e, (c, e))

    missing_report = report_dir / "missing.txt"
    c, _o, e = _capture(["--report", str(missing_report)])
    check("--report 文件不存在时给明确错误而非 traceback",
          c == 1 and "读不到报告文件" in e and "Traceback" not in e, (c, e))
    c, _o, e = _capture(["--preflight", "--report", str(report_dir)])
    check("--report 指向目录时预检给明确错误",
          c == 1 and "[报告预检] 读不到报告文件" in e, (c, e))
    non_utf8 = report_dir / "gbk.txt"
    non_utf8.write_bytes(b"\xff\xfe\x00")
    c, _o, e = _capture(["--report", str(non_utf8)])
    check("--report 非 UTF-8 文件时给明确错误",
          c == 1 and "读不到报告文件" in e and "Traceback" not in e, (c, e))

    blocker = report_dir / "blocker"
    blocker.write_text("x", encoding="utf-8")
    c, _o, e = _capture(["--skeleton", "--url", URL,
                         "--out", str(blocker / "report.txt")])
    check("--skeleton --out 写入失败时给明确错误",
          c == 1 and "写入失败" in e and "Traceback" not in e, (c, e))
    c, _o, e = _capture(["--text", good, "--url", URL,
                         "--reply-file", str(report_dir / "missing_reply.txt")])
    check("--reply-file 不存在时给明确错误",
          c == 1 and "读不到待发回复文件" in e and "Traceback" not in e, (c, e))
    c, _o, e = _capture(["--text", good, "--url", URL,
                         "--emit", str(blocker / "final.txt")])
    check("--emit 写入失败时给明确错误",
          c == 1 and "写入定稿失败" in e and "Traceback" not in e, (c, e))

    emit_dir = Path(tempfile.mkdtemp(prefix="rc_atomic_"))
    emit_target = emit_dir / "final.txt"
    emit_target.write_text("旧的定稿\n", encoding="utf-8")
    real_replace = _rcpre.CLI.os.replace

    def _boom_replace(_src, _dst):
        raise OSError("disk full")

    _rcpre.CLI.os.replace = _boom_replace
    try:
        c, _o, e = _capture(["--text", good, "--url", URL, "--emit", str(emit_target)])
        leftovers = [x.name for x in emit_dir.iterdir() if x.name.endswith(".tmp")]
        check("--emit 替换失败时保留旧定稿且清理临时文件",
              c == 1 and "写入定稿失败" in e
              and emit_target.read_text(encoding="utf-8") == "旧的定稿\n"
              and not leftovers, (c, e, leftovers))
    finally:
        _rcpre.CLI.os.replace = real_replace

    print(f"\n{sum(RESULTS)}/{len(RESULTS)} 通过")
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
