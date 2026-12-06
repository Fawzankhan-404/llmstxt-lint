import http.server
import json
import sys
import threading

import pytest

try:
    import tomllib as _toml
except ImportError:  # Python < 3.11
    try:
        import tomli as _toml
    except ImportError:
        _toml = None

from llmstxt_lint.cli import main
from llmstxt_lint.config import ConfigError, discover_config, load_config
from llmstxt_lint.remote import check_links

requires_toml = pytest.mark.skipif(_toml is None, reason="No TOML parser installed")


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body=True):
        if self.path.startswith("/missing"):
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        if body:
            if self.path == "/llms.txt":
                self.wfile.write(
                    b"# Site\n\n> summary\n\n## Docs\n\n"
                    b"- [Ok](/ok)\n- [Gone](/missing)\n"
                )
            elif self.path == "/warn.txt":
                self.wfile.write(b"# Title\n")
            else:
                self.wfile.write(b"ok")

    def do_GET(self):
        self._send()

    def do_HEAD(self):
        self._send(body=False)


@pytest.fixture(scope="module")
def server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@requires_toml
def test_discover_dotfile_upward_and_precedence(tmp_path):
    (tmp_path / ".llmstxt-lint.toml").write_text('ignore = ["missing-summary"]\n')
    (tmp_path / "pyproject.toml").write_text('[tool.llmstxt-lint]\nignore = ["empty-section"]\n')
    sub = tmp_path / "docs" / "nested"
    sub.mkdir(parents=True)
    target = sub / "llms.txt"
    target.write_text("# Title\n")

    cfg = discover_config(target)
    assert cfg.source == tmp_path / ".llmstxt-lint.toml"
    assert cfg.ignore == ("missing-summary",)
    assert main([str(target), "--strict"]) == 0


@requires_toml
def test_discover_pyproject_skips_unrelated_parent(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[tool.llmstxt-lint]\nstrict = true\n')
    sub = tmp_path / "pkg"
    sub.mkdir()
    # A subpackage pyproject.toml without [tool.llmstxt-lint] must not block parent discovery.
    (sub / "pyproject.toml").write_text('[project]\nname = "subpkg"\n')
    target = sub / "llms.txt"
    target.write_text("# Title\n")  # missing-summary warning

    cfg = discover_config(target)
    assert cfg.source == tmp_path / "pyproject.toml"
    assert cfg.strict is True
    assert main([str(target)]) == 1


@requires_toml
def test_nearest_pyproject_beats_outer_dotfile(tmp_path):
    (tmp_path / ".llmstxt-lint.toml").write_text('strict = true\nignore = ["missing-summary"]\n')
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "pyproject.toml").write_text('[tool.llmstxt-lint]\nstrict = false\n')
    target = sub / "llms.txt"
    target.write_text("# Title\n")

    cfg = discover_config(target)
    assert cfg.source == sub / "pyproject.toml"
    assert cfg.strict is False
    assert cfg.ignore == ()
    assert main([str(target)]) == 0
    assert main([str(target), "--strict"]) == 1


@requires_toml
def test_discover_from_cwd_for_stdin_and_url(tmp_path, monkeypatch, server, capsys):
    (tmp_path / ".llmstxt-lint.toml").write_text('strict = true\nformat = "json"\n')
    monkeypatch.chdir(tmp_path)

    # Stdin picks up CWD config: strict = true makes missing-summary exit 1, format = "json" outputs JSON.
    monkeypatch.setattr(sys, "stdin", type("S", (), {"read": lambda self: "# Title\n"})())
    assert main(["-"]) == 1
    stdin_data = json.loads(capsys.readouterr().out)
    assert [i["rule"] for i in stdin_data["-"]] == ["missing-summary"]

    # URL picks up CWD config: strict = true fails on /warn.txt and outputs JSON.
    warn_url = f"{server}/warn.txt"
    assert main([warn_url]) == 1
    url_data = json.loads(capsys.readouterr().out)
    assert [i["rule"] for i in url_data[warn_url]] == ["missing-summary"]

    # URL also respects check-links and exclude-links from CWD config.
    (tmp_path / ".llmstxt-lint.toml").write_text("check-links = true\n")
    assert main([f"{server}/llms.txt"]) == 1
    capsys.readouterr()

    (tmp_path / ".llmstxt-lint.toml").write_text('check-links = true\nexclude-links = ["/missing"]\n')
    assert main([f"{server}/llms.txt"]) == 0


