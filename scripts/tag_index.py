#!/usr/bin/env python3
"""tag_index.py — 按顶层前缀现采标签，不取全量树。

为什么要有它：`tag_tree` 封顶 1000 条（`limit` 有效，不传默认 200、超过 1000 被夹到
1000），而 `total` 报真实值 1025，于是「取全量再比对」在标签过千后永远取不全。此前两个脚本
（`tagcheck`、`sop_gate`）都走「拉一次全树 + 发现截断再逐名 `tag_search` 补查」，
补查只能补回本卡那几个簇，兄弟清单仍是残缺的，还容易把「被截掉」误报成「没有」。

实测该工具**认 `prefix`**（按顶层收窄）：`{"prefix":"教育"}` → 17/17、
`{"prefix":"政策"}` → 64/64、`{"prefix":"AI"}` → 93/93，都是完整返回。也就是说
取不到的只有「不分范围地一次拉完」，切开就都取得全。

于是判定路改成按需取：一张卡通常只有 1–3 个顶层，逐个 `prefix` 取，既完整又不撞上限。
「全量」只在巡检与模糊改名时才有意义，那时逐顶层拼（顶层几十个，可接受）。

`depth` 参数实测无效（`{"depth":1}` 返回空树，顶层不单独成条），别试。
"""
from __future__ import annotations

import contextlib
import re
import sys
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from cli_util import finite_float, read_json_dict, write_json  # noqa: E402
from flomo_client import FlomoClient, tool_data  # noqa: E402

DEFAULT_LIMIT = 1000
SEARCH_LIMIT = 50

# 全角斜杠也是分隔符：写成 `AI／Agent` 时若只按半角切，会把整串当成顶层，
# 于是 prefix 取回空、写法重复也查不出来（实测服务端把两者当两个簇）。
_SLASH_RE = re.compile(r"[/／]")


def _belongs(name: str, top: str) -> bool:
    """标签名是否属于该顶层。

    prefix 的服务端语义未在文档里写明，实测按顶层过滤（且大小写敏感）；
    这里再本地过一遍，防止宽松前缀（如 `AI` 命中 `AIxyz/…`）把别的顶层混进兄弟清单。
    """
    return name == top or name.startswith(top + "/")


@dataclass
class TopSlice:
    """一个顶层下的采集结果。

    `total` 为 None 表示回包没给总数（无法判断是否取全，按未知处理，不假装完整）；
    `truncated` 只在能确定「返回条数 < 服务端总数」时为 True。
    """

    top: str
    names: list[str] = field(default_factory=list)
    total: int | None = None
    truncated: bool = False
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and not self.truncated and self.total is not None



# 标签树按顶层现采要 3–4 秒/顶层（单卡 1–3 个顶层即 10 秒以上），而标签簇几乎不
# 天天变：同一轮里十张卡、同一张卡改稿重跑，都会重复采同一批顶层。故按顶层落盘
# 缓存（两小时），命中即不再联网；TTL 到点自然重采，不做主动失效。
_CACHE_PATH = Path(__file__).resolve().parent.parent / ".workbuddy" / "tagtree_cache.json"
_CACHE_TTL = 7200  # 两小时：标签簇几乎不天天变，改标签时由 `invalidate_caches` 当场清空

# `tag_search` 的单次代价实测 3–6 秒（比文档注释里的 1–2 秒高一个档），而同一轮里
# 多张卡、同一张卡改稿重跑、闸门与查重两段都会按同样的词查同一批簇名。故再加一层
# 关键词级缓存：先内存（同进程内多卡共享），再落盘（两小时，跨命令）。
# 缓存变长之后，「刚建/刚改名的簇查不到」靠不靠 TTL 兜是站不住的：`tag_rename`
# 成功后由 `invalidate_caches()` 当场清空两层缓存，正确性不交给时间。
_SEARCH_CACHE_PATH = (Path(__file__).resolve().parent.parent
                      / ".workbuddy" / "tag_search_cache.json")
_SEARCH_CACHE_TTL = 7200
# 内存项同样带写入时间戳，按 `_SEARCH_CACHE_TTL` 过期；不能只在进程退出或
# `invalidate_caches()` 时清，否则长驻服务进程会无限期返回旧标签名。
_SEARCH_MEM: dict[tuple[str, int], tuple[list[str], float]] = {}
# 同一进程里 `collect()` 会并发取多个顶层，各自读整份缓存文件再写回会互相覆盖；
# 用锁把「读—改—写」串行化，跨进程仍由临时文件 + os.replace 保证不出现半截 JSON。
_CACHE_LOCK = threading.Lock()


