#!/usr/bin/env python3
"""「8 分钟超时」事故的回归用例（离线，不联网）。

事故：744 那轮 publish 跑了 4 遍。3 遍的失败原因全在第 2 段留痕的字段上
（第 2 段填了检索回执 imp_*.json、留痕缺 searched/terms、in_body 落点没信息量），
而旧实现要等闸门把 ④标签树 + ⑤整簇查重（100+ 张卡逐张回取全文，单卡 10–15 s）
跑完才报这些在读写文件那一刻就已经定局的错。一圈 8 分钟里约 3 分钟纯属白跑。

本用例钉三件事：
  1. 清单解析阶段就验留痕的形状（第 2 段填导入文件、留痕缺 searched/terms 立刻退出，
     且用时 1 s 量级，说明没有进联网段）；
  2. 闸门 ② 段已有阻塞时早退，不再做标签树与整簇查重；
  3. 全文缓存能命中（同一张卡十分钟内重复判定不再联网回取）。

退出码 0 = 全部通过。
"""

COVERS = ("publish", "sop_gate")

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
RESULTS = []


def check(label, ok, detail=""):
    RESULTS.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"\n      {detail}" if not ok and detail else ""))


def run(cmd, timeout=60):
    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout + p.stderr, time.time() - t0


MEMO = """#科技/储能 #产业/新能源
快失败测试卡

这是一张只用于回归用例的假卡，正文不联网、不写云。

要点：

- 用途：验证 publish 与 sop_gate 的失败是否发生在常识性错误出现的第一步
"""


def main():
    tmp = Path(tempfile.mkdtemp())
    memo = tmp / "draft_x.txt"
    memo.write_text(MEMO, encoding="utf-8")

    # 1. 第 2 段填成检索回执（没有 searched/terms）
    #    判据落在 `parse_manifest` 上，而不是 CLI 的整条路径：CLI 入口先过
    #    `load=True` 的加载凭证与 `write=True` 的版本确认（见 cli_util.cli_entry），
    #    干净检出（CI、新机器）没有 `_tmp` 凭证时会先退出 9，**根本走不到解析**。
    #    此前这条断言写成 `code != 0 and "检索回执" in out`，在开发者本机（有凭证）
    #    恒绿、在 CI 恒红——护栏看着在，实际只守住了一台机器。
    imp = tmp / "imp_x.json"
    imp.write_text(json.dumps({"query": "q", "results": [{"title": "t", "url": "https://e.com/a"}]},
                              ensure_ascii=False), encoding="utf-8")
    batch = tmp / "batch.txt"
    batch.write_text(f"{memo} | {imp} | - | - | - | -\n", encoding="utf-8")
    sys.path.insert(0, str(ROOT / "scripts"))
    import publish as PB
    try:
        PB.parse_manifest(batch)
    except Exception as exc:  # noqa: BLE001  解析错一律抛 UsageError，文案要能指路
        parse_msg = str(exc)
    else:
        parse_msg = ""
    check("清单第 2 段填导入文件 → 解析阶段即拒绝", "检索回执" in parse_msg, parse_msg[-300:])
    # CLI 端到端那条只在本机有凭证时才有意义；无凭证时按 SKIP 记，不冒充通过。
    code, out, cost = run([PY, str(ROOT / "scripts" / "publish.py"), "--batch", str(batch)])
    if code in (8, 9) or "加载凭证" in out or "版本" in out:
        print(f"SKIP  清单第 2 段填导入文件 → CLI 早退（本机入口前置未过，退出码 {code}；"
              f"解析判据已由上一条直接覆盖）")
    else:
        check("清单第 2 段填导入文件 → 解析阶段即退出", code != 0 and "检索回执" in out, out[-300:])
    check("且不进入联网段（用时 < 3s）", cost < 3.0, f"{cost:.2f}s")

    # 2. 留痕缺 searched → 闸门早退（不打标签树/查重）
    vbad = tmp / "verify_x.json"
    vbad.write_text(json.dumps({"terms": [{"term": "x", "conclusion": "y",
                                          "search_url": "https://e.com/a"}]}, ensure_ascii=False),
                    encoding="utf-8")
    code, out, cost = run([PY, str(ROOT / "scripts" / "sop_gate.py"), "--memo", str(memo),
                           "--verify", str(vbad), "--source-url", "https://www.ithome.com/1/x.htm",
                           "--out", str(tmp / "g.json")])
    check("留痕缺 searched → 闸门阻塞并早退", code == 1 and "[早退]" in out, out[-300:])
    check("早退后不再打查重段", "查重·" not in out, out[-300:])
    check("早退用时 < 3s（未联网）", cost < 3.0, f"{cost:.2f}s")

    # 3. 全文缓存命中
    sys.path.insert(0, str(ROOT / "scripts"))
    import sop_gate as sg
    sg._FULLTEXT_CACHE = tmp / "fulltext_cache.json"
    sg._cache_put({"MjTEST": "正文内容"})
    check("缓存写入后可命中", sg._cache_get("MjTEST") == "正文内容")
    raw = json.loads(sg._FULLTEXT_CACHE.read_text(encoding="utf-8"))
    raw["MjOLD"] = {"content": "旧", "at": 0}
    sg._FULLTEXT_CACHE.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    sg._cache_put({"MjNEW": "新"})
    raw = json.loads(sg._FULLTEXT_CACHE.read_text(encoding="utf-8"))
    check("过期项被清理", "MjOLD" not in raw and "MjNEW" in raw)

    print(f"\n{sum(RESULTS)}/{len(RESULTS)} 通过")
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
