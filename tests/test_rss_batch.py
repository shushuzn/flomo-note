"""rss_batch 的回归用例（离线，不起服务、不联网）。

rss_batch 把「一次 N 条、处理前先拉取」固化成机制：prepare 拉取→取未读→抓
正文→写 manifest，done 按 manifest 标记已读。本文件钉住四件容易静默出错的事：

① prepare 默认必须拉取（未读保留期只有 7 天，拿旧快照会让条目没见到就过期），
  `--no-fetch` 是显式跳过而不是默认行为；
② 抓取失败的条目在 manifest 里 fetched=false 且 prepare 退出码非 0——否则
  一个源挂了会被当成「这条处理完了」；
③ done 只标记 manifest 里点到的那些，不能整库乱标；
④ done 的键（编号/链接）在 manifest 里找不到时报错，不静默跳过。

全部离线：进程内替换 `_run` 与 `_fetch_once`，不真起子进程、不联网。
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "rss_batch.py"
sys.path.insert(0, str(ROOT / "scripts"))

import rss_store


def _load():
    spec = importlib.util.spec_from_file_location("rss_batch", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RB = _load()
COVERS = ("rss_batch",)

RESULTS = []


def check(label, ok, detail=""):
    RESULTS.append(ok)
    line = f"{'PASS' if ok else 'FAIL'}  {label}"
    if not ok and detail:
        line += f"\n      {detail}"
    print(line)


class BatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rss_batch_test_")
        self.db_path = Path(self.tmp) / "feeds.db"
        self.conn = rss_store.connect(self.db_path)
        self.manifest = Path(self.tmp) / "manifest.json"
        self.pulls = 0
        self.fetch_ok = True
        self.fail_links = set()
        self._orig_run = RB._run
        self._orig_fetch = RB._fetch_once
        RB._run = self._fake_run
        RB._fetch_once = self._fake_fetch

    def tearDown(self):
        RB._run = self._orig_run
        RB._fetch_once = self._orig_fetch
        self.conn.close()

    def _fake_run(self, cmd, timeout=300):
        """顶掉 rss_fetch 子进程：只计数，返回成功。"""
        self.pulls += 1
        return 0, "[入库] 合计新增 0、重复 0\n[清理] 删除 0 条\n", ""

    def _fake_fetch(self, url):
        if not self.fetch_ok or url in self.fail_links:
            return False, "", "连接失败"
        local = Path(self.tmp) / f"article_{abs(hash(url)) % 99999}.txt"
        local.write_text("正文", encoding="utf-8")
        return True, str(local), f"标题-{url.rsplit('/', 1)[-1]}"

    def _add(self, link, title="标题"):
        rss_store.add_items(self.conn, "http://feed/x",
                            [{"title": title, "link": link}])
        return link

    def _prepare(self, *extra):
        argv = ["prepare", "--db", str(self.db_path), "--manifest", str(self.manifest),
                *extra]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = RB.main(argv)
        return code, out.getvalue(), err.getvalue()

    def _done(self, *keys):
        argv = ["done", "--db", str(self.db_path), "--manifest", str(self.manifest),
                *keys]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = RB.main(argv)
        return code, out.getvalue(), err.getvalue()

    def _fetch_out(self, added):
        return f"[入库] 合计新增 {added}、重复 0；库内 {added} 条（未读 {added}）\n[清理] 删除 0 条\n"

    def test_newly_added_parses_count(self):
        self.assertEqual(RB._newly_added(self._fetch_out(36)), 36)
        self.assertEqual(RB._newly_added(self._fetch_out(0)), 0)

    def test_newly_added_unparsable_is_none(self):
        # 取不到不能当成 0：那会让「输出格式变了」和「本轮真没新货」表现一致
        self.assertIsNone(RB._newly_added("没有这一行"))

    def test_batch_size_follows_fresh(self):
        opts = {"size": None, "max_size": 100}
        self.assertEqual(RB._batch_size(opts, 36), 36)

    def test_batch_size_capped_at_max(self):
        opts = {"size": None, "max_size": 100}
        self.assertEqual(RB._batch_size(opts, 260), 100)
        opts2 = {"size": None, "max_size": 20}
        self.assertEqual(RB._batch_size(opts2, 36), 20)

    def test_batch_size_explicit_size_wins(self):
        opts = {"size": 7, "max_size": 100}
        self.assertEqual(RB._batch_size(opts, 36), 7)

    def test_batch_size_unparsable_falls_back_to_max(self):
        opts = {"size": None, "max_size": 100}
        self.assertEqual(RB._batch_size(opts, None), 100)

    def test_zero_fresh_prepares_nothing(self):
        self._add("http://a/1")
        code, _out, _err = self._prepare("--size", "5", "--no-fetch")
        self.assertEqual(code, 0)

    def test_prepare_writes_manifest(self):
        for i in range(3):
            self._add(f"http://a/{i}", f"条目{i}")
        code, out, _ = self._prepare("--size", "3", "--no-fetch")
        check("prepare 退出码 0", code == 0, out[-200:])
        check("manifest 已写", self.manifest.exists())
        data = json.loads(self.manifest.read_text(encoding="utf-8"))
        check("manifest 条数等于 size", len(data["items"]) == 3, data.get("size"))
        check("manifest 带 prepared_at", bool(data.get("prepared_at")))
        check("manifest 条目带链接", all(i.get("link") for i in data["items"]))
        check("manifest 记录本地正文路径", all(i.get("local") for i in data["items"]))

    def test_prepare_respects_size(self):
        for i in range(5):
            self._add(f"http://a/{i}")
        self._prepare("--size", "2", "--no-fetch")
        data = json.loads(self.manifest.read_text(encoding="utf-8"))
        check("只取 size 条", len(data["items"]) == 2, len(data["items"]))

    def test_prepare_fetches_by_default(self):
        self._add("http://a/1")
        self._prepare("--size", "1")
        check("默认调用了拉取", self.pulls == 1, self.pulls)

    def test_prepare_no_fetch_skips_pull(self):
        self._add("http://a/1")
        self._prepare("--size", "1", "--no-fetch")
        check("--no-fetch 不拉取", self.pulls == 0, self.pulls)

    def test_prepare_failed_fetch_marks_and_fails(self):
        self._add("http://a/1")
        self.fetch_ok = False
        code, _out, err = self._prepare("--size", "1", "--no-fetch")
        data = json.loads(self.manifest.read_text(encoding="utf-8"))
        check("失败条目 fetched=false", data["items"][0]["fetched"] is False, data)
        check("有失败时退出码非 0", code != 0, code)
        check("stderr 提示勿标记", "不要标记" in err, err[:160])

    def test_done_marks_only_listed(self):
        for i in range(3):
            self._add(f"http://a/{i}")
        self._prepare("--size", "3", "--no-fetch")
        code, _out, _err = self._done("1")
        check("done 退出码 0", code == 0)
        counts = rss_store.counts(self.conn)
        check("只标记 1 条", counts["read"] == 1, counts)

    def test_done_all_marks_whole_batch(self):
        for i in range(3):
            self._add(f"http://a/{i}")
        self._prepare("--size", "3", "--no-fetch")
        self._done("all")
        counts = rss_store.counts(self.conn)
        check("all 标记整批", counts["read"] == 3 and counts["unread"] == 0, counts)

    def test_done_all_skips_failed_fetch(self):
        self._add("http://a/1")
        self._add("http://a/2")
        self.fail_links = {"http://a/1"}
        code, _out, _err = self._prepare("--size", "2", "--no-fetch")
        check("有一条抓取失败时 prepare 非 0", code != 0, code)
        data = json.loads(self.manifest.read_text(encoding="utf-8"))
        failed = next(i for i in data["items"] if i["fetched"] is False)
        code2, _out2, err2 = self._done("all")
        counts = rss_store.counts(self.conn)
        check("done all 只标记抓取成功的条目",
              counts["read"] == 1 and counts["unread"] == 1, counts)
        check("done all 有失败条目时返回非 0 并提示", code2 != 0 and "抓取失败" in err2,
              f"{code2} {err2[:120]}")
        code3, _out3, err3 = self._done(str(failed["n"]))
        counts3 = rss_store.counts(self.conn)
        check("显式标记 fetched=false 条目被拒绝",
              code3 != 0 and counts3["unread"] == 1 and "不能标记已读" in err3,
              f"{code3} {counts3} {err3[:120]}")

    def test_done_accepts_link_as_key(self):
        self._add("http://a/7")
        self._prepare("--size", "1", "--no-fetch")
        code, _out, _err = self._done("http://a/7")
        check("链接作键可标记",
              code == 0 and rss_store.counts(self.conn)["read"] == 1)

    def test_done_unknown_key_fails(self):
        self._add("http://a/1")
        self._prepare("--size", "1", "--no-fetch")
        code, _out, err = self._done("99")
        check("未知编号报错", code != 0 and "找不到" in err, err[:160])

    def test_done_without_manifest_fails(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = RB.main(["done", "all", "--db", str(self.db_path),
                            "--manifest", str(Path(self.tmp) / "nope.json")])
        check("manifest 缺失报错", code != 0 and "不存在" in err.getvalue(),
              err.getvalue()[:160])

    def test_missing_subcommand_fails(self):
        raised = False
        try:
            RB.main([])
        except Exception:  # noqa: BLE001 — 用例只关心「抛没抛」，不关心类型
            raised = True
        check("缺子命令抛错", raised)


def main():
    suite = unittest.TestLoader().loadTestsFromTestCase(BatchTest)
    result = unittest.TextTestRunner(verbosity=0).run(suite)
    ok = all(RESULTS) and result.wasSuccessful()
    print(f"\n{'全部通过' if ok else '存在失败'}（{len(RESULTS)} 项）")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
