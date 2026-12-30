#!/usr/bin/env python3
"""round_ledger.py — 抓取轮次的开关账本（防止「读过但没关账」悄悄消失）。

背景：写卡路径有 validate → sop_gate → publish → verify_card 一串机械闸门，
退出路径却只有一条**自愿调用**的 exit_confirm。结果是同一类事故反复出现——
抓完、读完、觉得「没什么可写」，就在回复里口头退出；搜索、查重、退出留痕
一个都没跑。机器侧看不出区别：没有产物，就没有痕迹。

本模块把「一份材料」记成一条轮次：`fetch_article.py` 抓到正文即开账，
`exit_confirm.py` 以「建卡」或「退出」之一关账。开着的账会挡住下一次抓取
（同一批多链接用 `--batch` 显式放行），所以漏关不会静默留到下一轮。

存放：`.workbuddy/rounds.json`（中间态，不入库）。测试用
`FLOMO_ROUND_LEDGER` 指到临时文件，不碰真实账本。
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
KEEP_CLOSED = 50


def ledger_path() -> Path:
    override = os.environ.get("FLOMO_ROUND_LEDGER")
    if override:
        return Path(override)
    return PROJECT_ROOT / ".workbuddy" / "rounds.json"


def _load(path: Path) -> dict:
    if not path.exists():
        return {"rounds": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"rounds": []}
    if not isinstance(data, dict) or not isinstance(data.get("rounds"), list):
        return {"rounds": []}
    return data


def _next_seq(rounds: list[dict]) -> int:
    """单调递增序号：同一秒内的先后只有它能分辨（时间戳精确到秒）。"""
    return max((r.get("seq") or 0 for r in rounds), default=0) + 1


@contextmanager
def _store_lock(path: Path, timeout: float = 30.0):
    """同一账本目录的跨进程互斥；账号并行跑时防止读—改—写互相覆盖。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    mutex = path.parent / ".round_ledger.lock"
    deadline = time.monotonic() + timeout
    fd = None
    while fd is None:
        try:
            fd = os.open(mutex, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - mutex.stat().st_mtime > 30:
                    mutex.unlink()
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"账本锁等待超时：{mutex}（若确认无进程在写，可删除该锁文件）"
                ) from None
            time.sleep(0.01)
    try:
        os.write(fd, str(os.getpid()).encode("ascii"))
        yield
    finally:
        os.close(fd)
        with suppress(OSError):
            mutex.unlink()