def invalidate_caches() -> None:
    """清掉标签树与标签名两层缓存（`tag_rename` 成功后调用）。

    TTL 两小时，靠「等它过期」让新建/改名的簇可见是错的：这中间每一张卡都会把
    已存在的簇报成不存在（进而判成「须新建此二级」）。故改标签这一刻直接清盘。
    """
    with _CACHE_LOCK:
        _SEARCH_MEM.clear()
        for path in (_CACHE_PATH, _SEARCH_CACHE_PATH):
            with contextlib.suppress(OSError):
                path.unlink()


def _valid_names(raw) -> list[str] | None:
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        return None
    return list(raw)


def _cache_read(top: str):
    data = read_json_dict(_CACHE_PATH)
    if data is None:
        return None
    ent = data.get(top)
    if not isinstance(ent, dict):
        return None
    names = _valid_names(ent.get("names"))
    if names is None:
        return None
    total = ent.get("total")
    if total is not None and (isinstance(total, bool) or not isinstance(total, int) or total < 0):
        return None
    at = finite_float(ent.get("at"))
    if at is None or time.time() - at > _CACHE_TTL:
        return None
    return {"names": names, "total": total, "at": at}


def _cache_write(top: str, sl: TopSlice) -> None:
    with _CACHE_LOCK:
        data = read_json_dict(_CACHE_PATH)
        if data is None:
            data = {}
        now = time.time()
        clean: dict[str, dict] = {}
        for key, ent in data.items():
            if not isinstance(key, str) or not isinstance(ent, dict):
                continue
            at = finite_float(ent.get("at"))
            if at is None or now - at > _CACHE_TTL:
                continue
            if _valid_names(ent.get("names")) is None:
                continue
            total = ent.get("total")
            if total is not None and (isinstance(total, bool) or not isinstance(total, int)
                                      or total < 0):
                continue
            clean[key] = ent
        clean[top] = {"names": list(sl.names), "total": sl.total, "at": now}
        with contextlib.suppress(OSError):
            write_json(_CACHE_PATH, clean, indent=None)


def fetch_top(client, top: str, limit: int = DEFAULT_LIMIT) -> TopSlice:
    """取一个顶层下的全部标签路径（先看两小时内的落盘缓存，命中就不联网）。"""
    # 只给真客户端用缓存：用例里的假客户端是同一句 prefix 配不同回包，
    # 缓存一命中就把「这一层取不全」的用例变成「取全了」，测试当场失真。
    cache_on = isinstance(client, FlomoClient)
    hit = _cache_read(top) if cache_on else None
    if hit is not None:
        return TopSlice(top=top, names=list(hit.get("names") or []),
                        total=hit.get("total"), truncated=False)
    try:
        sc = tool_data(client.tool("tag_tree", {"prefix": top, "limit": limit}))
    except Exception as exc:  # noqa: BLE001 — 读不到≠空簇，交给调用方按 error 判
        return TopSlice(top=top, error=str(exc))
    raw = [str(t) for t in (sc.get("tags") or [])]
    total_raw = sc.get("total")
    total: int | None
    if total_raw is None:
        total = None
    else:
        if isinstance(total_raw, bool):
            return TopSlice(top=top, error=f"回包 total 无法解析（{total_raw!r}）")
        try:
            total = int(total_raw)
        except (TypeError, ValueError):
            return TopSlice(top=top, error=f"回包 total 无法解析（{total_raw!r}）")
        if total < 0:
            return TopSlice(top=top, error=f"回包 total 非法（{total_raw!r}）")
    # 截断按「服务端返回条数 vs 服务端总数」判，再本地过滤：过滤掉的属于别的顶层，
    # 若先过滤再比，宽松前缀会让每次都被误判成截断。
    truncated = total is not None and len(raw) < total
    sl = TopSlice(
        top=top,
        names=[t for t in raw if _belongs(t, top)],
        total=total,
        truncated=truncated,
    )
    if sl.ok and cache_on:
        _cache_write(top, sl)
    return sl


