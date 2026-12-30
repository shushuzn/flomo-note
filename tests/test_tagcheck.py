#!/usr/bin/env python3
"""tagcheck.py 的离线回归用例（不联网）。"""

COVERS = ("tagcheck", "sop_gate", "tag_index")

import contextlib
import importlib.util
import io
import json
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


TC = _load("tagcheck", "tagcheck.py")
from cli_util import cli_entry as CLI_ENTRY

RESULTS = []


def check(label, ok, detail=""):
    RESULTS.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f"  <- {detail}"))


class FakeClient:
    def __init__(self, tags, total=None, search_tags=None, top_totals=None):
        self.tags = tags
        # 默认是同一份；截断场景可另给「树里没有、但 tag_search 能查到」的标签
        self.search_tags = tags if search_tags is None else search_tags
        self.total = len(tags) if total is None else total
        # 模拟「某个顶层自己也取不全」：{顶层: 服务端报的 total}
        self.top_totals = dict(top_totals or {})
        self.calls = []

    def init(self):
        pass

    def tree(self, prefix=None):
        """模拟服务端 tag_tree：带 prefix 时按顶层过滤（实测能完整返回该簇）。"""
        if prefix:
            scoped = [t for t in self.tags if t == prefix or t.startswith(prefix + "/")]
            return {"tags": scoped, "total": self.top_totals.get(prefix, len(scoped))}
        return {"tags": self.tags, "total": self.total}

    def tool(self, name, args=None):
        self.calls.append((name, dict(args or {})))
        if name == "tag_search":
            kw = (args or {}).get("keywords", "")
            limit = (args or {}).get("limit", 50)
            # 实测服务端标签搜索不区分大小写（搜 `ai` 能命中 `AI/…`），而 prefix 区分。
            return {"structuredContent": {"tags": [
                {"name": t} for t in self.search_tags if kw.lower() in t.lower()][:limit]}}
        return {"structuredContent": self.tree((args or {}).get("prefix"))}


def run(argv, client):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = TC.main(argv, client=client)
    return code, out.getvalue(), err.getvalue()


def run_cli(argv, client):
    """走真实入口：`main` 抛的 `UsageError` 由 `cli_entry` 渲染成一行提示 + 退出码。

    参数写错时**不冒 traceback** 是这条路的判据，所以必须经入口跑，不能直接调 `main`。
    """
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = CLI_ENTRY(lambda: TC.main(argv, client=client), errors=(TC.FlomoError,))
    return code, out.getvalue(), err.getvalue()


TAGS = ["AI", "AI/Agent", "AI/AgentHarness", "科技/测试"]


def test_existing_ok():
    code, out, _err = run(["--tags", "AI/Agent,科技/测试"], FakeClient(TAGS))
    check("已存在且两级：退出码 0", code == 0, code)
    check("已存在：给同顶层兄弟", "AI/AgentHarness" in out, out)
    check("标签树全量口径打印", "4 个" in out, out)


def test_missing_tag():
    code, out, _err = run(["--tags", "AI/不存在"], FakeClient(TAGS))
    check("缺失标签：退出码 2", code == 2, code)
    check("缺失标签：指出可新建二级", "该顶层存在" in out, out)


def test_missing_tag_leaf_only_tree():
    # 真实 tag_tree 只返回叶子「顶层/二级」，顶层不会单独成条。
    # 用例夹具若带裸顶层（如上 TAGS 里的 "AI"），这条误判就永远测不出来。
    leaf_only = ["AI/Agent", "AI/AgentHarness", "科技/测试"]
    code, out, _err = run(["--tags", "AI/不存在"], FakeClient(leaf_only))
    check("只有叶子标签时：缺失二级不误报顶层缺失", "该顶层存在" in out, out)
    check("只有叶子标签时：不提示连同顶层一起新建", "连同顶层一起新建" not in out, out)
    check("只有叶子标签时：退出码仍为 2", code == 2, code)


def test_three_levels():
    code, out, _err = run(["--tags", "AI/Agent/子级"], FakeClient(TAGS))
    check("三级标签：退出码 2", code == 2, code)
    check("三级标签：指出 H17", "严格两级" in out, out)