def _write_json_atomic(path: Path, data: dict, indent: int = 1) -> None:
    """先写同目录临时文件再 os.replace，避免半截 JSON 被另一个进程读到。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=indent)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp)
        raise


def _save(path: Path, data: dict) -> None:
    rounds = data["rounds"]
    # 整体保持时间正序，**不按「未关闭 / 已关闭」分段拼接**。
    #
    # 不能写成 `opened + closed[-KEEP_CLOSED:]`（未关闭的排前面）。那有一个真实后果：
    # 分段拼接会把刚 open 的那条挪到已关闭条目的**前面**，从此账本不再时间有序；
    # 而 `closed_at` 只精确到秒、`opened_at` 同样只到秒，同一秒里连做几轮（用例里
    # 就是连做五轮）时三个排序键全部相等，稳定排序保持的正是这个被打乱的顺序。
    # 于是 `[r for r ...][-1]` 取到最旧那一轮——报告闸门读到的是上一版的
    # `updated`/`detail`，据此判「新建/更新」两段会全判错，而两边看上去都对。
    #
    # 现在：先按 (closed_at, opened_at, seq) 排正序，`seq` 兜住同秒；截断只动最旧的
    # 已关闭条目，未关闭的一律保留（它们代表待关账的轮次，不能丢）。
    ordered = sorted(rounds, key=lambda r: (r.get("opened_at") or "", r.get("seq") or 0))
    # 裁「最旧」要按关账时间判，不按 opened_at：某条可能开得很早却关得很晚。
    closed_sorted = sorted((r for r in ordered if r.get("closed_at")),
                           key=lambda r: (r.get("closed_at") or "", r.get("seq") or 0))
    overflow = len(closed_sorted) - KEEP_CLOSED
    if overflow > 0:
        drop = {id(r) for r in closed_sorted[:overflow]}
        ordered = [r for r in ordered if id(r) not in drop]
    data["rounds"] = ordered
    _write_json_atomic(path, data, indent=2)


def pending() -> list[dict]:
    return [r for r in _load(ledger_path())["rounds"] if not r.get("closed_at")]


def open_round(url: str, article: str = "") -> dict:
    """记一条开着的轮次；同一 URL 已开着则复用，不叠两条。"""
    path = ledger_path()
    with _store_lock(path):
        data = _load(path)
        for r in data["rounds"]:
            if r.get("url") == url and not r.get("closed_at"):
                return r
        entry = {
            "url": url,
            "article": article,
            "opened_at": datetime.now().isoformat(timespec="seconds"),
            "closed_at": None,
            "outcome": "",
            "detail": "",
            # 时间戳只到秒，同一秒里连开几轮就分不出先后；排序拿它做末级键。
            "seq": _next_seq(data["rounds"]),
        }
        data["rounds"].append(entry)
        _save(path, data)
        return entry


def close_round(url: str, outcome: str, detail: str = "", updated: str = "") -> dict | None:
    """按 URL 关账。账上没有该 URL 时返回 None（记账晚于抓取的旧轮次）。

    `updated` 记的是 `detail` 里哪几个 id 属于「更新既有卡」，其余按新建算。
    报告要求「新建与更新分开写」，而云端看不出这件事（新建卡的 created_at 也可能
    就是今天），所以只能由关账这一手写进账本，报告闸门再据此对账。
    """
    path = ledger_path()
    with _store_lock(path):
        data = _load(path)
        closed = None
        for r in data["rounds"]:
            if r.get("url") == url and not r.get("closed_at"):
                r["closed_at"] = datetime.now().isoformat(timespec="seconds")
                r["outcome"] = outcome
                r["detail"] = detail
                r["updated"] = updated
                closed = r
        if closed is not None:
            _save(path, data)
        return closed


def closed_before(url: str) -> dict | None:
    """该素材是否已经有结过账的轮次；有则返回最近那一条，否则 None。

    关账本应是「一素材一轮、只结一次」。旧实现账上没有未结轮次时会**补开一轮再关**
    （为了兼容直接粘贴的素材），于是同一素材被连跑三次关账也能三次成功，账本里留下
    三条同名记录、报告对账的分母凭空变大，而输出每一条都写着「已关闭」。
    """
    data = _load(ledger_path())
    hit = None
    for r in data["rounds"]:
        if r.get("url") == url and r.get("closed_at"):
            hit = r
    return hit


def pending_block_message() -> str:
    """开账未关时的拦截文案：直接点名是哪条、哪份材料。"""
    rows = pending()
    if not rows:
        return ""
    lines = [f"上一轮还有 {len(rows)} 条材料未关账，先关账再抓新链接："]
    for r in rows:
        lines.append(f"  - {r['url']}（开于 {r['opened_at']}，正文 {r.get('article') or '未记'}）")
    lines.append("关账：python scripts/exit_confirm.py --url <链接> --published \"id,…\"")
    lines.append("　　　或退出留痕：… --objects … --search-log … --dedup-log … --reason …")
    lines.append("同一批多链接：本轮首次抓取加 --batch，一次放行。")
    return "\n".join(lines)


def updates_path() -> Path:
    """本轮「哪些 id 是覆盖更新」的暂存文件，与账本同目录，关账时消费一次。"""
    return ledger_path().parent / "updates.json"


def _load_updates(path: Path) -> dict:
    if not path.exists():
        return {"ids": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"ids": []}
    if not isinstance(data, dict):
        return {"ids": []}
    return {"ids": [x for x in (data.get("ids") or []) if isinstance(x, str) and x]}


def record_update(memo_id: str) -> None:
    """记下这一轮覆盖更新了哪张卡。

    账本该字段只能靠人记得加 `--updated` 才写得进去，漏一次就把更新卡记成新建，
    报告的分段随之错位——云端看不出区别，事后只有账本这一个判据。所以写云这一手
    （publish 走了 `--update-id` 的分支）自己留痕，关账时据此核对。
    """
    if not memo_id:
        return
    path = updates_path()
    with _store_lock(path):
        data = _load_updates(path)
        if memo_id not in data["ids"]:
            data["ids"].append(memo_id)
        _write_json_atomic(path, data)


def peek_updates() -> list[str]:
    """只看不清：关账被拦时标记要留在原处，等补上 `--updated` 再消费。"""
    return _load_updates(updates_path())["ids"]


def clear_updates() -> None:
    path = updates_path()
    with _store_lock(path):
        path.unlink(missing_ok=True)

# ── 新建时间留痕（H39）──────────────────────────────────────────────────────
# 「本轮新建、十分钟内又改写」的卡，账本里不该记成「更新既有卡」：读者看到
# 「更新」会以为这卡早就在，事实是这一轮才出现。判据只能靠建卡时间，而
# `--updated` 是人手写的声明，记不住先后。故写云建卡这一手自己记时间戳。
CREATED_KEEP_SECONDS = 600


def creates_path() -> Path:
    """本轮新建过的 id 与建卡时刻，与账本同目录，过窗口即可丢。"""
    return ledger_path().parent / "creates.json"


def _load_creates(path: Path) -> dict[str, int]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    raw = data.get("ids") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, val in raw.items():
        if isinstance(key, str) and key and isinstance(val, (int, float)):
            out[key] = int(val)
    return out


def record_create(memo_id: str, ts: int | None = None) -> None:
    """记下这一轮新建的卡与时刻；同一 id 只留最早那条（重写不改建卡时间）。"""
    if not memo_id:
        return
    path = creates_path()
    with _store_lock(path):
        data = _load_creates(path)
        now = int(ts if ts is not None else datetime.now().timestamp())
        if memo_id not in data:
            data[memo_id] = now
        _write_json_atomic(path, {"ids": data})


def peek_creates() -> dict[str, int]:
    return _load_creates(creates_path())


def created_within(memo_id: str, seconds: int = CREATED_KEEP_SECONDS,
                   now: int | None = None) -> bool:
    """这张卡是否在本轮窗口内新建（默认十分钟）。"""
    ts = peek_creates().get(memo_id)
    if ts is None:
        return False
    cur = int(now if now is not None else datetime.now().timestamp())
    return 0 <= cur - ts <= seconds


def clear_creates() -> None:
    path = creates_path()
    with _store_lock(path):
        path.unlink(missing_ok=True)

# ── 跨轮待建对象清单 ────────────────────────────────────────────────────────
# 一轮素材里的对象多于当轮能建完的卡时，未建对象不能只停在模型上下文里：
# 下一轮换了一篇材料，上一轮剩下的对象就再也无人提起。账本同目录维护一份
# 持久清单，`exit_confirm --defer` 记入，下一次 `fetch_article` 自动提醒，
# `--resume-backlog` 直接按原素材续作，`exit_confirm --done` 完成后移除。

def backlog_path() -> Path:
    override = os.environ.get("FLOMO_OBJECT_BACKLOG")
    if override:
        return Path(override)
    return ledger_path().parent / "object_backlog.json"


def _load_backlog(path: Path) -> dict:
    if not path.exists():
        return {"items": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"items": []}
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return {"items": []}
    clean = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        try:
            attempts = max(0, int(item.get("attempts") or 0))
        except (TypeError, ValueError):
            attempts = 0
        clean.append({
            "name": name,
            "url": str(item.get("url") or ""),
            "article": str(item.get("article") or ""),
            "added_at": str(item.get("added_at") or ""),
            "attempts": attempts,
            "last_attempt": str(item.get("last_attempt") or ""),
            "state": str(item.get("state") or "pending"),
        })
    return {"items": clean}


def peek_backlog() -> list[dict]:
    """待建对象清单（按记入顺序）。坏文件按空清单处理，不冒充有数据。"""
    return _load_backlog(backlog_path())["items"]


def add_backlog(items: list[dict], url: str = "", article: str = "") -> list[str]:
    """把尚未建卡的对象记进跨轮清单；同名只留一条，返回本次新增的名称。

    同名重新登记时以本次非空来源/正文路径覆盖旧值（旧来源可能贴错或已失效），
    保留 attempts 与 last_attempt，便于看清之前续作过几次。
    """
    path = backlog_path()
    added: list[str] = []
    with _store_lock(path):
        data = _load_backlog(path)
        index = {it["name"]: it for it in data["items"]}
        changed = False
        for raw in items:
            name = str(raw.get("name") or raw.get("object") or "").strip()
            if not name:
                continue
            if name in index:
                existing = index[name]
                # 同一轮重新 --defer：上一轮续作未完成时把状态退回待处理。
                if existing.get("state") != "pending":
                    existing["state"] = "pending"
                    changed = True
                # 本次带非空来源/正文路径时覆盖旧值：早期条目可补全，
                # 贴错的旧来源也能在重新登记时被纠正，空值不抹掉已有值。
                new_url = str(raw.get("url") or url or "")
                new_article = str(raw.get("article") or article or "")
                if new_url and new_url != existing.get("url"):
                    existing["url"] = new_url
                    changed = True
                if new_article and new_article != existing.get("article"):
                    existing["article"] = new_article
                    changed = True
                continue
            entry = {
                "name": name,
                "url": str(raw.get("url") or url or ""),
                "article": str(raw.get("article") or article or ""),
                "added_at": datetime.now().isoformat(timespec="seconds"),
                "attempts": 0,
                "last_attempt": "",
                "state": "pending",
            }
            index[name] = entry
            data["items"].append(entry)
            added.append(name)
        if added or changed:
            _write_json_atomic(path, data, indent=2)
    return added


def remove_backlog(names: list[str]) -> list[str]:
    """从清单移除指定对象（完成或主动放弃），返回真正移除了的名称。"""
    targets = {str(n).strip() for n in names if str(n).strip()}
    if not targets:
        return []
    path = backlog_path()
    removed: list[str] = []
    with _store_lock(path):
        data = _load_backlog(path)
        keep = []
        for it in data["items"]:
            if it["name"] in targets:
                removed.append(it["name"])
            else:
                keep.append(it)
        if removed:
            data["items"] = keep
            _write_json_atomic(path, data, indent=2)
    return removed


def clear_backlog() -> None:
    path = backlog_path()
    with _store_lock(path):
        path.unlink(missing_ok=True)


def next_backlog() -> dict | None:
    """取最早记入的待建对象；清单为空返回 None。"""
    group = next_backlog_group()
    return group[1][0] if group else None


def backlog_groups() -> list[tuple[str, list[dict]]]:
    """按来源 URL 分组（按首次出现顺序），同来源对象保持记入顺序。"""
    grouped: dict[str, list[dict]] = {}
    for it in peek_backlog():
        grouped.setdefault(it.get("url") or "", []).append(it)
    return list(grouped.items())


def next_backlog_group() -> tuple[str, list[dict]] | None:
    """取最早来源 URL 及其全部待建对象；清单为空返回 None。

    同一篇素材留下的多个待建对象一次续作处理，避免每个对象都重抓同一 URL。
    """
    groups = backlog_groups()
    return groups[0] if groups else None


def mark_backlog_attempt(names: list[str]) -> list[str]:
    """续作开始时登记尝试次数、最近尝试时间与处理中状态。"""
    targets = {str(n).strip() for n in names if str(n).strip()}
    if not targets:
        return []
    path = backlog_path()
    marked: list[str] = []
    with _store_lock(path):
        data = _load_backlog(path)
        now = datetime.now().isoformat(timespec="seconds")
        for it in data["items"]:
            if it["name"] in targets:
                it["attempts"] = int(it.get("attempts") or 0) + 1
                it["last_attempt"] = now
                it["state"] = "in_progress"
                marked.append(it["name"])
        if marked:
            _write_json_atomic(path, data, indent=2)
    return marked


def backlog_block_message() -> str:
    """待建清单提醒（空清单返回空串）。只提醒不拦截：新素材仍可正常抓。"""
    items = peek_backlog()
    if not items:
        return ""
    groups = backlog_groups()
    lines = [f"[待建] 跨轮待建清单还有 {len(items)} 个对象未建卡"
             f"（{len(groups)} 个来源）："]
    for src, its in groups:
        parts = []
        for it in its:
            attempts = int(it.get("attempts") or 0)
            note = ""
            if attempts:
                when = (it.get("last_attempt") or "")[:16].replace("T", " ")
                note = f"（已续作 {attempts} 次" + (f"，最近 {when}" if when else "") + "）"
            parts.append(it["name"] + note)
        lines.append(f"  - {src or '（未记来源）'}：{'、'.join(parts)}")
    lines.append("续作：python scripts/fetch_article.py --resume-backlog")
    lines.append("完成后关账时加 --done \"名称,…\" 从清单移除。")
    return "\n".join(lines)


def latest_published_ids() -> list[str]:
    """最近一次建卡关账的 id 清单；没有已建卡记录时返回空列表。"""
    rounds = _load(ledger_path())["rounds"]
    for r in reversed(rounds):
        if r.get("closed_at") and r.get("outcome") == "published":
            return [x.strip() for x in (r.get("detail") or "").split(",") if x.strip()]
    return []
