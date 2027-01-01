#!/usr/bin/env python3
"""exit_confirm.py 回归用例（离线，不联网）。

exit_confirm 是「不建卡也必须留痕」的唯一机械闸门：对象清单、搜索记录、
查重输出、退出理由四项缺一即拦。本文件钉住它的每一条拦截与放行分支——
这些判据只能靠假数据构造，故全部走临时文件，不碰真实 _tmp 与 .sop_gate。
退出码 0 = 全部通过。
"""

COVERS = ("exit_confirm",)

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "exit_confirm.py"

RESULTS = []

# 关账入口带加载闸门：用例要跑的是「校验逻辑」而不是「有没有读细则」，故造一份
# 等价的技能目录（SKILL.md 原样复制 + 按它的 sha256 写凭证），闸门因此如实放行。
SKILL_ROOT = Path(tempfile.mkdtemp(prefix="exit-confirm-skill-"))
import hashlib
import shutil

shutil.copyfile(ROOT / "SKILL.md", SKILL_ROOT / "SKILL.md")
(SKILL_ROOT / ".workbuddy").mkdir(exist_ok=True)
_SHA = hashlib.sha256((SKILL_ROOT / "SKILL.md").read_bytes()).hexdigest()
(SKILL_ROOT / ".workbuddy" / "skill_load.json").write_text(
    json.dumps({"ts": int(__import__("time").time()), "sha256": _SHA, "line": 10,
                "quote_len": 12, "doc": str(SKILL_ROOT / "SKILL.md")}),
    encoding="utf-8")


def check(label, ok, detail=""):
    RESULTS.append(ok)
    line = f"{'PASS' if ok else 'FAIL'}  {label}"
    if not ok and detail:
        line += f"\n      {detail}"
    print(line)


def _decode(raw):
    """子进程输出按 utf-8 → gbk 依次试解。

    不能直接用 subprocess 的 text=True：它按**父进程 locale** 解码，而子进程写
    管道时用的是 PYTHONIOENCODING（没设才回落到 locale）。两者不一致时——例如
    环境里设了 PYTHONIOENCODING=utf-8，而本机 locale 是 GBK——读线程抛
    UnicodeDecodeError，stdout/stderr 变成 None，断言随即炸成
    「argument of type 'NoneType' is not a container」，与真正的原因无关。
    实测：不设该变量通过，设了必红；CI 是 UTF-8 locale，所以一直没暴露。
    """
    if not raw:
        return ""
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def run(args, **extra):
    env = {**os.environ, "FLOMO_ROUND_LEDGER": str(LEDGER),
           "FLOMO_SKILL_ROOT": str(SKILL_ROOT),
           "FLOMO_RECEIPT_PATH": str(RECEIPTS),
           "FLOMO_POSTCHECK_DIR": str(POSTCHECK), **extra}
    p = subprocess.run([sys.executable, str(SCRIPT), "--skip-fetch", *args],
                       cwd=ROOT, capture_output=True, timeout=60, env=env)
    return p.returncode, _decode(p.stdout), _decode(p.stderr)


def good_search(tmp):
    f = tmp / "search.json"
    f.write_text(json.dumps({
        "searched": True,
        "terms": [{"term": "某对象", "query": "某对象 定义",
                   "conclusion": "查无此概念", "search_url": "https://example.com/a",
                   "title": "某对象百科", "snippet": "某对象是...",
                   "in_body": []}]}, ensure_ascii=False), encoding="utf-8")
    return str(f)


def good_dedup(tmp):
    f = tmp / "dedup.txt"
    f.write_text("── 关键词 1/1：某对象 → 0 条\n", encoding="utf-8")
    return str(f)


REASON = "对象清单已逐个审视，均为纯事件或查无此概念，不建卡"

tmp = Path(tempfile.mkdtemp(prefix="exit_confirm_"))
LEDGER = tmp / "rounds.json"
# 检索回执：用例里的 search_url 都在 example.com，先记一条回执，否则关账闸门会
# 以「地址不在回执里」拦下——那是新加的判据，与本文要测的四项齐备无关。
RECEIPTS = tmp / "receipts.json"
RECEIPTS.write_text(json.dumps({"receipts": [{
    "ts": int(__import__("time").time()), "query": "某对象 定义", "engine": "test",
    "source": "test", "results": [{"title": "某对象百科",
                                   "url": "https://example.com/a", "snippet": "某对象是..."}]}]},
    ensure_ascii=False), encoding="utf-8")