class ContentOnlyClient(FakeClient):
    """回包只在 `content[].text` 里（协议层允许，云端可能这样回）。

    此前 `load_tree` 只认 `structuredContent`，同一份数据它报「回包缺 total 字段」，
    而 `sop_gate` 的逐字段兜底能读出来——同一个回包两个结论，还错怪了标签树。
    """

    def tool(self, name, args=None):
        self.calls.append((name, dict(args or {})))
        if name == "tag_search":
            kw = (args or {}).get("keywords", "")
            return {"structuredContent": {"tags": [
                {"name": t} for t in self.search_tags if kw.lower() in t.lower()]}}
        inner = json.dumps(self.tree((args or {}).get("prefix")), ensure_ascii=False)
        return {"content": [{"type": "text", "text": inner}]}


def test_content_only_shape():
    client = ContentOnlyClient(TAGS)
    code, out, err = run(["--tags", "AI/Agent,科技/测试"], client)
    check("content[].text 形态：退出码 0（不再报缺 total）", code == 0, err)
    check("content[].text 形态：判定与 structuredContent 形态一致", out.count("✓") == 2, out)

    # 跨层对齐：同一个回包，tagcheck 与 sop_gate 必须给出同一个 total
    gate = _load("sop_gate", "sop_gate.py")
    # 注意两侧返回顺序不同：tagcheck 是 (tags, total)，sop_gate 是 (total, tags)
    t_tags, t_total, _trunc = TC.load_tree(ContentOnlyClient(TAGS), 2000)
    g_total, g_tags = gate._tag_tree_total_and_count(ContentOnlyClient(TAGS))
    check("同一回包：tagcheck 与 sop_gate 的 total 一致",
          t_total == g_total == len(TAGS), (t_total, g_total))
    check("同一回包：两侧标签集合一致", list(t_tags) == list(g_tags) or sorted(t_tags) == sorted(g_tags))

    # 宽容只给「回包形态」，不给「数据不全」：该顶层自己取不全时仍须阻塞
    cl = ContentOnlyClient(["AI/AgentHarness"], top_totals={"AI": 5}, search_tags=["AI/AgentHarness"])
    code, _out, err = run(["--tags", "AI/Agent"], cl)
    check("content 形态 + 顶层取不全：仍阻塞", code == 1 and "无法确认" in _out, (code, err))

    # 完全读不到：必须抛错，不能当成「标签树是空的」继续走
    class DeadClient:
        def tool(self, name, args=None):
            return {"isError": True, "content": [{"type": "text", "text": "token expired"}]}

    try:
        TC.load_tree(DeadClient(), 2000)
        raised = ""
    except Exception as e:  # noqa: BLE001 — 只断言抛了且说清原因
        raised = str(e)
    check("工具级错误：抛错并带出错误正文", "token expired" in raised, raised)


def test_full_tree_truncated_is_irrelevant():
    # 全库 1025 条、一次只回 1000 条是常态（服务端封顶）。判定路按顶层 prefix 取，
    # 该簇仍是完整的——所以「全库截断」不该再变成「无法确认」或「样本不全」的提示。
    client = FakeClient(["AI/Agent", "AI/AgentHarness", "科技/测试"], total=1025)
    code, out, _err = run(["--tags", "AI/Agent"], client)
    check("全库截断：判定仍为 0", code == 0, out)
    check("全库截断：不拿它当判定缺陷", "截断" not in out and "封顶" not in out, out)
    check("确实按顶层取过",
          any(a.get("prefix") == "AI" for n, a in client.calls if n == "tag_tree"), client.calls)


def test_top_slice_truncated_unverifiable():
    # 顶层自己都取不全（理论上该簇远小于 1000，但不赌）：不许退回「不存在，可新建」——
    # 那正是近义簇分裂的入口（H18）。退出码 1：结论不可信，须人工核对。
    client = FakeClient(["AI/AgentHarness"], top_totals={"AI": 5})
    code, out, _err = run(["--tags", "AI/确实不存在"], client)
    check("顶层取不全：退出码 1", code == 1, code)
    check("顶层取不全：不提示可新建", "可新建" not in out, out)
    check("顶层取不全：要求人工核对", "人工核对" in out, out)


