#!/usr/bin/env python3
"""round_ledger.py 的离线回归用例。

账本只在两处被信：抓取时的拦截、关账时的清理。两条都靠真文件状态，
故全部在临时目录里跑，不碰真实 `.workbuddy/rounds.json`。
"""
COVERS = ("round_ledger",)

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("round_ledger", ROOT / "scripts" / "round_ledger.py")
RL = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(RL)

RESULTS = []


def check(label, ok, detail=""):
    RESULTS.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f"  <- {detail}"))


tmp = Path(tempfile.mkdtemp(prefix="round_ledger_"))
os.environ["FLOMO_ROUND_LEDGER"] = str(tmp / "rounds.json")

# ① 空账
check("初始无待关账", RL.pending() == [], RL.pending())

# ② 开账后可查，重复开同一条不叠加
RL.open_round("https://example.com/a", "/tmp/a.txt")
RL.open_round("https://example.com/a", "/tmp/a.txt")
check("同一链接重复开账只记一条", len(RL.pending()) == 1, RL.pending())
check("开账带正文路径", RL.pending()[0]["article"] == "/tmp/a.txt", RL.pending())

# ③ 关账：按 URL 精确关，不影响别的
RL.open_round("https://example.com/b", "/tmp/b.txt")
RL.close_round("https://example.com/a", "published", "id1,id2")
check("关账后只剩另一条", [r["url"] for r in RL.pending()] == ["https://example.com/b"],
      RL.pending())

# ④ 关不存在的账返回 None，不报错
check("关账不存在的 URL 返回 None", RL.close_round("https://example.com/x", "exit") is None)

# ⑤ 拦截文案点名未关链接
msg = RL.pending_block_message()
check("拦截文案含未关链接", "example.com/b" in msg, msg)
check("拦截文案含关账命令", "exit_confirm.py" in msg, msg)

# ⑥ 全部关掉后拦截文案为空
RL.close_round("https://example.com/b", "exit", "2 个对象")
check("全部关账后无拦截文案", RL.pending_block_message() == "", RL.pending_block_message())

# ⑦ 账本被倒序写入时，裁剪必须保留最新：旧实现直接切「最后 KEEP_CLOSED 条」，
#    行序一反就会把刚关账的那一轮切掉，report_check 随后报「账本里没有这条素材」。
_ledger = Path(os.environ["FLOMO_ROUND_LEDGER"])
_rows = [
    {"url": f"https://example.com/old{i}", "article": "",
     "opened_at": f"t{i:03d}",
     "closed_at": f"c{i:03d}",
     "outcome": "exit", "detail": ""}
    for i in range(RL.KEEP_CLOSED + 2)
]
_rows.reverse()  # 倒序：最新在最前
_ledger.write_text(json.dumps({"rounds": _rows}, ensure_ascii=False), encoding="utf-8")
RL.open_round("https://example.com/newest", "")
_kept = [r["url"] for r in RL._load(_ledger)["rounds"]]
check("倒序账本裁剪后仍留着刚开的那一轮", "https://example.com/newest" in _kept, _kept)
check("倒序账本裁剪后留下的是最新几条", "https://example.com/old0" not in _kept, _kept)
check("关账条数不超过上限", len([u for u in _kept if "old" in u]) <= RL.KEEP_CLOSED, len(_kept))

# ⑧ 同一秒内连开连关时，账本必须仍是时间正序，且末条就是最后关账的那一轮。
#    旧实现把 rounds 重组成 `opened + closed[-N:]`，未关闭条目被挪到最前，从此账本
#    不再有序；三个排序键（closed_at / opened_at 都只到秒）全部相等时，稳定排序
#    保持的正是这个乱序，`rows[-1]` 于是取到最旧一轮。后果不是报错，是**静默判错**：
#    report_check 拿上一版的 updated 判「新建 / 更新」，两边看上去都对。
# 排序哨兵：只要求「三条同一秒」且字典序小于真实时间戳（'0' < '2'），
# 不能写成真实日期——技能文档禁写具体日期（H28）。
_T = "0000T00:00:00"
_rows_same = [
    {"url": "https://example.com/a", "article": "", "opened_at": _T, "closed_at": _T,
     "outcome": "published", "detail": "第一轮", "updated": ""},
    {"url": "https://example.com/a", "article": "", "opened_at": _T, "closed_at": _T,
     "outcome": "published", "detail": "第二轮", "updated": "u1"},
]
_ledger.write_text(json.dumps({"rounds": _rows_same}, ensure_ascii=False), encoding="utf-8")
RL.open_round("https://example.com/a", "")
_order = [r.get("detail") or "(未关闭)" for r in RL._load(_ledger)["rounds"]]
check("同秒内新开的轮次落在末尾，不被挪到最前", _order[-1] == "(未关闭)", _order)
RL.close_round("https://example.com/a", "published", "第三轮", "u3")
_rows3 = RL._load(_ledger)["rounds"]
check("同秒内多次关账后，末条是最后关账的那一轮", _rows3[-1].get("detail") == "第三轮",
      [r.get("detail") for r in _rows3])