def _search_cache_read(key: tuple[str, int]):
    mem = _SEARCH_MEM.get(key)
    if mem is not None:
        names, at = mem
        if finite_float(at) is not None and time.time() - at <= _SEARCH_CACHE_TTL:
            return list(names)
        _SEARCH_MEM.pop(key, None)
    data = read_json_dict(_SEARCH_CACHE_PATH)
    if data is None:
        return None
    ent = data.get(f"{key[0]}|{key[1]}")
    if not isinstance(ent, dict):
        return None
    disk_names = _valid_names(ent.get("names"))
    disk_at = finite_float(ent.get("at"))
    if disk_names is None or disk_at is None or time.time() - disk_at > _SEARCH_CACHE_TTL:
        return None
    _SEARCH_MEM[key] = (list(disk_names), disk_at)
    return disk_names


def _search_cache_write(key: tuple[str, int], names: list[str]) -> None:
    with _CACHE_LOCK:
        now = time.time()
        _SEARCH_MEM[key] = (list(names), now)
        data = read_json_dict(_SEARCH_CACHE_PATH) or {}
        clean: dict[str, dict] = {}
        for k, v in data.items():
            if not isinstance(v, dict):
                continue
            at = finite_float(v.get("at"))
            if at is None or now - at > _SEARCH_CACHE_TTL:
                continue
            if _valid_names(v.get("names")) is None:
                continue
            clean[k] = v
        clean[f"{key[0]}|{key[1]}"] = {"names": list(names), "at": now}
        with contextlib.suppress(OSError):
            write_json(_SEARCH_CACHE_PATH, clean, indent=None)


def search_names(client, keyword: str, limit: int = SEARCH_LIMIT) -> list[str]:
    """按关键词搜标签名（子串匹配），返回命中的标签路径。

    只用来做两件事：跨顶层查同名写法、以及某个顶层取不到时逐名兜底。
    服务端单次上限 50 条，宽泛词只能取下界——不要拿它当全量枚举。

    真客户端命中两小时内的缓存即不联网（同轮多卡共享，见 `_SEARCH_CACHE_TTL`）；
    用例里的假客户端一律现查——同一句关键词配不同回包是常态，缓存会让用例失真。
    """
    key = (keyword, limit)
    cache_on = isinstance(client, FlomoClient)
    if cache_on:
        hit = _search_cache_read(key)
        if hit is not None:
            return hit
    try:
        sc = tool_data(client.tool("tag_search", {"keywords": keyword, "limit": limit}))
    except Exception:  # noqa: BLE001 — 搜不到就当没命中，缺的那部分由调用方按截断另判
        return []
    out: list[str] = []
    for t in (sc.get("tags") or []):
        name = t.get("name") if isinstance(t, dict) else str(t)
        if name:
            out.append(str(name))
    if cache_on:
        _search_cache_write(key, out)
    return out


@dataclass
class TagIndex:
    """一次核对/查重需要的标签集合，按顶层拼出来。"""

    slices: dict[str, TopSlice] = field(default_factory=dict)
    extra: list[str] = field(default_factory=list)  # 跨顶层同名补查到的

    def names(self) -> list[str]:
        seen: list[str] = []
        for sl in self.slices.values():
            for n in sl.names:
                if n not in seen:
                    seen.append(n)
        for n in self.extra:
            if n not in seen:
                seen.append(n)
        return seen

    def siblings_of(self, top: str) -> list[str]:
        return [n for n in self.names() if n.startswith(top + "/") and n.count("/") == 1]

    def problems(self) -> list[str]:
        """取不完整 / 取不到的顶层，供调用方据实说明覆盖范围。"""
        out = []
        for top, sl in self.slices.items():
            if sl.error:
                out.append(f"顶层「{top}」取不到（{sl.error}）——该簇的兄弟清单与存在性不可信")
            elif sl.truncated:
                out.append(
                    f"顶层「{top}」被服务端截断（返回 {len(sl.names)} / total {sl.total}）"
                    "——该簇的兄弟清单可能不全"
                )
            elif sl.total is None:
                out.append(f"顶层「{top}」回包缺 total，无法确认是否取全")
        return out