def test_grep_truncated_warns():
    client = FakeClient(TAGS, total=5)
    code, out, _err = run(["--grep", "Agent"], client)
    check("grep 遇截断：退出码仍为 0", code == 0, code)
    check("grep 遇截断：明说只覆盖这些", "只覆盖" in out, out)


def test_grep_full_joins_tops():
    # --full：先拉一次，被截断则按顶层逐个 prefix 拼，拼出真全量再搜。
    client = FakeClient(TAGS, total=5)
    code, out, _err = run(["--grep", "Agent", "--full"], client)
    check("--full 退出码 0", code == 0, code)
    check("--full 逐顶层拼过",
          [a.get("prefix") for n, a in client.calls if n == "tag_tree"].count("AI") == 1,
          client.calls)
    check("--full 报了拼接过程", "逐个拼" in out, out)
    check("--full 结果含两个 Agent 相关标签",
          "AI/AgentHarness" in out and "AI/Agent" in out, out)


def test_hash_prefix_and_split():
    code, out, _err = run(["--tags", "#AI/Agent，科技/测试"], FakeClient(TAGS))
    check("去 # 前缀与全角逗号分隔", code == 0 and out.count("✓") == 2, out)


def test_tag_index_split_and_collect():
    # tag_index 是「按顶层现采」的实现层，判定路的正确性全压在它身上，单独认领。
    TI = sys.modules["tag_index"]
    check("顶层与二级按半角切", TI.split_tag("AI/Agent") == ("AI", "Agent"))
    check("全角斜杠同按分隔符切", TI.split_tag("AI／Agent") == ("AI", "Agent"))
    check("无斜杠时二级为空", TI.split_tag("科技") == ("科技", ""))
    check("tops_of 去重", TI.tops_of(["AI/a", "AI/b", "科技/c"]) == ["AI", "科技"])
    check("leaf_names_of 不取三级", TI.leaf_names_of(["AI/a", "AI/a/子"]) == ["a"])

    idx = TI.collect(FakeClient(TAGS), ["AI"], ["Agent"])
    check("按顶层取到本簇全部",
          sorted(idx.names()) == ["AI", "AI/Agent", "AI/AgentHarness"], idx.names())

    # prefix 大小写敏感、tag_search 不敏感（实测）：小写顶层取回空，靠补查救回，
    # 否则 `#ai/新二级` 会被判成「顶层也不存在」——把已有的簇连顶层重开一遍。
    low = TI.collect(FakeClient(TAGS), ["ai"], [])
    check("小写顶层靠搜索补回", "AI/Agent" in low.names(), low.names())

    # 顶层自己取不全时须报出来（判定方据此改判「无法确认」），不能静默当成完整
    short = TI.collect(FakeClient(["AI/Agent"], top_totals={"AI": 5}), ["AI"], [])
    check("顶层取不全被记为问题", any("截断" in p for p in short.problems()), short.problems())


def test_search_cache_memory_ttl():
    """内存标签搜索缓存与落盘同样按两小时过期，不能长驻进程无限期返回旧标签名。"""
    TI = sys.modules["tag_index"]
    tmp = Path(tempfile.mkdtemp())
    saved_path, saved_mem = TI._SEARCH_CACHE_PATH, dict(TI._SEARCH_MEM)
    try:
        TI._SEARCH_CACHE_PATH = tmp / "tag_search.json"
        TI._SEARCH_MEM.clear()
        key = ("词", 5)
        TI._SEARCH_MEM[key] = (["旧"], time.time() - TI._SEARCH_CACHE_TTL - 1)
        check("内存缓存超过 TTL 返回 None", TI._search_cache_read(key) is None)
        check("过期项从内存移除", key not in TI._SEARCH_MEM)

        now = time.time()
        TI._SEARCH_MEM[key] = (["新"], now)
        check("未过期内存缓存仍命中", TI._search_cache_read(key) == ["新"])

        TI._search_cache_write(key, ["写入"])
        ent = TI._SEARCH_MEM.get(key)
        check("内存缓存写入带时间戳",
              isinstance(ent, tuple) and len(ent) == 2 and ent[0] == ["写入"], type(ent))

        TI._SEARCH_MEM.clear()
        TI._SEARCH_CACHE_PATH.write_text(
            json.dumps({f"{key[0]}|{key[1]}": {"names": ["磁盘"], "at": now}}),
            encoding="utf-8")
        check("磁盘缓存加载进内存也带时间戳",
              TI._search_cache_read(key) == ["磁盘"]
              and isinstance(TI._SEARCH_MEM.get(key), tuple), TI._SEARCH_MEM.get(key))

        TI._SEARCH_MEM.clear()
        TI._SEARCH_CACHE_PATH.write_text(
            json.dumps({f"{key[0]}|{key[1]}": {
                "names": ["过期磁盘"], "at": now - TI._SEARCH_CACHE_TTL - 1}}),
            encoding="utf-8")
        check("过期磁盘缓存不加载进内存",
              TI._search_cache_read(key) is None and key not in TI._SEARCH_MEM,
              TI._SEARCH_MEM.get(key))
    finally:
        TI._SEARCH_CACHE_PATH = saved_path
        TI._SEARCH_MEM.clear()
        TI._SEARCH_MEM.update(saved_mem)
        shutil.rmtree(tmp, ignore_errors=True)


