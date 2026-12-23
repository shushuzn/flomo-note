#!/usr/bin/env python3
"""sni_fetch.py 的解析层回归用例（离线，不联网、不建连）。

这个脚本平时跑不通没关系（它专治 SNI 阻断），但它的**解析层**必须一直是对的：
取回的正文要经过 chunked 解码与响应头解析才落到文件，解错的表现不是报错，
而是「落盘了一个看起来很正常的短文件」——比失败更难发现。

覆盖：
  - chunked 正常多块；块扩展（`4;ext=1`）不参与长度解析；终止块即停；
  - 声明长度大于实际剩余字节时**返回已解部分**，不补齐、不装作完整
    （旧写法按声明长度切片会静默取半截并照样报成功）；
  - 响应头解析大小写不敏感，值里含冒号时只切第一个冒号（Location 里全是冒号）。

用法：python tests/test_sni_fetch.py   退出码 0=全过，1=有失败。
"""

COVERS = ("sni_fetch",)

import importlib.util
import ssl
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(HERE))

_spec = importlib.util.spec_from_file_location("sni_fetch_mod", HERE / "sni_fetch.py")
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)

RESULTS = []


def check(label, cond, actual=None):
    RESULTS.append(bool(cond))
    tail = "" if cond or actual is None else f"  实际={actual!r}"
    print(f"{'PASS' if cond else 'FAIL'}  {label}{tail}")


def run_cases():
    # 1) 正常多块
    body = b"4\r\nWiki\r\n5\r\npedia\r\n0\r\n\r\n"
    check("多块 chunked 拼回完整正文", S._dechunk(body) == b"Wikipedia", S._dechunk(body))

    # 2) 块扩展（chunk extension）不参与长度解析
    with_ext = b"4;ext=1\r\nWiki\r\n0\r\n\r\n"
    check("块扩展被忽略", S._dechunk(with_ext) == b"Wiki", S._dechunk(with_ext))

    # 3) 声明长度大于实际：返回已得部分，不补齐、不假装完整
    truncated = b"10\r\nabc\r\n0\r\n\r\n"
    got = S._dechunk(truncated)
    check("截断时返回实际已得字节（不按声明长度补齐）", got == b"abc\r\n0\r\n\r\n", got)
    check("截断时长度不被凑成声明值", len(got) != 16, len(got))

    # 4) 没有长度行：直接收尾，不抛
    check("无长度行返回空而不抛", S._dechunk(b"garbage") == b"", S._dechunk(b"garbage"))
    check("长度行非十六进制返回已解部分", S._dechunk(b"zz\r\nabc") == b"", S._dechunk(b"zz\r\nabc"))

    # 5) 响应头
    head = "HTTP/1.1 302 Found\r\nContent-Type: text/html\r\nLocation: https://x.test/a?b=1"
    check("响应头大小写不敏感", S._header(head, "content-type") == "text/html",
          S._header(head, "content-type"))
    check("值里的冒号不被切开", S._header(head, "location") == "https://x.test/a?b=1",
          S._header(head, "location"))
    check("缺失的头返回 None", S._header(head, "content-length") is None,
          S._header(head, "content-length"))
    check("不误命中前缀相同的头名", S._header(head, "content") is None,
          S._header(head, "content"))

    # 6) strict 模式识别截断/畸形，fetch_once 与 sni_fetch 不得把短文件落盘
    for label, data in [
        ("数据块截断", truncated),
        ("缺块长度行", b"4\r\nWiki"),
        ("非法块长度", b"zz\r\nabc"),
        ("缺终止空行", b"4\r\nWiki\r\n0\r\n"),
    ]:
        try:
            S._dechunk(data, strict=True)
            ok = False
        except S.FetchError:
            ok = True
        check(f"strict 拒绝{label}", ok)

    check("strict 正常响应仍能解出正文",
          S._dechunk(body, strict=True) == b"Wikipedia", S._dechunk(body, strict=True))

    # 7) TLS 校验默认开启（对 SNI 主机名校验），不得静默 CERT_NONE
    captured = {}

    class _FakeSS:
        def __init__(self, payload):
            self.payload = payload
            self.sent = b""

        def send(self, data):
            self.sent += data

        def recv(self, n):
            out, self.payload = self.payload, b""
            return out

        def close(self):
            pass

    class _FakeRaw:
        def close(self):
            pass

    class _FakeCtx:
        check_hostname = True
        verify_mode = ssl.CERT_REQUIRED

        def wrap_socket(self, raw, server_hostname=None):
            captured["sni"] = server_hostname
            captured["ctx"] = self
            return _FakeSS(captured["response"])

    class _FakeSSL:
        @staticmethod
        def create_default_context():
            return _FakeCtx()

    orig_ssl, orig_create = S.ssl, S.socket.create_connection
    S.ssl = _FakeSSL()
    S.socket.create_connection = lambda *a, **k: _FakeRaw()
    try:
        captured["response"] = (
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
            b"4\r\nWiki\r\n0\r\n\r\n"
        )
        code, _head, got = S.fetch_once("https://example.com/a", "127.0.0.1", "www.bing.com")
        check("TLS 校验保持默认安全值",
              captured["ctx"].check_hostname is True
              and captured["ctx"].verify_mode == ssl.CERT_REQUIRED)
        check("SNI 仍按指定主机名发送", captured.get("sni") == "www.bing.com", captured.get("sni"))
        check("fetch_once 正常 chunked 返回完整正文", code == 200 and got == b"Wiki", got)

        captured["response"] = (
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n10\r\nabc"
        )
        try:
            S.fetch_once("https://example.com/a", "127.0.0.1", "www.bing.com")
            raised = False
        except S.FetchError:
            raised = True
        check("fetch_once 拒绝截断的 chunked 响应", raised)
    finally:
        S.ssl, S.socket.create_connection = orig_ssl, orig_create

    # 8) fetch_once 抛错时 sni_fetch 不落盘
    out_path = Path(tempfile.mkdtemp()) / "short.bin"
    orig_fetch_once, orig_dns = S.fetch_once, S.socket.gethostbyname
    S.fetch_once = lambda *a, **k: (_ for _ in ()).throw(S.FetchError("chunked 截断"))
    S.socket.gethostbyname = lambda host: "127.0.0.1"
    try:
        rc = S.sni_fetch("https://example.com/a", str(out_path))
    finally:
        S.fetch_once, S.socket.gethostbyname = orig_fetch_once, orig_dns
    check("fetch_once 抛错时 sni_fetch 返回失败", rc == 1, rc)
    check("失败时没有落盘（不留短文件）", not out_path.exists())


if __name__ == "__main__":
    run_cases()
    print("---")
    ok = all(RESULTS)
    print(f"{'全部通过' if ok else '存在失败用例'}（{len(RESULTS)} 项）")
    sys.exit(0 if ok else 1)
