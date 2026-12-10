#!/usr/bin/env python3
"""incident.py 回归用例（离线，不联网、不碰真实台账）。

台账的意义是「事故的收尾必须有证据」：commit 查不到、用例找不到、验证命令退出码
非 0，都不许往下走；未闭环的事故要拦住推送。本文件钉住这四步的每一条拦截与放行。
"""
COVERS = ("incident",)

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "incident.py"
RESULTS: list[bool] = []


def check(label, ok, detail=""):
    RESULTS.append(bool(ok))
    line = f"{'PASS' if ok else 'FAIL'}  {label}"
    if not ok and detail:
        line += f"\n      {detail}"
    print(line)


def run(args, ledger: Path):
    env = dict(os.environ, FLOMO_INCIDENTS=str(ledger))
    p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                       text=True, env=env)
    return p.returncode, p.stdout + p.stderr


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="incident_"))
    ledger = tmp / "incidents.json"
    head = subprocess.run(["git", "log", "--format=%H", "-n", "1"], cwd=ROOT,
                          capture_output=True, text=True).stdout.strip()

    rc, out = run(["list"], ledger)
    check("空台账可读", rc == 0 and "空" in out, out)

    rc, out = run(["open", "--title", "属性名切卡", "--violation", "H9"], ledger)
    check("open 成功并给出编号", rc == 0 and "INC-0001" in out, out)
    rows = json.loads(ledger.read_text(encoding="utf-8"))["incidents"]
    check("open 后状态是 open", rows[0]["status"] == "open", rows[0])

    rc, out = run(["gate"], ledger)
    check("只有 open、没有整改 → 门禁放行", rc == 0, out)

    rc, out = run(["fix", "--id", "INC-0001", "--commit", "deadbeef",
                   "--test", "test_sop_gate", "--verify-cmd", "true"], ledger)
    check("fix 拒绝查不到的 commit", rc != 0 and "查不到" in out, out)

    rc, out = run(["fix", "--id", "INC-0001", "--commit", head,
                   "--test", "test_no_such_case_xyz", "--verify-cmd", "true"], ledger)
    check("fix 拒绝不存在的用例名", rc != 0 and "找不到" in out, out)

    rc, out = run(["fix", "--id", "INC-0001", "--commit", head,
                   "--test", "test_sop_gate", "--verify-cmd", ""], ledger)
    check("fix 拒绝空验证命令", rc != 0 and "verify-cmd" in out, out)

    rc, out = run(["fix", "--id", "INC-0001", "--commit", head,
                   "--test", "test_sop_gate",
                   "--verify-cmd", "python3 tests/test_sop_gate.py"], ledger)
    check("fix 登记成功（commit 与用例都真实存在）", rc == 0, out)
    rows = json.loads(ledger.read_text(encoding="utf-8"))["incidents"]
    check("fix 后状态是 fix", rows[0]["status"] == "fix", rows[0]["status"])

    rc, out = run(["gate"], ledger)
    check("改了没验 → 门禁拒绝推送", rc != 0 and "没验证" in out, out)

    rc, out = run(["close", "--id", "INC-0001"], ledger)
    check("未验证就 close 被拦", rc != 0 and "未验过" in out, out)

    rc, out = run(["verify", "--id", "INC-0001"], ledger)
    check("verify 真跑命令并转 verified", rc == 0 and "verified" in out, out)
    rows = json.loads(ledger.read_text(encoding="utf-8"))["incidents"]
    check("验证退出码记进台账", rows[0]["fixes"][0]["verify_rc"] == 0,
          rows[0]["fixes"][0])

    rc, out = run(["close", "--id", "INC-0001"], ledger)
    check("verified 后可闭环", rc == 0 and "已闭环" in out, out)
    rc, out = run(["gate"], ledger)
    check("闭环后门禁通过", rc == 0 and "门禁通过" in out, out)

    # 验证命令失败 → 停在 fix，不许转 verified
    rc, out = run(["open", "--title", "报告改写", "--violation", "H30"], ledger)
    run(["fix", "--id", "INC-0002", "--commit", head, "--test", "test_report_check",
         "--verify-cmd", "false"], ledger)
    rc, out = run(["verify", "--id", "INC-0002"], ledger)
    check("验证命令失败 → verify 返回非 0", rc != 0, out)
    rows = json.loads(ledger.read_text(encoding="utf-8"))["incidents"]
    st = next(r for r in rows if r["id"] == "INC-0002")["status"]
    check("验证失败后仍停在 fix", st == "fix", st)

    print("---")
    print("全部通过" if all(RESULTS) else "存在失败用例")
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