def test_cache_corrupt_shapes():
    """合法 JSON 但结构不对/时间戳坏/名字字段坏，一律按未命中并能在写入时自愈。"""
    TI = sys.modules["tag_index"]
    tmp = Path(tempfile.mkdtemp())
    saved_tree, saved_search, saved_mem = (
        TI._CACHE_PATH, TI._SEARCH_CACHE_PATH, dict(TI._SEARCH_MEM))
    try:
        TI._CACHE_PATH = tmp / "tagtree.json"
        TI._SEARCH_CACHE_PATH = tmp / "tag_search.json"
        TI._SEARCH_MEM.clear()
        tc, sc = TI._CACHE_PATH, TI._SEARCH_CACHE_PATH

        tc.write_text("[]", encoding="utf-8")
        check("标签树缓存根非对象按未命中", TI._cache_read("AI") is None)
        tc.write_text(json.dumps({"AI": []}), encoding="utf-8")
        check("标签树缓存条目非对象按未命中", TI._cache_read("AI") is None)
        tc.write_text(json.dumps({"AI": {"names": ["AI/Agent"], "total": 1, "at": "坏"}}),
                      encoding="utf-8")
        check("标签树缓存时间戳非数字按未命中", TI._cache_read("AI") is None)
        tc.write_text(json.dumps({"AI": {"names": "AI/Agent", "total": 1,
                                         "at": time.time()}}), encoding="utf-8")
        check("标签树缓存 names 非列表按未命中", TI._cache_read("AI") is None)
        tc.write_text(json.dumps({"AI": {"names": ["AI/Agent"], "total": "坏",
                                         "at": time.time()}}), encoding="utf-8")
        check("标签树缓存 total 非法按未命中", TI._cache_read("AI") is None)

        tc.write_text("[]", encoding="utf-8")
        TI._cache_write("AI", TI.TopSlice(top="AI", names=["AI/Agent"], total=1))
        data = json.loads(tc.read_text(encoding="utf-8"))
        check("坏根文件的缓存写入会自愈成对象", data.get("AI", {}).get("names") == ["AI/Agent"], data)

        now = time.time()
        tc.write_text(json.dumps({
            "BAD": {"names": [], "at": "坏"},
            "AI": {"names": ["AI/Agent"], "total": 1, "at": now},
        }), encoding="utf-8")
        TI._cache_write("科技", TI.TopSlice(top="科技", names=["科技/测试"], total=1))
        data = json.loads(tc.read_text(encoding="utf-8"))
        check("写缓存时清掉坏条目并保留好条目",
              "BAD" not in data and "AI" in data and "科技" in data, sorted(data))

        key = ("词", 5)
        sc.write_text("[]", encoding="utf-8")
        check("搜索缓存根非对象按未命中", TI._search_cache_read(key) is None)
        sc.write_text(json.dumps({f"{key[0]}|{key[1]}": {"names": ["x"], "at": "坏"}}),
                      encoding="utf-8")
        check("搜索缓存时间戳非数字按未命中", TI._search_cache_read(key) is None)
        sc.write_text(json.dumps({f"{key[0]}|{key[1]}": {"names": "x", "at": now}}),
                      encoding="utf-8")
        check("搜索缓存 names 非列表按未命中", TI._search_cache_read(key) is None)
        sc.write_text("[]", encoding="utf-8")
        TI._search_cache_write(key, ["新"])
        data = json.loads(sc.read_text(encoding="utf-8"))
        check("搜索缓存坏文件写入会自愈", data.get(f"{key[0]}|{key[1]}", {}).get("names") == ["新"], data)

        class BadTotalClient(FakeClient):
            def tree(self, prefix=None):
                return {"tags": ["AI/Agent"], "total": "坏"}

        sl = TI.fetch_top(BadTotalClient(["AI/Agent"]), "AI")
        check("回包 total 无法解析不崩、记为取不到",
              bool(sl.error) and "total" in sl.error and not sl.ok, sl)
        class NegativeTotalClient(FakeClient):
            def tree(self, prefix=None):
                return {"tags": ["AI/Agent"], "total": -1}

        sl2 = TI.fetch_top(NegativeTotalClient(["AI/Agent"]), "AI")
        check("回包 total 为负数不崩、记为取不到", bool(sl2.error) and not sl2.ok, sl2)
    finally:
        TI._CACHE_PATH, TI._SEARCH_CACHE_PATH = saved_tree, saved_search
        TI._SEARCH_MEM.clear()
        TI._SEARCH_MEM.update(saved_mem)
        shutil.rmtree(tmp, ignore_errors=True)


