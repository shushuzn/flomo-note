#!/usr/bin/env python3
"""postcheck_util.py 的离线回归用例。

要钉住的是「复盘跑没跑」这件事的判据本身：记过的能查到、隔夜的过期不算、
没记的一律算缺。判据松一格，关账闸门就只是多印一行字。
"""
COVERS = ("postcheck_util",)

import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

_spec = importlib.util.spec_from_file_location("postcheck_util", ROOT / "scripts" / "postcheck_util.py")
PU = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(PU)

RESULTS = []


def check(label, ok, detail=""):
    RESULTS.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f"  <- {detail}"))


tmp = Path(tempfile.mkdtemp(prefix="postcheck_"))
os.environ["FLOMO_POSTCHECK_DIR"] = str(tmp)

# ① 没记过 → 缺
check("未登记即缺失", PU.missing(["MjcwMDE1Mzg5"]) == ["MjcwMDE1Mzg5"])

# ② 记过 → 有
path = PU.record("MjcwMDE1Mzg5")
check("登记后落盘", path.exists() and path.name == "MjcwMDE1Mzg5.json", str(path))
check("登记后可查", PU.missing(["MjcwMDE1Mzg5"]) == [])

# ③ 过期凭证不算：复盘要贴着写卡发生
old = PU.record("OLDONE", now=1000)
check("落盘含旧时间戳", old.exists())
check("过期凭证判缺", PU.missing(["OLDONE"]) == ["OLDONE"])

# ④ 多张卡逐个核对，缺谁报谁（顺序按入参）
PU.record("CARD_B")
check("多张卡只报缺的", PU.missing(["CARD_A", "CARD_B"]) == ["CARD_A"])

# ⑤ 空 id 不许当凭证写
try:
    PU.record("  ")
    bad = False
except ValueError:
    bad = True
check("空 id 拒绝登记", bad)

# ⑥ 坏文件不该被读成「跑过」
(tmp / "BROKEN.json").write_text("不是 json", encoding="utf-8")
(tmp / "BROKEN.json").touch()
check("坏凭证不冒充已跑", PU.missing(["BROKEN"]) == ["BROKEN"])

# ⑦ 合法 JSON 但结构坏/时间戳非数字，也不能崩
(tmp / "LIST.json").write_text("[]", encoding="utf-8")
check("非对象凭证不冒充已跑", PU.missing(["LIST"]) == ["LIST"])
(tmp / "BADTS.json").write_text(json.dumps({"ts": "坏"}), encoding="utf-8")
check("非数字时间戳凭证不冒充已跑", PU.missing(["BADTS"]) == ["BADTS"])

print("---")
print("全部通过" if all(RESULTS) else "存在失败用例")
sys.exit(0 if all(RESULTS) else 1)
