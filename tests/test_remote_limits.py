from __future__ import annotations

import email.message
import http.server
import io
import json
import threading
import time
import urllib.error
import urllib.request
import urllib.response

import pytest

from llmstxt_lint.cli import main
from llmstxt_lint.remote import check_links


class _FakeResponse:
    def __init__(self, body: bytes = b"", status: int | None = 200, charset: str = "utf-8") -> None:
        self._buf = io.BytesIO(body)
        self.status = status
        self._charset = charset

    class _Headers:
        def __init__(self, charset: str) -> None:
            self._charset = charset

        def get_content_charset(self) -> str:
            return self._charset

    @property
    def headers(self):
        return self._Headers(self._charset)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _make_server(robots_body: bytes | None, status_map: dict[str, int] | None = None, delay: float = 0.0):
    status_map = status_map or {}
    state_lock = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _handle(self, body: bool = True):
            with state_lock:
                server.requests.append((self.command, self.path))
                server.active += 1
                if server.active > server.max_active:
                    server.max_active = server.active
            try:
                if delay > 0 and self.path != "/robots.txt":
                    time.sleep(delay)
                if self.path == "/robots.txt":
                    if robots_body is None:
                        self.send_response(404)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.end_headers()
                    if body:
                        self.wfile.write(robots_body)
                    return
                code = status_map.get(self.path, 200)
                self.send_response(code)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                if body and code < 400:
                    self.wfile.write(b"ok")
            finally:
                with state_lock:
                    server.active -= 1

        def do_GET(self):
            self._handle(body=True)

        def do_HEAD(self):
            self._handle(body=False)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.requests = []  # type: ignore[attr-defined]
    server.active = 0  # type: ignore[attr-defined]
    server.max_active = 0  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def test_per_host_concurrency_cap_and_cross_host_fairness():
    lock = threading.Lock()
    active: dict[str, int] = {}
    max_active: dict[str, int] = {}
    done_order: list[str] = []
    slow_gate = threading.Event()

    def status(url: str, timeout: float) -> str | None:
        host = url.split("/")[2]
        with lock:
            active[host] = active.get(host, 0) + 1
            max_active[host] = max(max_active.get(host, 0), active[host])
        try:
            if host == "slow.example":
                slow_gate.wait(timeout=1.0)
            else:
                time.sleep(0.01)
            with lock:
                done_order.append(host)
            return None
        finally:
            with lock:
                active[host] -= 1

    lines = ["# Docs", "", "> summary", "", "## Links", ""]
    lines += [f"- [s{i}](https://slow.example/p{i})" for i in range(6)]
    lines += [f"- [f{i}](https://fast.example/p{i})" for i in range(4)]

    def watcher():
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with lock:
                if done_order.count("fast.example") == 4:
                    slow_gate.set()
                    return
            time.sleep(0.005)
        slow_gate.set()

    t = threading.Thread(target=watcher, daemon=True)
    t.start()

    issues = check_links("\n".join(lines), concurrency=6, per_host_concurrency=2, status=status)
    assert issues == []
    assert max_active["slow.example"] == 2
    assert max_active["fast.example"] <= 2
    assert done_order[:4] == ["fast.example"] * 4


def test_per_host_concurrency_via_cli_local_server(tmp_path):
    srv = _make_server(robots_body=None, delay=0.04)
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        doc = tmp_path / "llms.txt"
        links = "\n".join(f"- [p{i}]({base}/p{i})" for i in range(8))
        doc.write_text(f"# T\n\n> s\n\n## D\n\n{links}\n", encoding="utf-8")

        rc = main([str(doc), "--check-links", "--concurrency", "8", "--per-host-concurrency", "2"])
        assert rc == 0
        assert srv.max_active <= 2  # type: ignore[attr-defined]
        assert len(srv.requests) == 8  # type: ignore[attr-defined]
    finally:
        srv.shutdown()
        srv.server_close()


def test_per_host_delay_rate_limits_same_host_not_other_hosts():
    lock = threading.Lock()
    times: dict[str, list[float]] = {}

    def status(url: str, timeout: float) -> str | None:
        host = url.split("/")[2]
        now = time.monotonic()
        with lock:
            times.setdefault(host, []).append(now)
        return None

    text = "\n".join([
        "- [a1](https://a.example/1)",
        "- [a2](https://a.example/2)",
        "- [a3](https://a.example/3)",
        "- [b1](https://b.example/1)",
    ])
    issues = check_links(text, concurrency=4, per_host_concurrency=2, per_host_delay=0.06, status=status)
    assert issues == []
    a_times = sorted(times["a.example"])
    assert len(a_times) == 3
    assert a_times[1] - a_times[0] >= 0.05
    assert a_times[2] - a_times[1] >= 0.05
    assert len(times["b.example"]) == 1