URL = "https://example.com/article"
# 复盘凭证：本节测的是四项齐备与 id 对账，复盘闸门另有用例；先给两条会走到
# 关账的 id 记上凭证，别让新加的判据在别的用例上假红。
POSTCHECK = tmp / "postcheck"
POSTCHECK.mkdir(exist_ok=True)
for _mid in ("MjY0MDk0NDkw", "MjY0MDk0NTEy"):
    (POSTCHECK / f"{_mid}.json").write_text(
        json.dumps({"id": _mid, "kind": "dedup-id", "ts": int(__import__("time").time())}),
        encoding="utf-8")
try:
    # ① 四个必填参数一个都不能省
    rc, out, err = run([])
    msg = err + out
    # 工作树脏时版本闸门先拦（退出 8），参数校验还没轮到；两条路径都算「拒绝执行」，
    # 否则这条用例在本地产物未提交时天天红，逼人去为了跑测试而提交半成品。
    check("不带任何参数：拒绝执行", rc != 0 and ("--objects" in msg or "版本未确认" in msg),
          f"rc={rc}, err={err[:160]!r}")
    for miss in ("--objects", "--search-log", "--dedup-log", "--reason"):
        args = {"--objects": "某对象", "--search-log": good_search(tmp),
                "--dedup-log": good_dedup(tmp), "--reason": REASON}
        args.pop(miss)
        rc, out, err = run([x for kv in args.items() for x in kv])
        check(f"缺 {miss}：拒绝执行", rc != 0 and miss in (err + out),
              f"rc={rc}, err={err[:160]!r}")

    base = ["--search-log", good_search(tmp), "--dedup-log", good_dedup(tmp),
            "--reason", REASON]

    # ② 对象清单为空 → 拦
    rc, out, err = run(["--url", URL, "--objects", " , , ", *base])
    check("空对象清单被拦", rc == 1 and "对象清单为空" in err, f"rc={rc}, err={err[:160]!r}")

    # ③ 搜索记录的四条判据
    bad = tmp / "not_searched.json"
    bad.write_text(json.dumps({"searched": False,
                               "terms": [{"term": "x", "search_url": "u"}]}),
                   encoding="utf-8")
    rc, out, err = run(["--url", URL, "--objects", "某对象", "--search-log", str(bad),
                       "--dedup-log", good_dedup(tmp), "--reason", REASON])
    check("searched 不为 true 被拦", rc == 1 and "searched" in err, f"rc={rc}, err={err[:160]!r}")

    empty_terms = tmp / "empty_terms.json"
    empty_terms.write_text(json.dumps({"searched": True, "terms": []}), encoding="utf-8")
    rc, out, err = run(["--url", URL, "--objects", "某对象", "--search-log", str(empty_terms),
                       "--dedup-log", good_dedup(tmp), "--reason", REASON])
    check("terms 为空被拦", rc == 1 and "terms 为空" in err, f"rc={rc}, err={err[:160]!r}")

    no_url = tmp / "no_url.json"
    no_url.write_text(json.dumps({"searched": True,
                                  "terms": [{"term": "某对象", "query": "q",
                                             "conclusion": "无"}]},
                                 ensure_ascii=False), encoding="utf-8")
    rc, out, err = run(["--url", URL, "--objects", "某对象", "--search-log", str(no_url),
                       "--dedup-log", good_dedup(tmp), "--reason", REASON])
    check("缺 search_url 被拦", rc == 1 and "search_url" in err, f"rc={rc}, err={err[:160]!r}")

    broken = tmp / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    rc, out, err = run(["--url", URL, "--objects", "某对象", "--search-log", str(broken),
                       "--dedup-log", good_dedup(tmp), "--reason", REASON])
    check("搜索记录解析失败被拦", rc == 1 and "解析失败" in err, f"rc={rc}, err={err[:160]!r}")

    rc, out, err = run(["--url", URL, "--objects", "某对象", "--search-log", str(tmp / "none.json"),
                       "--dedup-log", good_dedup(tmp), "--reason", REASON])
    check("搜索记录文件不存在被拦", rc == 1 and "不存在" in err, f"rc={rc}, err={err[:160]!r}")

    # ④ 查重输出：必须真的跑过 dedup
    fake = tmp / "fake_dedup.txt"
    fake.write_text("随便一段与查重无关的文字\n", encoding="utf-8")
    rc, out, err = run(["--url", URL, "--objects", "某对象", "--search-log", good_search(tmp),
                       "--dedup-log", str(fake), "--reason", REASON])
    check("查重输出无「关键词」段被拦", rc == 1 and "关键词" in err, f"rc={rc}, err={err[:160]!r}")

    rc, out, err = run(["--url", URL, "--objects", "某对象", "--search-log", good_search(tmp),
                       "--dedup-log", str(tmp / "none.txt"), "--reason", REASON])
    check("查重记录文件不存在被拦", rc == 1 and "dedup记录不存在" in err,
          f"rc={rc}, err={err[:160]!r}")

    # ⑤ 理由太短 → 拦
    rc, out, err = run(["--url", URL, "--objects", "某对象", "--search-log", good_search(tmp),
                       "--dedup-log", good_dedup(tmp), "--reason", "不建卡"])
    check("退出理由太短被拦", rc == 1 and "太短" in err, f"rc={rc}, err={err[:160]!r}")

    # ⑥ 四项齐备 → 放行，并回显对象数
    rc, out, err = run(["--url", URL, "--objects", "对象甲, 对象乙 ,对象丙", "--search-log", good_search(tmp),
                       "--dedup-log", good_dedup(tmp), "--reason", REASON])
    check("四项齐备：放行", rc == 0 and "退出留痕" in out, f"rc={rc}, out={out[:160]!r}")
    check("放行时按去空白后的对象计数", "3个对象" in out, f"out={out[:160]!r}")

    # ⑦ 拦截时把正确流程一并打出来（口头退出要能被机器驳回）
    rc, out, err = run(["--url", URL, "--objects", "某对象", "--search-log", good_search(tmp),
                       "--dedup-log", good_dedup(tmp), "--reason", "不建卡"])
    check("拦截文案附正确流程指引", "fetch_article" in err, f"err={err[:200]!r}")

    # ⑧ 术语与页面用词不一致时，报错要能指出页面上该取哪个词
    #    （此前只报「疑似编造」，术语是自己组织的语言时指不到改正方向）
    import importlib.util
    _spec = importlib.util.spec_from_file_location("_ec", SCRIPT)
    _ec = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_ec)

    _page = ("IT之家 10 月 31 日消息，开着电动汽车到公共快充站补电，却发现充电位都被"
             " Waymo 的无人驾驶出租车给占了。Waymo 拥有专门的车辆维护和充电基地，"
             "然而部分无人驾驶出租车仍会使用公共快充站。")
    _near = _ec._nearby_runs(_page, "Waymo 车辆占用公共充电桩")
    check("术语与页面用词不一致时给出可改的候选词", _near and "公共快充站" in _near[0],
          f"near={_near}")
    check("候选词不含术语本身已命中的整段", "车辆占用公共充电桩" not in _near,
          f"near={_near}")
    check("无字符重合时返回空建议", _ec._nearby_runs(_page, "完全不相关的词") == [],
          f"near={_ec._nearby_runs(_page, '完全不相关的词')}")
    check("候选词数量受限", len(_ec._nearby_runs(_page, "Waymo 充电桩 无人驾驶出租车")) <= 3)

    # ⑨ 关账：--url 必填，退出与建卡两条路都能关账
    rc, out, err = run(["--objects", "某对象"])
    check("缺 --url：拒绝执行", rc != 0 and "--url" in (err + out), f"rc={rc}, err={err[:160]!r}")

    import importlib.util as _iu
    _ls = _iu.spec_from_file_location("_ledger", ROOT / "scripts" / "round_ledger.py")
    _lm = _iu.module_from_spec(_ls)
    _ls.loader.exec_module(_lm)
    os.environ["FLOMO_ROUND_LEDGER"] = str(LEDGER)
    _lm.open_round(URL, "/tmp/x.txt")
    open_rc, open_out, open_err = run(["--url", URL, "--objects", "对象甲",
                                       "--search-log", good_search(tmp),
                                       "--dedup-log", good_dedup(tmp), "--reason", REASON])
    check("退出留痕后账上不再挂着该素材", open_rc == 0 and not _lm.pending(),
          f"rc={open_rc}, pending={_lm.pending()}")

    _lm.open_round(URL, "/tmp/x.txt")
    pub_rc, pub_out, pub_err = run(["--url", URL, "--published", "MjY0MDk0NDkw,MjY0MDk0NTEy"])
    check("建卡关账缺 --objects 被拦（对象清单不许跳过）",
          pub_rc == 1 and "--objects" in pub_err,
          f"rc={pub_rc}, err={pub_err[:160]!r}")
    help_rc, help_out, _help_err = run(["--help"])
    check("--objects 帮助标明所有模式必填",
          help_rc == 0 and "所有模式必填" in help_out, help_out[:200])
    pub_rc, pub_out, pub_err = run(["--url", URL, "--objects", "对象甲,对象乙",
                                   "--published", "MjY0MDk0NDkw,MjY0MDk0NTEy",
                                   "--bodies", "none"])
    check("建卡关账：带 --published 直接关闭",
          pub_rc == 0 and "建卡 2 张" in pub_out and not _lm.pending(),
          f"rc={pub_rc}, out={pub_out[:160]!r}, err={pub_err[:160]!r}")
    bad_rc, _, bad_err = run(["--url", URL, "--objects", "对象甲",
                              "--published", "not-an-id!", "--bodies", "none"])
    check("--published 里不像 id 的值被拦", bad_rc == 1 and "不像" in bad_err,
          f"rc={bad_rc}, err={bad_err[:160]!r}")

    # --updated 是「哪几张是更新」的唯一来源：报告闸门据此判「新建」「更新」
    # 两段写得对不对。写漏一张会把新建卡判成更新卡，两边看着都对，只有对账时
    # 才炸——所以这一项必须落进账本，不能只在命令行里过一下。
    _lm.open_round(URL, "/tmp/x.txt")
    stray_rc, _, stray_err = run(["--url", URL, "--objects", "对象甲",
                                 "--published", "MjY0MDk0NDkw,MjY0MDk0NTEy",
                                 "--updated", "MjYwMDAwMDAw", "--bodies", "none"])
    check("--updated 里的 id 不在 --published 中被拦",
          stray_rc == 1 and "不在 --published" in stray_err,
          f"rc={stray_rc}, err={stray_err[:160]!r}")

    _lm.open_round(URL, "/tmp/x.txt")
    up_rc, up_out, up_err = run(["--url", URL, "--objects", "对象甲",
                                "--published", "MjY0MDk0NDkw,MjY0MDk0NTEy",
                                "--updated", "MjY0MDk0NTEy", "--bodies", "none"])
    rows = json.loads(LEDGER.read_text(encoding="utf-8"))["rounds"]
    last = [r for r in rows if r.get("url") == URL and r.get("closed_at")][-1]
    check("--updated 落进账本且报出新建/更新拆分",
          up_rc == 0 and last.get("updated") == "MjY0MDk0NTEy"
          and "新建 1 / 更新 1" in up_out,
          f"rc={up_rc}, updated={last.get('updated')!r}, out={up_out[:160]!r}, "
          f"err={up_err[:160]!r}")

    # H39：本轮新建的卡十分钟内又改写，仍按新建记——人手把 id 写进 --updated
    # 时账本要剔除它，不写也不许判「更新漏报」。判据是建卡时间戳。
    _lm.open_round(URL, "/tmp/x.txt")
    _lm.record_create("MjY0MDk0NTEy")
    _lm.record_update("MjY0MDk0NTEy")
    new_rc, new_out, new_err = run(["--url", URL, "--objects", "对象甲",
                                   "--published", "MjY0MDk0NDkw,MjY0MDk0NTEy",
                                   "--updated", "MjY0MDk0NTEy", "--bodies", "none"])
    _rows_new = json.loads(LEDGER.read_text(encoding="utf-8"))["rounds"]
    _last_new = [r for r in _rows_new if r.get("url") == URL and r.get("closed_at")][-1]
    check("十分钟内新建后更新：--updated 被剔除，账本记成新建",
          new_rc == 0 and _last_new.get("updated") == "" and "按新建计" in new_out,
          f"rc={new_rc}, updated={_last_new.get('updated')!r}, "
          f"out={new_out[:200]!r}, err={new_err[:200]!r}")

    _lm.open_round(URL, "/tmp/x.txt")
    _lm.record_create("MjY0MDk0NTEy")
    _lm.record_update("MjY0MDk0NTEy")
    new2_rc, new2_out, new2_err = run(["--url", URL, "--objects", "对象甲",
                                      "--published", "MjY0MDk0NDkw,MjY0MDk0NTEy",
                                      "--bodies", "none"])
    check("十分钟内新建后更新：漏写 --updated 也不拦",
          new2_rc == 0, f"rc={new2_rc}, err={new2_err[:200]!r}")

    # H39 反向：本轮真走覆盖更新、关账却漏写 --updated → 必须拦，否则更新卡会被
    # 写进报告的「新建」段。独立账本，避免这条拦截把主账本留在未结轮次上。
    forgot_dir = tmp / "forgot"
    forgot_dir.mkdir()
    forgot_ledger = forgot_dir / "rounds.json"
    _old_ledger_env = os.environ.get("FLOMO_ROUND_LEDGER")
    os.environ["FLOMO_ROUND_LEDGER"] = str(forgot_ledger)
    try:
        _lm.open_round(URL, "/tmp/x.txt")
        _lm.record_update("MjY0MDk0NDkw")
        forgot_rc, _, forgot_err = run(["--url", URL, "--objects", "对象甲",
                                        "--published", "MjY0MDk0NDkw,MjY0MDk0NTEy",
                                        "--bodies", "none"],
                                       FLOMO_ROUND_LEDGER=str(forgot_ledger))
    finally:
        if _old_ledger_env is None:
            os.environ.pop("FLOMO_ROUND_LEDGER", None)
        else:
            os.environ["FLOMO_ROUND_LEDGER"] = _old_ledger_env
    check("更新留痕但漏写 --updated 关账被拦",
          forgot_rc == 1 and "--updated" in forgot_err,
          f"rc={forgot_rc}, err={forgot_err[:200]!r}")

    # 关账素材账上没开过（直接粘贴或旧轮次被裁）→ 补录一条再关，不能无账可查。
    backfill_dir = tmp / "backfill"
    backfill_dir.mkdir()
    backfill_ledger = backfill_dir / "rounds.json"
    back_rc, back_out, back_err = run(
        ["--url", "https://example.com/unopened", "--objects", "对象甲",
         "--published", "MjY0MDk0NDkw,MjY0MDk0NTEy", "--bodies", "none"],
        FLOMO_ROUND_LEDGER=str(backfill_ledger))
    check("未开账素材建卡关账会补录并关闭",
          back_rc == 0 and "已补录一条并关闭" in back_out,
          f"rc={back_rc}, out={back_out[:200]!r}, err={back_err[:160]!r}")

    # 本体清点前，标题桩 JSON 损坏要报明确原因，不能落到「本体没有同名卡」。
    stub_dir = tmp / "stub"
    stub_dir.mkdir()
    stub_ledger = stub_dir / "rounds.json"
    os.environ["FLOMO_ROUND_LEDGER"] = str(stub_ledger)
    try:
        _lm.open_round(URL, "/tmp/x.txt")
        stub_rc, _, stub_err = run(["--url", URL, "--objects", "某条例",
                                    "--bodies", "某条例",
                                    "--published", "MjY0MDk0NDkw"],
                                   FLOMO_ROUND_LEDGER=str(stub_ledger),
                                   FLOMO_TITLE_STUB="{bad")
    finally:
        if _old_ledger_env is None:
            os.environ.pop("FLOMO_ROUND_LEDGER", None)
        else:
            os.environ["FLOMO_ROUND_LEDGER"] = _old_ledger_env
    check("标题桩 JSON 损坏被明确拦截",
          stub_rc == 1 and "不是合法 JSON" in stub_err,
          f"rc={stub_rc}, err={stub_err[:200]!r}")

    # 重复关账：同一素材没重新开账就再关一次，必须拒。旧实现账上没有未结轮次时
    # 会「补开一轮再关」，于是连跑三次也能三次成功、屏幕每行都写「已关闭」。
    _rows_before = len(json.loads(LEDGER.read_text(encoding="utf-8"))["rounds"])
    dup_rc, dup_out, dup_err = run(["--url", URL, "--objects", "对象甲",
                                    "--published", "MjY0MDk0NDkw,MjY0MDk0NTEy",
                                    "--bodies", "none"])
    _rows_after = len(json.loads(LEDGER.read_text(encoding="utf-8"))["rounds"])
    check("同一素材重复关账被拒（退出码 2）",
          dup_rc == 2 and "重复关账" in dup_err, f"rc={dup_rc}, err={dup_err[:160]!r}")
    check("重复关账不往账本里再补一条", _rows_after == _rows_before,
          f"{_rows_before} → {_rows_after}")

    # 本体清点（H6c）：只拆机制卡、把本体当背景，是最难自查的一种漏建。判据落在
    # 「--bodies 必填 + 每项须在 --published 里有同名卡」，故三条分支都要钉住。
    _lm.open_round(URL, "/tmp/x.txt")
    nb_rc, _, nb_err = run(["--url", URL, "--objects", "某条例",
                            "--published", "MjY0MDk0NDkw"])
    check("--bodies 留空被拦（空值正是漏建的形态）",
          nb_rc == 1 and "--bodies" in nb_err, f"rc={nb_rc}, err={nb_err[:160]!r}")
    _lm.open_round(URL, "/tmp/x.txt")
    ok_rc, ok_out, _ = run(["--url", URL, "--objects", "某机制", "--bodies", "none",
                            "--published", "MjY0MDk0NDkw"])
    check("显式写 --bodies none 放行", ok_rc == 0 and "建卡 1 张" in ok_out,
          f"rc={ok_rc}, out={ok_out[:160]!r}")
    for stub, want, label in (
        ({"MjY0MDk0NDkw": "某机制"}, 1, "本体只在机制卡里：拦"),
        ({"MjY0MDk0NDkw": "某条例"}, 0, "本体有同名卡：放行"),
    ):
        _lm.open_round(URL, "/tmp/x.txt")
        env_patch = {"FLOMO_TITLE_STUB": json.dumps(stub, ensure_ascii=False)}
        old = {k: os.environ.get(k) for k in env_patch}
        os.environ.update(env_patch)
        try:
            b_rc, b_out, b_err = run(["--url", URL, "--objects", "某条例",
                                      "--bodies", "某条例",
                                      "--published", "MjY0MDk0NDkw"])
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        check(f"本体清点：{label}", b_rc == want,
              f"rc={b_rc}, out={b_out[:160]!r}, err={b_err[:160]!r}")

    # 复盘（第 10 步）此前没有任何东西检查：publish 与 verify_card 都过、关账
    # 照常打印「已关闭」，漏跑复盘与跑完复盘外观完全相同。判据取 dedup.py --id
    # 落下的凭证，缺凭证即拦。
    _lm.open_round(URL, "/tmp/x.txt")
    nr_rc, _, nr_err = run(["--url", URL, "--objects", "对象甲",
                            "--published", "MjY0MDk0NDkw", "--bodies", "none"],
                           FLOMO_POSTCHECK_DIR=str(tmp / "empty_postcheck"))
    check("没跑复盘（无凭证）关账被拦", nr_rc == 1 and "复盘" in nr_err,
          f"rc={nr_rc}, err={nr_err[:200]!r}")

    # 跨轮待建清单：本轮未建完的对象用 --defer 记入，下一轮 --done 移除。
    _lm.clear_backlog()
    _lm.open_round(URL, "/tmp/x.txt")
    def_rc, def_out, def_err = run(["--url", URL, "--objects", "对象甲,待建乙",
                                    "--published", "MjY0MDk0NDkw", "--bodies", "none",
                                    "--defer", "待建乙"])
    _bl = _lm.peek_backlog()
    check("建卡关账 --defer 记入跨轮待建清单",
          def_rc == 0 and [x["name"] for x in _bl] == ["待建乙"]
          and "跨轮待建清单" in def_out,
          f"rc={def_rc}, backlog={_bl}, out={def_out[:200]!r}, err={def_err[:160]!r}")

    _lm.open_round(URL, "/tmp/x.txt")
    baddef_rc, _, baddef_err = run(["--url", URL, "--objects", "对象甲",
                                    "--published", "MjY0MDk0NDkw", "--bodies", "none",
                                    "--defer", "不在清单"])
    check("--defer 不在 --objects 里被拦",
          baddef_rc == 1 and "--defer" in baddef_err,
          f"rc={baddef_rc}, err={baddef_err[:160]!r}")

    _lm.open_round(URL, "/tmp/x.txt")
    done_rc, done_out, done_err = run(["--url", URL, "--objects", "待建乙",
                                       "--published", "MjY0MDk0NDkw", "--bodies", "none",
                                       "--done", "待建乙"])
    check("--done 从跨轮待建清单移除并提示",
          done_rc == 0 and _lm.peek_backlog() == []
          and "已从跨轮清单移除" in done_out,
          f"rc={done_rc}, backlog={_lm.peek_backlog()}, "
          f"out={done_out[:200]!r}, err={done_err[:160]!r}")

    print("---")
    print("全部通过" if all(RESULTS) else "存在失败用例")
    sys.exit(0 if all(RESULTS) else 1)
finally:
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
