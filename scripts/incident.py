#!/usr/bin/env python3
"""整改台账 —— 事故的「发现 → 改代码 → 验证据 → 闭环」必须是可核的四步。

为什么要在代码里做：此前每条事故都靠口头记住「改了哪一处」，于是出现两种收尾
形态都是「看起来完成了」——一是只写一张卡片说已整改，二是只改文档说流程已收紧，
两者都没有任何可回读的证据。事故被这样结掉之后，同一条会再犯一次，且没人能说出
上一次到底改了什么。故把台账落成本地文件，四步各留机械判据：

  open    记现象、违反哪一条（H 编号 / AGENTS 条款）、证据（链接、回读输出）。
  fix     记代码改动：commit（须能在 `git log` 里查到）、用例名（须真的存在于
          tests/ 下）、验证命令。
  verify  真跑那条验证命令，退出码 0 才转 verified。
  close   只有 verified 才允许闭环；未闭环的事故，push_skill.sh 拒绝推送。

台账是中间态产物（AGENTS 第 3 条），落 `.workbuddy/incidents.json`，不入库。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from cli_util import write_json  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent

STATUS_OPEN = "open"
STATUS_FIXED = "fix"
STATUS_VERIFIED = "verified"
STATUS_CLOSED = "closed"


class LedgerError(Exception):
    """台账自身的错（文件坏、编号不存在）：由 main 转成退出码 1，库层不直接退进程。"""


def ledger_path() -> Path:
    env = os.environ.get("FLOMO_INCIDENTS")
    if env:
        return Path(env)
    return ROOT / ".workbuddy" / "incidents.json"


def _load(path: Path) -> dict:
    if not path.exists():
        return {"incidents": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise LedgerError(f"读不出来（非法 JSON）：{path}：{exc}") from exc
    data.setdefault("incidents", [])
    return data


def _save(path: Path, data: dict) -> None:
    write_json(path, data, indent=2)


def _next_id(rows: list[dict]) -> str:
    n = 0
    for r in rows:
        try:
            n = max(n, int(str(r.get("id", "")).split("-")[-1]))
        except ValueError:
            continue
    return f"INC-{n + 1:04d}"


def _find(rows: list[dict], iid: str) -> dict:
    for r in rows:
        if r.get("id") == iid:
            return r
    raise LedgerError(f"没有这条事故：{iid}")


def _commit_exists(commit: str) -> bool:
    """commit 必须在本地历史里查得到；写个随口编的短串等于没留证据。"""
    if not commit or len(commit) < 7:
        return False
    try:
        p = subprocess.run(["git", "log", "--format=%H", "-n", "500"], cwd=ROOT,
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    if p.returncode != 0:
        return False
    return any(h.startswith(commit) for h in p.stdout.split())


def _test_exists(name: str) -> bool:
    """用例须真实存在：`tests/<name>.py` 这个文件，或某个用例里 `def <name>(`。

    不能拿「文件里出现过这个字符串」当判据——台账自己那段说明就写着「用例名」几个字，
    子串命中会让随便编一个名字也通过，判据恒真等于没有判据。
    """
    if not name:
        return False
    name = name[:-3] if name.endswith(".py") else name
    tdir = ROOT / "tests"
    if not tdir.is_dir():
        return False
    if (tdir / f"{name}.py").exists():
        return True
    pat = re.compile(rf"^def {re.escape(name)}\(", re.M)
    for f in tdir.glob("test_*.py"):
        try:
            if pat.search(f.read_text(encoding="utf-8", errors="replace")):
                return True
        except OSError:
            continue
    return False


def cmd_open(args, rows: list[dict]) -> int:
    iid = _next_id(rows)
    rows.append({
        "id": iid,
        "title": args.title,
        "violation": args.violation,
        "evidence": args.evidence,
        "status": STATUS_OPEN,
        "opened_at": datetime.now().isoformat(timespec="seconds"),
        "fixes": [],
    })
    print(f"[台账] 已登记 {iid}｜违反 {args.violation}｜{args.title}")
    print(f"       下一步：incident.py fix --id {iid} --commit <hash> --test <用例> --verify-cmd <命令>")
    return 0


def cmd_fix(args, rows: list[dict]) -> int:
    rec = _find(rows, args.id)
    bad = []
    if not _commit_exists(args.commit):
        bad.append(f"commit「{args.commit}」在 git log 里查不到——先提交代码再登记")
    if not _test_exists(args.test):
        bad.append(f"用例「{args.test}」在 tests/ 下找不到——没有用例的改动等于没人守")
    if not args.verify_cmd.strip():
        bad.append("缺 --verify-cmd：整改必须给一条能跑出退出码的验证命令")
    if bad:
        for b in bad:
            print(f"[台账] 拦下：{b}", file=sys.stderr)
        return 1
    rec["fixes"].append({
        "commit": args.commit,
        "test": args.test,
        "verify_cmd": args.verify_cmd.strip(),
        "note": args.note,
        "fixed_at": datetime.now().isoformat(timespec="seconds"),
        "verified_at": "",
        "verify_rc": None,
    })
    rec["status"] = STATUS_FIXED
    print(f"[台账] {rec['id']} 已登记整改：commit {args.commit}、用例 {args.test}")
    print(f"       下一步：incident.py verify --id {rec['id']}（真跑那条命令）")
    return 0


def cmd_verify(args, rows: list[dict]) -> int:
    rec = _find(rows, args.id)
    if rec.get("status") not in (STATUS_FIXED, STATUS_VERIFIED):
        print(f"[台账] {rec['id']} 还没有登记整改（status={rec.get('status')}）",
              file=sys.stderr)
        return 1
    pending = [f for f in rec.get("fixes", []) if f.get("verify_rc") != 0]
    if not pending:
        print(f"[台账] {rec['id']} 全部整改项已验过，无需再跑")
        return 0
    for f in pending:
        try:
            p = subprocess.run(f["verify_cmd"], shell=True, cwd=ROOT,
                               capture_output=True, text=True, timeout=900)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"[台账] 验证命令跑不起来：{exc}", file=sys.stderr)
            return 1
        tail = (p.stdout or p.stderr or "").strip().splitlines()[-3:]
        print(f"[台账] 验证 `{f['verify_cmd']}` 退出码 {p.returncode}")
        for line in tail:
            print(f"        {line}")
        if p.returncode != 0:
            print("[台账] 验证未过，事故仍停在 fix：证据不成立不算整改完成",
                  file=sys.stderr)
            return 1
        f["verify_rc"] = 0
        f["verified_at"] = datetime.now().isoformat(timespec="seconds")
    rec["status"] = STATUS_VERIFIED
    print(f"[台账] {rec['id']} → verified（证据齐了，可 close）")
    return 0


def cmd_close(args, rows: list[dict]) -> int:
    rec = _find(rows, args.id)
    if rec.get("status") != STATUS_VERIFIED:
        print(f"[台账] {rec['id']} 未验过（status={rec.get('status')}）——"
              "先 incident.py verify 拿到退出码 0 再闭环", file=sys.stderr)
        return 1
    rec["status"] = STATUS_CLOSED
    rec["closed_at"] = datetime.now().isoformat(timespec="seconds")
    print(f"[台账] {rec['id']} 已闭环：{rec['title']}")
    return 0


def cmd_list(args, rows: list[dict]) -> int:
    if not rows:
        print("[台账] 空：没有登记过事故")
        return 0
    for r in rows:
        fixes = r.get("fixes", [])
        ok = sum(1 for f in fixes if f.get("verify_rc") == 0)
        print(f"{r['id']}｜{r['status']:8}｜{r['violation']}｜{r['title']}"
              f"｜整改 {ok}/{len(fixes)} 已验")
    return 0


def cmd_gate(args, rows: list[dict]) -> int:
    """推送门禁：有事故停在 fix（改了但没验）就拒绝推送。

    只卡 fix 一档而不卡 open：发现问题正在改的时候本来就要提交代码。卡的是
    「改完就宣称修好了」——那一步没有退出码做证据。
    """
    stuck = [r for r in rows if r.get("status") == STATUS_FIXED]
    unproven = [r for r in rows if r.get("status") in (STATUS_OPEN, STATUS_VERIFIED)
                and r.get("fixes")]
    if stuck:
        print("[台账] 这些事故改了但没验证，先 incident.py verify：", file=sys.stderr)
        for r in stuck:
            print(f"  {r['id']}｜{r['title']}", file=sys.stderr)
        return 1
    if unproven:
        print("[台账] 这些事故已验证但没闭环，先 incident.py close：", file=sys.stderr)
        for r in unproven:
            print(f"  {r['id']}｜{r['title']}", file=sys.stderr)
        return 1
    n_open = sum(1 for r in rows if r.get("status") == STATUS_OPEN)
    print(f"[台账] 门禁通过（已闭环 {sum(1 for r in rows if r.get('status') == STATUS_CLOSED)}，"
          f"在办 {n_open}）")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="整改台账：open → fix → verify → close")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("open", help="登记一条事故")
    p.add_argument("--title", required=True)
    p.add_argument("--violation", required=True, help="违反的条款，如 H9 / AGENTS-7")
    p.add_argument("--evidence", default="", help="现象与证据（链接、回读输出摘要）")

    p = sub.add_parser("fix", help="登记整改（commit + 用例 + 验证命令）")
    p.add_argument("--id", required=True)
    p.add_argument("--commit", required=True)
    p.add_argument("--test", required=True)
    p.add_argument("--verify-cmd", required=True)
    p.add_argument("--note", default="")

    p = sub.add_parser("verify", help="真跑验证命令，退出码 0 才转 verified")
    p.add_argument("--id", required=True)

    p = sub.add_parser("close", help="闭环（须先 verified）")
    p.add_argument("--id", required=True)

    sub.add_parser("list", help="列台账")
    sub.add_parser("gate", help="推送门禁：有未验证的整改就拒")

    args = ap.parse_args(argv)
    path = ledger_path()
    try:
        data = _load(path)
    except LedgerError as exc:
        print(f"[台账] {exc}", file=sys.stderr)
        return 1
    rows = data["incidents"]
    fn = {"open": cmd_open, "fix": cmd_fix, "verify": cmd_verify,
          "close": cmd_close, "list": cmd_list, "gate": cmd_gate}[args.cmd]
    try:
        rc = fn(args, rows)
    except LedgerError as exc:
        print(f"[台账] {exc}", file=sys.stderr)
        return 1
    if args.cmd != "list":
        _save(path, data)
    return rc


if __name__ == "__main__":
    sys.exit(main())