check("同秒内多次关账后，末条带的是这次写的 updated", _rows3[-1].get("updated") == "u3",
      _rows3[-1].get("updated"))
check("同秒内多次关账后账本仍时间正序",
      [r.get("detail") for r in _rows3] == ["第一轮", "第二轮", "第三轮"],
      [r.get("detail") for r in _rows3])

# 重复关账的判据：已结过账的素材要能被认出来，认不出就会「补开一轮再关」重复记账
_cb = RL.closed_before("https://example.com/a")
check("closed_before 认出已结账的素材", _cb is not None and _cb.get("detail") == "第三轮",
      _cb)
check("closed_before 对没记过的素材返回 None",
      RL.closed_before("https://example.com/none") is None)

check("latest_published_ids 取最近一次建卡关账的 id",
      RL.latest_published_ids() == ["第三轮"], RL.latest_published_ids())

# 新建时间戳（H39）：新建后十分钟内改写仍按新建记，判据只能靠建卡时刻。
RL.clear_creates()
RL.record_create("MjcwNTY0MDU4", ts=1000)
check("record_create 落盘建卡时刻", RL.peek_creates().get("MjcwNTY0MDU4") == 1000,
      RL.peek_creates())
check("created_within 窗口内为真", RL.created_within("MjcwNTY0MDU4", now=1300))
check("created_within 恰好十分钟边界为真", RL.created_within("MjcwNTY0MDU4", now=1600))
check("created_within 过窗口为假", not RL.created_within("MjcwNTY0MDU4", now=1601))
check("created_within 对没建过的 id 为假", not RL.created_within("MjY0MDk0NDkw", now=1100))
RL.record_create("MjcwNTY0MDU4", ts=1200)
check("同一 id 重记不改最早的建卡时刻", RL.peek_creates()["MjcwNTY0MDU4"] == 1000,
      RL.peek_creates())
RL.clear_creates()
check("clear_creates 清空留痕", RL.peek_creates() == {}, RL.peek_creates())

# 跨轮待建清单：未建完的对象不能只停在模型上下文里。
RL.clear_backlog()
check("待建清单初始为空", RL.peek_backlog() == [], RL.peek_backlog())
added = RL.add_backlog([{"name": "待建甲", "url": "https://example.com/a",
                         "article": "/tmp/a.txt"}])
check("add_backlog 记入对象", added == ["待建甲"] and RL.next_backlog()["name"] == "待建甲",
      RL.peek_backlog())
added2 = RL.add_backlog([{"name": "待建甲"}, {"name": "待建乙", "url": "https://example.com/b"}])
check("同名去重、不同名追加", added2 == ["待建乙"] and len(RL.peek_backlog()) == 2,
      RL.peek_backlog())
msg = RL.backlog_block_message()
check("待建提醒含对象名与续作入口",
      "待建甲" in msg and "--resume-backlog" in msg and "--done" in msg, msg)
removed = RL.remove_backlog(["待建甲", "不存在"])
check("remove_backlog 只移除命中的对象", removed == ["待建甲"]
      and [x["name"] for x in RL.peek_backlog()] == ["待建乙"], RL.peek_backlog())
RL.clear_backlog()
RL.add_backlog([
    {"name": "同源甲", "url": "https://example.com/same", "article": "/tmp/same.txt"},
    {"name": "同源乙", "url": "https://example.com/same", "article": "/tmp/same.txt"},
], url="https://example.com/same", article="/tmp/same.txt")
grp = RL.next_backlog_group()
check("next_backlog_group 一次返回同来源全部对象",
      grp is not None and grp[0] == "https://example.com/same"
      and [x["name"] for x in grp[1]] == ["同源甲", "同源乙"], grp)