def collect_wanted(client, leaves: Sequence[str]) -> TagIndex:
    """按「本卡要用的簇名」取标签，簇已存在时不拉整个顶层。

    **为什么改这一层**：`tag_tree(prefix=…)` 一个顶层实测 12–39 秒（AI 117 条、
    产业 80 条这类大簇），一张卡挂 2–3 个顶层就是半分钟以上，而单条命令只有 90 秒。
    实际判定只需要知道「本卡那几个簇在不在、簇下有几个子簇」，用 `tag_search`（单次
    1–2 秒、上限 50 条）按簇名现查就够。

    需要整顶层的情形只有一种：**该簇不存在**时，要给「最相近的现有二级」提示。那时才
    `fetch_top` 取该顶层，代价只落在真正新建簇的卡上，日常更新卡不再付。
    """
    idx = TagIndex()
    for leaf in [x for x in dict.fromkeys(leaves) if x]:
        hits = search_names(client, leaf)
        if hits:
            idx.slices[leaf] = TopSlice(
                top=leaf, names=list(hits), total=len(hits),
                truncated=len(hits) >= SEARCH_LIMIT,
            )
            for h in hits:
                if h not in idx.extra:
                    idx.extra.append(h)
            continue
        # 簇名搜不到 → 可能是整簇不存在，也可能是写法只差全角斜杠/大小写。
        # 这一步先并进 extra，再按顶层取一次，给出同顶层的相近二级提示。
        idx.extra.extend(x for x in search_names(client, leaf.split("/")[-1])
                         if x not in idx.extra)
        # 顶层快照同样用 `tag_search(top)` 取（上限 50，1–2 秒），不拉整棵树：
        # 这里只要「顶层在不在 + 同顶层最相近的二级名」，50 条的下界够了；
        # 拉全树只为这一句提示再付 8–12 秒不划算。
        top = leaf.split("/")[0]
        if top not in idx.slices:
            hits = search_names(client, top)
            idx.slices[top] = TopSlice(top=top, names=list(hits), total=len(hits),
                                       truncated=len(hits) >= SEARCH_LIMIT)
            for h in hits:
                if h not in idx.extra:
                    idx.extra.append(h)
    return idx


def collect(client, tops: list[str], leaf_names: Sequence[str] = ()) -> TagIndex:
    """按顶层取标签；`leaf_names` 给的二级名各做一次跨顶层同名补查。

    跨顶层补查是 H18 的一条实证判据（`金融/宏观审慎` 撞过 `宏观/宏观审慎`）：
    同名的二级挂在两个顶层下是合法的，但只差写法的同名会分裂，必须能看见。
    只按顶层取时看不见别的顶层，所以对每个二级名单独搜一次。

    **prefix 大小写敏感、tag_search 不敏感**（实测：`{"prefix":"ai"}` 回 0 条，
    而搜 `ai` 能命中 `AI/…`）。所以 prefix 取回空时不能直接判「该顶层不存在」——
    用不敏感的 tag_search 再确认一次，否则 `#ai/新二级` 会被报成「顶层也不存在，
    须连同顶层一起新建」，等于把已有的簇连顶层重开一遍。

    反方向也一样：全角斜杠写成 `AI／Agent` 时 prefix 取不到任何东西，靠二级名
    `Agent` 的补查才能看见库里的 `AI/Agent`，进而判出「只差写法」。
    """
    idx = TagIndex()
    wanted = [t for t in dict.fromkeys(tops) if t]
    # 逐顶层串行时，一张卡挂 3 个顶层就是 3 × 9–14 秒；这几次读彼此独立，并发取即可。
    # 只读、幂等，并发安全；路数取 3（服务端同刻额度见 flomo_client.wait_turn）。
    slices: dict[str, TopSlice] = {}
    if len(wanted) <= 1:
        for top in wanted:
            slices[top] = fetch_top(client, top)
    else:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=3) as pool:
            for top, sl in zip(wanted, pool.map(lambda t: fetch_top(client, t), wanted), strict=True):
                slices[top] = sl
    for top in wanted:
        sl = slices[top]
        idx.slices[top] = sl
        if not sl.names and not sl.error:
            for hit in search_names(client, top):
                if hit not in idx.extra:
                    idx.extra.append(hit)
    for name in leaf_names:
        for hit in search_names(client, name):
            if hit not in idx.extra:
                idx.extra.append(hit)
    return idx


def split_tag(tag: str) -> tuple[str, str]:
    """`顶层/二级` → (顶层, 二级)；全角斜杠同样按分隔符处理。"""
    parts = _SLASH_RE.split(tag)
    if len(parts) < 2:
        return tag.strip(), ""
    return parts[0].strip(), "/".join(parts[1:]).strip()


def tops_of(tags) -> list[str]:
    out: list[str] = []
    for t in tags:
        top, _leaf = split_tag(t)
        if top and top not in out:
            out.append(top)
    return out


def leaf_names_of(tags) -> list[str]:
    out: list[str] = []
    for t in tags:
        _top, leaf = split_tag(t)
        if leaf and leaf not in out and "/" not in leaf:
            out.append(leaf)
    return out