def test_respect_robots_local_server_caches_and_warns_without_broken_error(tmp_path, capsys):
    robots = b"User-agent: *\nAllow: /private/ok.md\nDisallow: /private/\n"
    srv = _make_server(robots_body=robots, status_map={"/missing": 404})
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        doc = tmp_path / "llms.txt"
        doc.write_text(
            "# Site\n\n> s\n\n## Docs\n\n"
            f"- [ok]({base}/docs)\n"
            f"- [secret]({base}/private/secret)\n"
            f"- [allowed]({base}/private/ok.md)\n"
            f"- [gone]({base}/missing)\n",
            encoding="utf-8",
        )
        rc = main([str(doc), "--check-links", "--respect-robots", "--format", "json"])
        out = json.loads(capsys.readouterr().out)[str(doc)]
        assert rc == 1
        assert [(i["line"], i["rule"], i["severity"]) for i in out] == [
            (8, "robots-disallowed", "warning"),
            (10, "broken-link", "error"),
        ]
        paths = [p for _, p in srv.requests]  # type: ignore[attr-defined]
        assert paths.count("/robots.txt") == 1
        assert "/private/secret" not in paths
        assert "/private/ok.md" in paths
        assert "/docs" in paths
    finally:
        srv.shutdown()
        srv.server_close()


def test_respect_robots_only_disallowed_exits_zero_unless_strict_and_supports_ignore(tmp_path):
    robots = b"User-agent: *\nDisallow: /blocked\n"
    srv = _make_server(robots_body=robots)
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        doc = tmp_path / "llms.txt"
        doc.write_text(
            f"# Site\n\n> s\n\n## Docs\n\n- [ok]({base}/ok)\n- [blocked]({base}/blocked)\n",
            encoding="utf-8",
        )
        assert main([str(doc), "--check-links", "--respect-robots"]) == 0
        assert main([str(doc), "--check-links", "--respect-robots", "--strict"]) == 1
        assert main([str(doc), "--check-links", "--respect-robots", "--strict", "--ignore", "robots-disallowed"]) == 0
    finally:
        srv.shutdown()
        srv.server_close()


def test_respect_robots_sarif_output(tmp_path, capsys):
    srv = _make_server(robots_body=b"User-agent: *\nDisallow: /blocked\n")
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        doc = tmp_path / "llms.txt"
        doc.write_text(f"# Site\n\n> s\n\n## Docs\n\n- [blocked]({base}/blocked)\n", encoding="utf-8")
        assert main([str(doc), "--check-links", "--respect-robots", "--format", "sarif"]) == 0
        sarif = json.loads(capsys.readouterr().out)
        run = sarif["runs"][0]
        assert [r["id"] for r in run["tool"]["driver"]["rules"]] == ["robots-disallowed"]
        assert [(r["ruleId"], r["level"]) for r in run["results"]] == [("robots-disallowed", "warning")]
    finally:
        srv.shutdown()
        srv.server_close()


def test_respect_robots_inline_suppression_still_skips_fetch(tmp_path):
    robots = b"User-agent: *\nDisallow: /secret\n"
    srv = _make_server(robots_body=robots)
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        doc = tmp_path / "llms.txt"
        doc.write_text(
            "# Site\n\n> s\n\n## Docs\n\n"
            "<!-- llmstxt-lint-disable-next-line robots-disallowed -->\n"
            f"- [secret]({base}/secret)\n",
            encoding="utf-8",
        )
        assert main([str(doc), "--check-links", "--respect-robots", "--strict"]) == 0
        paths = [p for _, p in srv.requests]  # type: ignore[attr-defined]
        assert "/secret" not in paths
    finally:
        srv.shutdown()
        srv.server_close()