@requires_toml
def test_explicit_config_flag(tmp_path, capsys):
    (tmp_path / ".llmstxt-lint.toml").write_text("strict = true\n")
    custom = tmp_path / "custom.toml"
    custom.write_text('ignore = ["missing-summary"]\nstrict = false\n')
    pyproj = tmp_path / "other" / "pyproject.toml"
    pyproj.parent.mkdir()
    pyproj.write_text('[tool.llmstxt-lint]\n[tool.llmstxt-lint.rules]\nmissing-summary = "error"\n')

    target = tmp_path / "llms.txt"
    target.write_text("# Title\n")

    assert main([str(target), "--config", str(custom)]) == 0
    assert main([str(target), "--config", str(pyproj)]) == 1
    assert main([str(target), "--config", str(tmp_path / "missing.toml")]) == 2
    assert "cannot read" in capsys.readouterr().err


@requires_toml
def test_cli_precedence_over_config(tmp_path, capsys):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.llmstxt-lint]\n'
        'strict = true\n'
        'ignore = ["missing-summary"]\n'
        'inline-config = false\n'
        'format = "json"\n'
        '[tool.llmstxt-lint.rules]\n'
        'duplicate-link = "error"\n'
    )
    target = tmp_path / "llms.txt"
    target.write_text(
        "# Title\n\n"
        "<!-- llmstxt-lint-disable duplicate-link -->\n"
        "## Docs\n\n"
        "- [A](https://a.example)\n"
        "- [B](https://a.example)\n"
    )

    # Default with config: missing-summary ignored, inline-config disabled, duplicate-link is error, json output.
    assert main([str(target)]) == 1
    data = json.loads(capsys.readouterr().out)
    assert [i["rule"] for i in data[str(target)]] == ["duplicate-link"]
    assert data[str(target)][0]["severity"] == "error"

    # CLI --ignore replaces config ignore and even suppresses rules set to error.
    assert main([str(target), "--ignore", "duplicate-link", "--no-strict", "--format", "text"]) == 0
    out = capsys.readouterr().out
    assert "missing-summary" in out
    assert "duplicate-link" not in out

    # CLI --ignore "" clears config ignore.
    assert main([str(target), "--ignore", "", "--no-strict", "--format", "json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert {i["rule"] for i in data[str(target)]} == {"missing-summary", "duplicate-link"}

    # CLI --inline-config re-enables inline suppression over config inline-config = false.
    assert main([str(target), "--inline-config", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)[str(target)] == []


@requires_toml
def test_severity_overrides_text_json_sarif(tmp_path, capsys):
    (tmp_path / ".llmstxt-lint.toml").write_text(
        "[rules]\n"
        'missing-summary = "error"\n'
        'invalid-url = "warning"\n'
        'empty-section = "off"\n'
    )
    target = tmp_path / "llms.txt"
    target.write_text("# Title\n\n## Docs\n\n- [Bad](ftp://bad)\n\n## Empty\n")

    # missing-summary promoted to error -> fails without --strict; empty-section is off.
    assert main([str(target), "--format", "json"]) == 1
    data = json.loads(capsys.readouterr().out)
    by_rule = {i["rule"]: i["severity"] for i in data[str(target)]}
    assert by_rule == {"invalid-url": "warning", "missing-summary": "error"}

    # SARIF respects overridden levels and omits off rules.
    assert main([str(target), "--format", "sarif"]) == 1
    sarif = json.loads(capsys.readouterr().out)
    levels = {r["ruleId"]: r["level"] for r in sarif["runs"][0]["results"]}
    assert levels == {"invalid-url": "warning", "missing-summary": "error"}

    # Only downgraded warning left -> exit 0 normally, exit 1 with --strict.
    target2 = tmp_path / "only_url.txt"
    target2.write_text("# Title\n\n> summary\n\n## Docs\n\n- [Bad](ftp://bad)\n")
    assert main([str(target2)]) == 0
    assert main([str(target2), "--strict"]) == 1


@requires_toml
def test_multi_directory_per_file_isolation(tmp_path, capsys):
    dir_plain = tmp_path / "plain"
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    for d in (dir_plain, dir_a, dir_b):
        d.mkdir()

    (dir_a / ".llmstxt-lint.toml").write_text(
        'strict = true\n'
        'ignore = ["missing-summary"]\n'
        'format = "json"\n'
    )
    (dir_b / ".llmstxt-lint.toml").write_text(
        "strict = false\n"
        "[rules]\n"
        'empty-section = "error"\n'
    )

    f_plain = dir_plain / "llms.txt"
    f_plain.write_text("# Plain\n")
    f_a = dir_a / "llms.txt"
    f_a.write_text("# A\n")
    f_b = dir_b / "llms.txt"
    f_b.write_text("# B\n\n## Empty\n")

    # Plain file before dir_a: dir_a's strict/ignore do not leak to dir_plain,
    # and first_cfg picks up dir_a's format = "json" rather than plain's default Config().
    assert main([str(f_plain), str(f_a)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [i["rule"] for i in data[str(f_plain)]] == ["missing-summary"]
    assert data[str(f_a)] == []

    # dir_a ignores missing-summary while dir_b reports missing-summary + error empty-section.
    assert main([str(f_a), str(f_b), "--format", "json"]) == 1
    data2 = json.loads(capsys.readouterr().out)
    assert data2[str(f_a)] == []
    assert {i["rule"]: i["severity"] for i in data2[str(f_b)]} == {
        "missing-summary": "warning",
        "empty-section": "error",
    }


def test_check_links_exclude_unit():
    calls = []

    def status(u, t):
        calls.append(u)
        return "HTTP 404" if "bad" in u else None

    text = (
        "- [Ok](https://good.example/a)\n"
        "- [Local](http://localhost:3000/bad)\n"
        "- [Wild](https://internal.corp.example/bad/page)\n"
        "- [Rel](/private/bad)\n"
        "- [RealBad](https://bad.example/404)\n"
    )
    issues = check_links(
        text,
        base="https://good.example/llms.txt",
        status=status,
        exclude=[
            "http://localhost",
            "https://*.corp.example/*",
            "/private/",
        ],
    )
    assert [(i.line, i.rule) for i in issues] == [(5, "broken-link")]
    assert sorted(calls) == ["https://bad.example/404", "https://good.example/a"]


@requires_toml
@pytest.mark.parametrize("key", ["exclude-links", "exclude_links", "check-links-exclude", "check_links_exclude"])
def test_check_links_exclude_config_and_cli(tmp_path, server, capsys, key):
    (tmp_path / "pyproject.toml").write_text(
        "[tool.llmstxt-lint]\n"
        "check-links = true\n"
        f'{key} = ["{server}/missing-excluded"]\n'
    )
    both = tmp_path / "both.txt"
    both.write_text(
        f"# Site\n\n> summary\n\n## Docs\n\n"
        f"- [Ok]({server}/ok)\n"
        f"- [Excluded]({server}/missing-excluded)\n"
        f"- [Broken]({server}/missing-real)\n"
    )
    # Config check-links = true actually runs: /missing-excluded is skipped while /missing-real fails.
    assert main([str(both), "--format", "json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert len(data[str(both)]) == 1
    assert data[str(both)][0]["rule"] == "broken-link"
    assert "/missing-real" in data[str(both)][0]["message"]

    # CLI --no-check-links actually overrides config check-links = true.
    assert main([str(both), "--no-check-links"]) == 0

    # A file with only excluded broken links passes cleanly.
    excluded_only = tmp_path / "excluded.txt"
    excluded_only.write_text(
        f"# Site\n\n> summary\n\n## Docs\n\n"
        f"- [Ok]({server}/ok)\n"
        f"- [Excluded]({server}/missing-excluded)\n"
    )
    assert main([str(excluded_only)]) == 0


@requires_toml
def test_check_links_exclude_via_cli_check_links(tmp_path, server, capsys):
    cfg = tmp_path / ".llmstxt-lint.toml"
    cfg.write_text(f'base-url = "{server}"\n')
    target = tmp_path / "llms.txt"
    target.write_text("# Site\n\n> summary\n\n## Docs\n\n- [Ok](/ok)\n- [Gone](/missing-excluded)\n")

    # Without exclusion, /missing-excluded fails with base-url + --check-links.
    assert main([str(target), "--check-links"]) == 1
    capsys.readouterr()

    # With exclude-links, /missing-excluded is skipped while unexcluded /missing-real still fails.
    cfg.write_text(f'base-url = "{server}"\nexclude-links = ["/missing-excluded"]\n')
    assert main([str(target), "--check-links"]) == 0

    both = tmp_path / "both.txt"
    both.write_text(
        "# Site\n\n> summary\n\n## Docs\n\n"
        "- [Ok](/ok)\n- [Excluded](/missing-excluded)\n- [Broken](/missing-real)\n"
    )
    assert main([str(both), "--check-links", "--format", "json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert len(data[str(both)]) == 1
    assert "/missing-real" in data[str(both)][0]["message"]


@requires_toml
@pytest.mark.parametrize("content", [
    "strict = [unclosed\n",
    "unknown_key = true\n",
    'strict = "yes"\n',
    'ignore = "missing-summary"\n',
    'ignore = [""]\n',
    "ignore = [123]\n",
    'exclude-links = "https://example.com"\n',
    'exclude-links = [""]\n',
    'rules = "off"\n',
    'rules = { "" = "off" }\n',
    'rules = { missing-summary = "fatal" }\n',
    "timeout = true\n",
    "timeout = 0\n",
    "concurrency = 0\n",
    "concurrency = true\n",
    'format = "xml"\n',
    'base-url = ""\n',
    'exclude-links = ["a"]\ncheck-links-exclude = ["b"]\n',
    "check-links = true\ncheck_links = false\n",
])
def test_invalid_dotfile_config(tmp_path, content, capsys):
    cfg_path = tmp_path / ".llmstxt-lint.toml"
    cfg_path.write_text(content)
    with pytest.raises(ConfigError):
        load_config(cfg_path)

    target = tmp_path / "llms.txt"
    target.write_text("# Title\n\n> summary\n")
    assert main([str(target)]) == 2
    assert capsys.readouterr().err


@requires_toml
@pytest.mark.parametrize("content", [
    'tool = "not-a-table"\n',
    '[tool]\nllmstxt-lint = "not-a-table"\n',
    '[tool.llmstxt-lint]\nunknown = 1\n',
])
def test_invalid_pyproject_config(tmp_path, content):
    pyproj = tmp_path / "pyproject.toml"
    pyproj.write_text(content)
    with pytest.raises(ConfigError):
        load_config(pyproj)


@requires_toml
def test_python_lt_311_tomli_fallback(tmp_path, monkeypatch):
    (tmp_path / ".llmstxt-lint.toml").write_text('ignore = ["missing-summary"]\nstrict = true\n')
    target = tmp_path / "llms.txt"
    target.write_text("# Title\n")

    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "pyproject.toml").write_text('[tool.llmstxt-lint]\nstrict = true\n')
    sub_target = sub / "llms.txt"
    sub_target.write_text("# Title\n")

    # Simulate Python < 3.11 without stdlib tomllib, but with tomli installed.
    monkeypatch.setitem(sys.modules, "tomllib", None)
    monkeypatch.setitem(sys.modules, "tomli", _toml)

    cfg = discover_config(target)
    assert cfg.ignore == ("missing-summary",)
    assert cfg.strict is True
    assert main([str(target)]) == 0
    assert main([str(sub_target)]) == 1


@requires_toml
def test_python_lt_311_tomli_load_only(tmp_path, monkeypatch):
    (tmp_path / ".llmstxt-lint.toml").write_text('ignore = ["missing-summary"]\n')
    f1 = tmp_path / "a.txt"
    f2 = tmp_path / "b.txt"
    f1.write_text("# A\n")
    f2.write_text("# B\n")

    fake_tomli = type("FakeTomli", (), {"load": staticmethod(_toml.load)})()
    monkeypatch.setitem(sys.modules, "tomllib", None)
    monkeypatch.setitem(sys.modules, "tomli", fake_tomli)
    assert main([str(f1), str(f2), "--strict"]) == 0


def test_python_lt_311_no_toml_parser_graceful(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "tomllib", None)
    monkeypatch.setitem(sys.modules, "tomli", None)

    target = tmp_path / "llms.txt"
    target.write_text("# Title\n")

    # 1. No config files at all -> runs cleanly without warnings.
    assert main([str(target)]) == 0
    assert "warning:" not in capsys.readouterr().err

    # 2. Packaging pyproject.toml without [tool.llmstxt-lint] -> no warning.
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n')
    assert main([str(target)]) == 0
    assert "warning:" not in capsys.readouterr().err

    # 3. pyproject.toml WITH [tool.llmstxt-lint] -> warns and falls back to defaults.
    (tmp_path / "pyproject.toml").write_text('[tool.llmstxt-lint]\nstrict = true\n')
    assert main([str(target)]) == 0
    assert "tomli" in capsys.readouterr().err

    # 4. .llmstxt-lint.toml present -> warns and falls back to defaults.
    (tmp_path / ".llmstxt-lint.toml").write_text('strict = true\n')
    assert main([str(target)]) == 0
    assert "tomli" in capsys.readouterr().err

    # 5. Explicit --config without parser -> errors clearly with exit 2.
    assert main([str(target), "--config", str(tmp_path / ".llmstxt-lint.toml")]) == 2
    assert "tomli" in capsys.readouterr().err


def test_python_lt_311_no_toml_parser_single_warning(tmp_path, monkeypatch, capsys):
    (tmp_path / ".llmstxt-lint.toml").write_text('ignore = ["missing-summary"]\n')
    sub1 = tmp_path / "sub1"
    sub2 = tmp_path / "sub2"
    sub1.mkdir()
    sub2.mkdir()
    s1 = sub1 / "llms.txt"
    s2 = sub2 / "llms.txt"
    s1.write_text("# A\n")
    s2.write_text("# B\n")

    monkeypatch.setitem(sys.modules, "tomllib", None)
    monkeypatch.setitem(sys.modules, "tomli", None)
    assert main([str(s1), str(s2)]) == 0
    err = capsys.readouterr().err
    assert err.count("warning: ignoring") == 1


@requires_toml
def test_rules_override_broken_link_and_fetch_error(tmp_path, server, monkeypatch):
    (tmp_path / ".llmstxt-lint.toml").write_text(
        "[rules]\n"
        'broken-link = "warning"\n'
        'fetch-error = "off"\n'
    )
    target = tmp_path / "llms.txt"
    target.write_text(f"# Site\n\n> summary\n\n## Docs\n\n- [Gone]({server}/missing)\n")

    assert main([str(target), "--check-links"]) == 0
    assert main([str(target), "--check-links", "--strict"]) == 1

    # fetch-error is turned off via config in CWD.
    monkeypatch.chdir(tmp_path)
    assert main(["http://127.0.0.1:9/llms.txt", "--timeout", "1"]) == 0
