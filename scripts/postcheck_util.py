#!/usr/bin/env python3
"""postcheck_util.py — 复盘凭证（`dedup.py --id` 跑过的留痕）。

为什么要有它：流程第 10 步的复盘是**阻塞**项，但此前没有任何东西检查它跑没跑。
publish 与 verify_card 都过、exit_confirm 也照常关账，于是「写完就走」在外观上
与「跑完复盘」完全一样——只有下一个人翻日志才会发现漏了。

判据：`dedup.py --id <id>` 成功结束时给自己写一条凭证；`exit_confirm.py` 关账
时逐张核对本轮 `--published` 的 id。凭证按 mtime 计，超过 TTL 视为过期（复盘
要贴着写卡发生，隔夜的凭证不能替今天的卡背书）。

`FLOMO_POSTCHECK_DIR` 可改落点（用例指到临时目录，避免污染真实 .workbuddy）。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from cli_util import finite_float, read_json_dict, write_json  # noqa: E402

DEFAULT_TTL_HOURS = 24.0
ROOT = Path(__file__).resolve().parent.parent


def _dir(dir_path=None) -> Path:
    raw = dir_path or os.environ.get("FLOMO_POSTCHECK_DIR")
    return Path(raw) if raw else ROOT / ".workbuddy" / "postcheck"


def ttl_seconds() -> float:
    try:
        return float(os.environ.get("FLOMO_POSTCHECK_TTL_HOURS") or DEFAULT_TTL_HOURS) * 3600
    except ValueError:
        return DEFAULT_TTL_HOURS * 3600


def record(memo_id: str, *, kind: str = "dedup-id", dir_path=None, now=None) -> Path:
    """登记一条复盘凭证；返回落点。"""
    memo_id = memo_id.strip()
    if not memo_id:
        raise ValueError("postcheck_util.record 需要 memo id")
    target = _dir(dir_path)
    target.mkdir(parents=True, exist_ok=True)
    path = target / f"{memo_id}.json"
    payload = {"id": memo_id, "kind": kind,
               "ts": int(time.time() if now is None else now)}
    write_json(path, payload, indent=None)
    return path


def seen(memo_id: str, *, dir_path=None, now=None) -> bool:
    """该 id 是否有未过期的复盘凭证。"""
    path = _dir(dir_path) / f"{memo_id.strip()}.json"
    if not path.exists():
        return False
    payload = read_json_dict(path)
    if payload is None:
        # 坏凭证读不出时间戳，不能拿文件 mtime 顶上——刚写坏的也「新鲜」，
        # 等于让一条读不懂的记录替复盘背书。
        return False
    ts = finite_float(payload.get("ts"))
    if ts is None:
        return False
    now = time.time() if now is None else now
    return 0 <= now - ts <= ttl_seconds()


def missing(ids: list[str], *, dir_path=None, now=None) -> list[str]:
    """逐张核对，返回缺凭证的 id（顺序按入参）。"""
    return [i for i in (x.strip() for x in ids) if i and not seen(i, dir_path=dir_path, now=now)]