def test_robots_cache_isolated_by_origin_and_shared_across_cli_files(tmp_path):
    srv1 = _make_server(robots_body=b"User-agent: *\nDisallow: /a\n")
    srv2 = _make_server(robots_body=b"User-agent: *\nDisallow: /b\n")
    try:
        b1 = f"http://127.0.0.1:{srv1.server_port}"
        b2 = f"http://127.0.0.1:{srv2.server_port}"
        f1 = tmp_path / "one.txt"
        f2 = tmp_path / "two.txt"
        f1.write_text(f"# One\n\n> s\n\n## D\n\n- [a1]({b1}/a)\n- [b1]({b1}/b)\n- [a2]({b2}/a)\n", encoding="utf-8")
        f2.write_text(f"# Two\n\n> s\n\n## D\n\n- [b1b]({b1}/b2)\n- [b2]({b2}/b)\n", encoding="utf-8")

        assert main([str(f1), str(f2), "--check-links", "--respect-robots"]) == 0
        p1 = [p for _, p in srv1.requests]  # type: ignore[attr-defined]
        p2 = [p for _, p in srv2.requests]  # type: ignore[attr-defined]
        assert p1.count("/robots.txt") == 1
        assert p2.count("/robots.txt") == 1
        assert "/a" not in p1
        assert "/b" in p1
        assert "/b2" in p1
        assert "/b" not in p2
        assert "/a" in p2
    finally:
        srv1.shutdown()
        srv1.server_close()
        srv2.shutdown()
        srv2.server_close()


def test_robots_monkeypatched_urlopen_edge_cases(monkeypatch):
    robots_calls: list[str] = []
    status_calls: list[str] = []

    def fake_urlopen(req, timeout=10.0):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        robots_calls.append(url)
        if url == "https://missing-robots.example/robots.txt":
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        if url == "https://forbidden-robots.example/robots.txt":
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
        if url == "https://server500-robots.example/robots.txt":
            raise urllib.error.HTTPError(url, 500, "Server Error", {}, None)
        if url == "https://error-robots.example/robots.txt":
            raise urllib.error.URLError("dns error")
        if url == "https://agent.example/robots.txt":
            return _FakeResponse(
                "\ufeffUser-agent: *\nDisallow: /\n\nUser-agent: llmstxt-lint\nAllow: /ok\nDisallow: /no\n".encode("utf-8")
            )
        raise AssertionError(f"unexpected urlopen URL: {url}")

    def fake_status(url: str, timeout: float) -> str | None:
        status_calls.append(url)
        return "HTTP 404" if url.endswith("/dead") else None

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    text = "\n".join([
        "- [m1](https://missing-robots.example/a)",
        "- [m2](https://missing-robots.example/b)",
        "- [f1](https://forbidden-robots.example/a)",
        "- [s1](https://server500-robots.example/dead)",
        "- [e1](https://error-robots.example/dead)",
        "- [a1](https://agent.example/ok)",
        "- [a2](https://agent.example/no)",
        "- [a3](https://agent.example/ok)",
        "- [mail](mailto:hi@example.com)",
        "- [ftp](ftp://files.example/archive.tar.gz)",
    ])
    stats: dict[str, int] = {}
    issues = check_links(
        text,
        base="https://agent.example/llms.txt",
        concurrency=4,
        per_host_concurrency=4,
        respect_robots=True,
        status=fake_status,
        stats=stats,
    )
    assert [(i.line, i.rule) for i in issues] == [
        (3, "robots-disallowed"),
        (4, "broken-link"),
        (5, "broken-link"),
        (7, "robots-disallowed"),
    ]
    assert sorted(status_calls) == [
        "https://agent.example/ok",
        "https://error-robots.example/dead",
        "https://missing-robots.example/a",
        "https://missing-robots.example/b",
        "https://server500-robots.example/dead",
    ]
    assert sorted(robots_calls) == [
        "https://agent.example/robots.txt",
        "https://error-robots.example/robots.txt",
        "https://forbidden-robots.example/robots.txt",
        "https://missing-robots.example/robots.txt",
        "https://server500-robots.example/robots.txt",
    ]
    assert stats == {"total": 7, "checked": 7, "truncated": 0, "robots_disallowed": 2, "broken": 2}