marked = RL.mark_backlog_attempt(["同源甲", "同源乙"])
items = RL.peek_backlog()
check("续作登记尝试次数与处理中状态",
      marked == ["同源甲", "同源乙"]
      and all(x["attempts"] == 1 and x["last_attempt"] and x["state"] == "in_progress"
              for x in items), items)
msg2 = RL.backlog_block_message()
check("待建提醒按来源分组并带尝试信息",
      "1 个来源" in msg2 and "同源甲" in msg2 and "同源乙" in msg2
      and "已续作 1 次" in msg2, msg2)
RL.add_backlog([{"name": "同源甲"}])
check("重新 --defer 把处理中退回待处理",
      next(x["state"] for x in RL.peek_backlog() if x["name"] == "同源甲") == "pending",
      RL.peek_backlog())

RL.clear_backlog()
RL.add_backlog([{"name": "旧条目"}], url="", article="")
RL.add_backlog([{"name": "旧条目", "url": "https://example.com/late",
                 "article": "/tmp/late.txt"}])
late = RL.peek_backlog()[0]
check("重复登记回填缺失的来源与正文路径",
      late["url"] == "https://example.com/late" and late["article"] == "/tmp/late.txt",
      late)
RL.mark_backlog_attempt(["旧条目"])
RL.add_backlog([{"name": "旧条目", "url": "https://example.com/fixed",
                 "article": "/tmp/fixed.txt"}], url="https://example.com/fixed")
replaced = RL.peek_backlog()[0]
check("重新登记用新来源覆盖旧来源",
      replaced["url"] == "https://example.com/fixed"
      and replaced["article"] == "/tmp/fixed.txt", replaced)
check("覆盖来源时保留续作尝试次数并退回待处理",
      replaced["attempts"] == 1 and replaced["last_attempt"]
      and replaced["state"] == "pending", replaced)
RL.add_backlog([{"name": "旧条目"}])
kept = RL.peek_backlog()[0]
check("重新登记不带来源时不抹掉已有来源",
      kept["url"] == "https://example.com/fixed"
      and kept["article"] == "/tmp/fixed.txt", kept)
RL.add_backlog([{"name": "另一来源", "url": "https://example.com/other"}])
groups = RL.backlog_groups()
check("backlog_groups 按来源分组并保持记入顺序",
      [g[0] for g in groups] == ["https://example.com/fixed", "https://example.com/other"]
      and [x["name"] for x in groups[0][1]] == ["旧条目"], groups)
RL.clear_backlog()
check("clear_backlog 清空", RL.peek_backlog() == [], RL.peek_backlog())

# 并发保护：多个进程同时开账/记更新，锁内读改写不能互相覆盖。
conc_dir = Path(tempfile.mkdtemp(prefix="round_ledger_conc_"))
conc_ledger = conc_dir / "rounds.json"
worker = (
    "import sys; sys.path.insert(0, {scripts!r}); import round_ledger as RL; "
    "RL.open_round({url!r}, ''); RL.record_update({mid!r})"
)
procs = []
for i in range(16):
    code = worker.format(scripts=str(ROOT / "scripts"),
                         url=f"https://example.com/concurrent/{i}", mid=f"MID{i:02d}")
    procs.append(subprocess.Popen(
        [sys.executable, "-c", code],
        env={**os.environ, "FLOMO_ROUND_LEDGER": str(conc_ledger)},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ))
outs = []
for p in procs:
    out, err = p.communicate(timeout=30)
    outs.append((p.returncode, out, err))
rows = RL._load(conc_ledger)["rounds"]
ids = json.loads((conc_dir / "updates.json").read_text(encoding="utf-8"))["ids"]
check("并发开账不丢记录（16 进程全部落账）", len(rows) == 16,
      f"rows={len(rows)}, errors={[o for o in outs if o[0]][:2]}")
check("并发更新留痕不丢 id（16 进程全部保留）", len(ids) == 16,
      f"ids={len(ids)}")

print("---")
print("全部通过" if all(RESULTS) else "存在失败用例")
sys.exit(0 if all(RESULTS) else 1)