def test_cache_concurrent_writes():
    """并发取多个顶层时，缓存读改写串行化，不能互相覆盖只剩最后一个。"""
    TI = sys.modules["tag_index"]
    tmp = Path(tempfile.mkdtemp())
    saved_tree = TI._CACHE_PATH
    try:
        TI._CACHE_PATH = tmp / "tagtree.json"
        tops = [f"T{i}" for i in range(16)]

        def write_one(top):
            TI._cache_write(top, TI.TopSlice(top=top, names=[f"{top}/a"], total=1))

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(write_one, tops))
        data = json.loads(TI._CACHE_PATH.read_text(encoding="utf-8"))
        check("并发写标签树缓存不丢顶层", set(tops) <= set(data), sorted(data))
    finally:
        TI._CACHE_PATH = saved_tree
        shutil.rmtree(tmp, ignore_errors=True)


def test_grep_lists_matches():
    code, out, _err = run(["--grep", "Agent|测试"], FakeClient(TAGS))
    check("--grep 命中：退出码 0", code == 0, code)
    check("--grep 列出匹配标签", "AI/AgentHarness" in out and "科技/测试" in out, out)
    check("--grep 明确标为匹配清单", "[匹配]" in out, out)


def test_grep_no_hit():
    code, out, _err = run(["--grep", "根本不存在的词"], FakeClient(TAGS))
    check("--grep 无命中：退出码 0（搜不到不是失败）", code == 0, code)
    check("--grep 无命中：提示按 H18 判，不据搜不到就建簇", "H18" in out, out)


def test_grep_with_tags():
    code, out, _err = run(["--grep", "AI", "--tags", "AI/不存在"], FakeClient(TAGS))
    check("--grep 与 --tags 并存：两段都输出", "[匹配]" in out and "不存在" in out, out)
    check("--grep 与 --tags 并存：退出码仍按标签判定", code == 2, code)


def test_written_differently():
    # 判据与第 ⑧ 步闸门同一份（memo_util.tag_key）。此前这里没有这一项，
    # `AI / Agent` 被判成「不存在，可直接新建此二级」——定标签的工具亲手把人
    # 引向新建近义簇，只在写前闸门才被拦下。三档都属「确定是错」，一律拦。
    for label, tag in [("斜杠两侧空格", "AI / Agent"), ("全角斜杠", "AI／Agent"),
                       ("大小写", "ai/agent")]:
        code, out, _err = run(["--tags", tag], FakeClient(TAGS))
        check(f"写法重复（{label}）：退出码 2", code == 2, code)
        check(f"写法重复（{label}）：点出树里的写法",
              "与现有「AI/Agent」" in out and "只差空白" in out, out)
        check(f"写法重复（{label}）：不再建议新建", "可直接新建" not in out, out)