def test_robots_via_custom_urllib_opener(monkeypatch):
    seen_urls: list[str] = []

    class FakeHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            seen_urls.append(req.full_url)
            hdrs = email.message.Message()
            hdrs["Content-Type"] = "text/plain; charset=utf-8"
            if req.full_url == "https://opener.example/robots.txt":
                resp = urllib.response.addinfourl(
                    io.BytesIO(b"User-agent: *\nDisallow: /deny\n"),
                    hdrs,
                    req.full_url,
                    code=200,
                )
                resp.msg = "OK"
                return resp
            if req.full_url == "https://opener.example/allow":
                resp = urllib.response.addinfourl(
                    io.BytesIO(b"ok"),
                    hdrs,
                    req.full_url,
                    code=200,
                )
                resp.msg = "OK"
                return resp
            raise AssertionError(f"unexpected URL: {req.full_url}")

    opener = urllib.request.build_opener(FakeHandler())
    monkeypatch.setattr(urllib.request, "_opener", opener)

    text = "- [allow](https://opener.example/allow)\n- [deny](https://opener.example/deny)\n"
    issues = check_links(text, respect_robots=True)
    assert [(i.line, i.rule) for i in issues] == [(2, "robots-disallowed")]
    assert seen_urls == ["https://opener.example/robots.txt", "https://opener.example/allow"]


def test_respect_robots_with_per_host_delay_skips_cached_disallowed_without_extra_wait(monkeypatch):
    robots_calls: list[str] = []
    status_calls: list[float] = []

    original_urlopen = urllib.request.urlopen

    def fake_urlopen(req, timeout=10.0):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if url == "https://paced.example/robots.txt":
            robots_calls.append(url)
            return _FakeResponse(b"User-agent: *\nDisallow: /skip\n")
        return original_urlopen(req, timeout=timeout)

    def fake_status(url: str, timeout: float) -> str | None:
        status_calls.append(time.monotonic())
        return None

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    text = "\n".join([
        "- [ok1](https://paced.example/ok1)",
        "- [skip1](https://paced.example/skip/1)",
        "- [skip2](https://paced.example/skip/2)",
        "- [ok2](https://paced.example/ok2)",
    ])
    issues = check_links(
        text,
        concurrency=4,
        per_host_concurrency=1,
        per_host_delay=0.06,
        respect_robots=True,
        status=fake_status,
    )

    assert [(i.line, i.rule) for i in issues] == [(2, "robots-disallowed"), (3, "robots-disallowed")]
    assert len(robots_calls) == 1
    assert len(status_calls) == 2
    assert status_calls[1] - status_calls[0] >= 0.05


def test_respect_robots_with_per_host_delay_and_default_per_host_concurrency(monkeypatch):
    event_times: list[tuple[str, float]] = []
    lock = threading.Lock()
    active = 0
    max_active = 0

    original_urlopen = urllib.request.urlopen

    def fake_urlopen(req, timeout=10.0):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if url == "https://concurrent-paced.example/robots.txt":
            with lock:
                event_times.append(("robots", time.monotonic()))
            time.sleep(0.02)
            return _FakeResponse(b"User-agent: *\nDisallow: /blocked\n")
        return original_urlopen(req, timeout=timeout)

    def fake_status(url: str, timeout: float) -> str | None:
        nonlocal active, max_active
        with lock:
            event_times.append((url, time.monotonic()))
            active += 1
            max_active = max(max_active, active)
        try:
            time.sleep(0.08)  # longer than delay so two requests overlap under per_host_concurrency=2
            return None
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    text = "\n".join([
        "- [a](https://concurrent-paced.example/a)",
        "- [blocked](https://concurrent-paced.example/blocked)",
        "- [b](https://concurrent-paced.example/b)",
        "- [c](https://concurrent-paced.example/c)",
    ])
    issues = check_links(
        text,
        concurrency=4,
        per_host_concurrency=2,
        per_host_delay=0.06,
        respect_robots=True,
        status=fake_status,
    )
    assert [(i.line, i.rule) for i in issues] == [(2, "robots-disallowed")]
    assert max_active == 2
    assert len(event_times) == 4  # robots + a + b + c
    starts = [t for _, t in event_times]
    for prev, cur in zip(starts, starts[1:]):
        assert cur - prev >= 0.05


def test_robots_unknown_charset_and_none_status_fallback(monkeypatch):
    def fake_urlopen(req, timeout=10.0):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if url == "https://badcharset.example/robots.txt":
            return _FakeResponse(b"User-agent: *\nDisallow: /secret\n", status=None, charset="not-a-real-encoding")
        if url == "https://badcharset.example/public":
            return _FakeResponse(b"ok", status=None)
        if url == "https://nonestatus403.example/robots.txt":
            resp = _FakeResponse(b"", status=None)
            resp.code = 403  # type: ignore[attr-defined]
            return resp
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    text = "\n".join([
        "- [pub](https://badcharset.example/public)",
        "- [sec](https://badcharset.example/secret)",
        "- [forbidden](https://nonestatus403.example/page)",
    ])
    issues = check_links(text, respect_robots=True)
    assert [(i.line, i.rule) for i in issues] == [
        (2, "robots-disallowed"),
        (3, "robots-disallowed"),
    ]


