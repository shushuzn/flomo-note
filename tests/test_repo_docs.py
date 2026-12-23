#!/usr/bin/env python3
"""仓库文档纪律自检的 pytest 入口。

`run_tests.sh` 原先单独调用 `scripts/check_skill_docs.py`，导致 `pytest -q`
少跑这一项：本地只看 pytest 会得到「全绿」，文档纪律却可能已经红了。这里把它
收成一个普通用例，让两个入口跑同一批检查。
"""
import subprocess
import sys
from pathlib import Path

COVERS = ("check_skill_docs",)

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    script = ROOT / "scripts" / "check_skill_docs.py"
    proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    if output:
        print(output, end="")
    if proc.returncode == 0:
        print("PASS  仓库文档纪律自检")
        return 0
    print(f"FAIL  仓库文档纪律自检（退出码 {proc.returncode}）")
    return 1


if __name__ == "__main__":
    sys.exit(main())