def test_fullwidth_slash_not_depth_error():
    # 全角斜杠会让层级判定失败。先判写法重复再判层级，否则报「层级不合规」
    # 会把人引向「改格式」，而真正该做的是改回树里那个写法。
    _code, out, _err = run(["--tags", "AI／Agent"], FakeClient(TAGS))
    check("全角斜杠：报写法重复而非层级不合规", "层级不合规" not in out, out)


def test_case_only_top_exists():
    # 顶层名大小写不同、二级是新的：顶层存在性必须按键比，逐字比会报
    # 「该顶层也不存在，须连同顶层一起新建」——把已有的顶层重开一遍。
    _code, out, _err = run(["--tags", "ai/新二级"], FakeClient(TAGS))
    check("大小写不同的顶层：仍判为该顶层存在", "该顶层存在" in out, out)
    check("大小写不同的顶层：不提示连同顶层一起新建",
          "连同顶层一起新建" not in out, out)


def test_bad_limit():
    for raw in ("abc", "0", "-3", "2.5"):
        code, _out, err = run_cli(["--tags", "AI/Agent", "--limit", raw], FakeClient(TAGS))
        check(f"--limit {raw}：退出码 2", code == 2, code)
        check(f"--limit {raw}：一行提示、不冒 traceback",
              err.startswith("[失败] --limit") and "Traceback" not in err, err)


def test_duplicate_flag():
    # 重复给同一选项时后者会静默覆盖前者（只核了最后一个），而漏核正是本脚本要防的。
    # 参数错误一律由入口渲染（`main` 不再自己打印），故这条路要走 run_cli。
    code, _out, err = run_cli(["--tags", "AI/Agent", "--tags", "科技/测试"], FakeClient(TAGS))
    check("重复 --tags：退出码 2", code == 2, code)
    check("重复 --tags：点明只能给一次", "只能给一次" in err, err)


def test_empty_grep():
    # 空正则会命中全部标签，打出的「命中 N 个」不构成任何证据。
    code, _out, err = run_cli(["--grep", ""], FakeClient(TAGS))
    check("空 --grep：退出码 2", code == 2, code)
    check("空 --grep：说明空正则命中全部", "空正则" in err, err)


def test_missing_value_and_unknown():
    # `--tags` 落在末尾时，旧实现报「未知参数：--tags」——用户以为选项名写错、去翻文档，
    # 而事实只是漏了值。两种错误的修法不同，不能共用一句提示。
    for argv, want in [(["--tags"], "缺少参数值"),
                       (["--tags", "--grep", "x"], "缺少参数值"),
                       (["--tags", "AI/Agent", "--bogus"], "未知参数"),
                       (["AI/Agent"], "多余的参数")]:
        code, _out, err = run_cli(argv, FakeClient(TAGS))
        check(f"用法错（{' '.join(argv)}）：退出码 2", code == 2, code)
        check(f"用法错（{' '.join(argv)}）：提示含「{want}」", want in err, err)


if __name__ == "__main__":
    for fn in (test_existing_ok, test_missing_tag, test_missing_tag_leaf_only_tree,
               test_three_levels, test_full_tree_truncated_is_irrelevant,
               test_top_slice_truncated_unverifiable,
               test_grep_truncated_warns, test_grep_full_joins_tops, test_hash_prefix_and_split,
               test_content_only_shape, test_tag_index_split_and_collect,
               test_search_cache_memory_ttl, test_cache_corrupt_shapes,
               test_cache_concurrent_writes, test_grep_lists_matches, test_grep_no_hit, test_grep_with_tags,
               test_written_differently, test_fullwidth_slash_not_depth_error,
               test_case_only_top_exists, test_bad_limit, test_duplicate_flag,
               test_empty_grep, test_missing_value_and_unknown):
        fn()
    ok = all(RESULTS)
    print(f"\n{'全部通过' if ok else '存在失败'}（{len(RESULTS)} 项）")
    sys.exit(0 if ok else 1)
