#!/usr/bin/env python3
"""scan_rule_lines.py 回归用例（离线，只测纯判定函数）。

为什么单独钉：存量卡里的水平分隔线长期被当成「云端渲染差异」认领后放行，
扫描器若把 `- 要点` 这类列表项也判成命中，就会逼人删正文；反过来漏掉 `* * *`
（`---` 写入后被云端改成的形态）又等于扫了个空。

用法：python tests/test_scan_rule_lines.py   退出码 0=全过，1=有失败。
"""

COVERS = ("scan_rule_lines",)

import importlib.util
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

_spec = importlib.util.spec_from_file_location("scan_rule_lines", SCRIPT_DIR / "scan_rule_lines.py")
SRL = importlib.util.module_from_spec(_spec)
sys.modules["scan_rule_lines"] = SRL
_spec.loader.exec_module(SRL)


CASES = [
    ("三连横线判命中",
     "#科技/软件\n某概念\n\n要点：\n- 甲\n---\n- 乙\n", True),
    ("云端回写形态判命中",
     "#科技/软件\n某概念\n\n要点：\n- 甲\n* * *\n- 乙\n", True),
    ("三连星号判命中",
     "#科技/软件\n某概念\n\n要点：\n- 甲\n***\n- 乙\n", True),
    ("三连下划线判命中",
     "#科技/软件\n某概念\n\n要点：\n- 甲\n___\n- 乙\n", True),
    ("连字符列表不误判",
     "#科技/软件\n某概念\n\n要点：\n- 甲\n- 乙\n", False),
    ("正文里的破折号不误判",
     "#科技/软件\n某概念\n\n要点：\n- 甲——乙\n", False),
    ("代码里的连字符不误判",
     "#科技/软件\n某概念\n\n要点：\n- 命令行写 rm -rf 会出事\n", False),
]


def run_case(name, content, want_hit):
    lines = SRL.rule_lines(content)
    ok = bool(lines) == want_hit
    print(f"{'PASS' if ok else 'FAIL'}  {name}: 行 {lines}，期望{'命中' if want_hit else '干净'}")
    return ok


def main():
    ok = True
    for name, content, want in CASES:
        ok = run_case(name, content, want) and ok
    print(f"{'全部通过' if ok else '有失败'}（{len(CASES)} 项）")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