def test_check_links_validates_limits():
    with pytest.raises(ValueError, match="per_host_concurrency"):
        check_links("- [a](https://ex.io/1)", per_host_concurrency=0)
    with pytest.raises(ValueError, match="per_host_concurrency"):
        check_links("- [a](https://ex.io/1)", per_host_concurrency=-2)
    for bad_delay in (-0.1, float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="per_host_delay"):
            check_links("- [a](https://ex.io/1)", per_host_delay=bad_delay)


def test_max_links_deterministic_truncation_and_stats():
    checked_urls: list[str] = []

    def fake_status(url: str, timeout: float) -> str | None:
        checked_urls.append(url)
        return "HTTP 500" if url.endswith("/1") or url.endswith("/3") else None

    text = "\n".join([
        "- [one](https://ex.io/1)",
        "- [two](https://ex.io/2)",
        "- [one-dup](https://ex.io/1)",
        "- [three](https://ex.io/3)",
        "- [four](https://ex.io/4)",
    ])
    stats: dict[str, int] = {}
    issues = check_links(text, max_links=2, status=fake_status, stats=stats)
    assert checked_urls == ["https://ex.io/1", "https://ex.io/2"]
    assert [(i.line, i.rule) for i in issues] == [(1, "broken-link"), (3, "broken-link")]
    assert stats == {"total": 4, "checked": 2, "truncated": 2, "robots_disallowed": 0, "broken": 1}

    zero_stats: dict[str, int] = {}
    assert check_links(text, max_links=0, status=fake_status, stats=zero_stats) == []
    assert zero_stats == {"total": 4, "checked": 0, "truncated": 4, "robots_disallowed": 0, "broken": 0}

    with pytest.raises(ValueError):
        check_links(text, max_links=-1, status=fake_status)


def test_max_links_cli_warning_and_multi_file_budget(tmp_path, capsys):
    srv = _make_server(robots_body=None)
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        f1 = tmp_path / "a.txt"
        f2 = tmp_path / "b.txt"
        f1.write_text(f"# A\n\n> s\n\n## D\n\n- [1]({base}/1)\n- [2]({base}/2)\n", encoding="utf-8")
        f2.write_text(f"# B\n\n> s\n\n## D\n\n- [3]({base}/3)\n- [4]({base}/4)\n- [5]({base}/5)\n", encoding="utf-8")

        rc = main([str(f1), str(f2), "--check-links", "--max-links", "3", "--strict", "--format", "json"])
        captured = capsys.readouterr()
        assert rc == 0
        assert json.loads(captured.out) == {str(f1): [], str(f2): []}
        assert "--max-links" in captured.err
        assert "1 of 3" in captured.err
        assert len(srv.requests) == 3  # type: ignore[attr-defined]

        # When max-links >= total unique links, no truncation warning is emitted
        rc2 = main([str(f1), "--check-links", "--max-links", "2", "--format", "json"])
        captured2 = capsys.readouterr()
        assert rc2 == 0
        assert "--max-links" not in captured2.err
    finally:
        srv.shutdown()
        srv.server_close()


def test_cli_validation_negative_args(tmp_path, capsys):
    doc = tmp_path / "llms.txt"
    doc.write_text("# A\n\n> s\n", encoding="utf-8")
    with pytest.raises(SystemExit) as e1:
        main([str(doc), "--max-links", "-1"])
    assert e1.value.code == 2
    assert "--max-links must be >= 0" in capsys.readouterr().err

    with pytest.raises(SystemExit) as e2:
        main([str(doc), "--per-host-concurrency", "0"])
    assert e2.value.code == 2
    assert "--per-host-concurrency must be >= 1" in capsys.readouterr().err

    for bad in ("-0.5", "nan", "inf", "-inf"):
        with pytest.raises(SystemExit) as e3:
            main([str(doc), f"--per-host-delay={bad}"])
        assert e3.value.code == 2
        assert "--per-host-delay must be a finite number >= 0" in capsys.readouterr().err
