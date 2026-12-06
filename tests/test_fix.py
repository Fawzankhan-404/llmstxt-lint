import http.server
import io
import threading

import pytest

from llmstxt_lint import FIXABLE_RULES, fix_text, lint_text
from llmstxt_lint.cli import main


def _rules(text: str, **kw) -> list[str]:
    return [i.rule for i in lint_text(text, **kw)]


def test_fix_link_notes_format_variants():
    src = (
        "# A\n\n> s\n\n## Docs\n\n"
        "- [a](https://a.io) - dash note\n"
        "  *   [b](https://b.io)  —  em dash\n"
        "\t+ [c](https://c.io) space note\n"
        "- [d](https://d.io) : space colon\n"
        "- [d2](https://d2.io) :tight colon\n"
        "- [e](https://e.io), comma note\n"
        "- [e2](https://e2.io),tight comma\n"
        "- [g](https://g.io) —tight em\n"
        "- [h](https://h.io) -flag\n"
        "- [i](https://i.io) -5\n"
        "- [f](https://f.io) -\n"
        "- [ok](https://ok.io): already good\n"
    )
    fixed = fix_text(src)
    assert fixed == (
        "# A\n\n> s\n\n## Docs\n\n"
        "- [a](https://a.io): dash note\n"
        "  *   [b](https://b.io): em dash\n"
        "\t+ [c](https://c.io): space note\n"
        "- [d](https://d.io): space colon\n"
        "- [d2](https://d2.io): tight colon\n"
        "- [e](https://e.io): comma note\n"
        "- [e2](https://e2.io): tight comma\n"
        "- [g](https://g.io): tight em\n"
        "- [h](https://h.io): -flag\n"
        "- [i](https://i.io): -5\n"
        "- [f](https://f.io)\n"
        "- [ok](https://ok.io): already good\n"
    )
    assert lint_text(fixed) == []
    assert fix_text(fixed) == fixed


def test_fix_link_notes_skips_code_and_ambiguous():
    src = (
        "# A\n\n> s\n\n## Docs\n\n"
        "```\n- [code](https://c.io) - not touched\n```\n"
        "- [Wiki](https://en.wikipedia.org/wiki/Python_(programming_language))\n"
        "- [NoSpace](https://x.io)-flag\n"
    )
    assert fix_text(src) == src


def test_fix_mixed_eol_and_cr_only_noop_guard():
    mixed = (
        "# A\r\n\r\n> s\r\n\r\n## Docs\r\n\n"
        "- [Wiki](https://en.wikipedia.org/wiki/Python_(programming_language))\n"
    )
    assert fix_text(mixed) == mixed

    cr_only = (
        "# A\r\r> s\r\r## Docs\r\r"
        "- [Wiki](https://en.wikipedia.org/wiki/Python_(programming_language))\r"
    )
    assert fix_text(cr_only) == cr_only


def test_fix_duplicate_link():
    src = (
        "# A\n\n> s\n\n## Docs\n\n"
        "- [A](https://a.io)\n"
        "- [B](https://b.io)\n"
        "- [A2](https://a.io)\n\n"
        "## More\n\n"
        "- [A3](https://a.io)\n"
        "- [C](https://c.io)\n"
    )
    fixed = fix_text(src)
    assert fixed == (
        "# A\n\n> s\n\n## Docs\n\n"
        "- [A](https://a.io)\n"
        "- [B](https://b.io)\n\n"
        "## More\n\n"
        "- [C](https://c.io)\n"
    )
    assert lint_text(fixed) == []
    assert fix_text(fixed) == fixed


def test_fix_optional_not_last_preserves_subgroups_and_code():
    src = (
        "# A\n\n> s\n\n"
        "## optional\n\n"
        "- [O1](https://o1.io)\n\n"
        "### Sub\n\n"
        "```md\n## Fake heading inside code\n```\n\n"
        "- [O2](https://o2.io)\n\n"
        "## Docs\n\n"
        "- [D](https://d.io)\n"
    )
    fixed = fix_text(src)
    assert fixed == (
        "# A\n\n> s\n\n"
        "## Docs\n\n"
        "- [D](https://d.io)\n\n"
        "## optional\n\n"
        "- [O1](https://o1.io)\n\n"
        "### Sub\n\n"
        "```md\n## Fake heading inside code\n```\n\n"
        "- [O2](https://o2.io)\n"
    )
    assert lint_text(fixed) == []
    assert fix_text(fixed) == fixed


def test_fix_optional_not_last_no_trailing_newline():
    src = "# A\n\n> s\n\n## Optional\n- [O](https://o.io)\n## Docs\n- [D](https://d.io)"
    fixed = fix_text(src)
    assert fixed == "# A\n\n> s\n\n## Docs\n- [D](https://d.io)\n## Optional\n- [O](https://o.io)"
    assert lint_text(fixed) == []


def test_fix_multi_optional_sections():
    two_before = (
        "# A\n\n> s\n\n"
        "## Optional\n\n- [O1](https://o1.io)\n\n"
        "## Optional\n\n- [O2](https://o2.io)\n\n"
        "## Docs\n\n- [D](https://d.io)\n"
    )
    fixed = fix_text(two_before)
    assert fixed == (
        "# A\n\n> s\n\n"
        "## Optional\n\n- [O1](https://o1.io)\n\n"
        "## Docs\n\n- [D](https://d.io)\n\n"
        "## Optional\n\n- [O2](https://o2.io)\n"
    )
    assert not (set(_rules(fixed)) & FIXABLE_RULES)
    assert _rules(fixed) == ["duplicate-section"]

    last_already_opt = (
        "# A\n\n> s\n\n"
        "## Optional\n\n- [O1](https://o1.io)\n\n"
        "## Docs\n\n- [D](https://d.io)\n\n"
        "## Optional\n\n- [O2](https://o2.io)\n"
    )
    assert fix_text(last_already_opt) == last_already_opt


def test_fix_strip_bom():
    src = "\ufeff# A\n\n> s\n"
    fixed = fix_text(src)
    assert fixed == "# A\n\n> s\n"
    assert not fixed.startswith("\ufeff")
    assert lint_text(fixed) == []


def test_fix_unclosed_code_fence():
    src = "# A\n\n> s\n\n## Docs\n\n- [a](https://a.io)\n\n  ````python\nx = 1\n"
    fixed = fix_text(src)
    assert fixed == "# A\n\n> s\n\n## Docs\n\n- [a](https://a.io)\n\n  ````python\nx = 1\n  ````\n"
    assert lint_text(fixed) == []

    no_nl = "# A\n\n> s\n\n```\ncode"
    fixed_no_nl = fix_text(no_nl)
    assert fixed_no_nl == "# A\n\n> s\n\n```\ncode\n```"
    assert lint_text(fixed_no_nl) == []


def test_fix_full_mode_only_fixes_bom_and_fence():
    src = "\ufeff# Full\n\n- [a](https://a.io) - dash\n- [b](https://a.io)\n\n## Optional\n\n## Docs\n\n```\ncode\n"
    fixed = fix_text(src, kind="full")
    assert fixed == "# Full\n\n- [a](https://a.io) - dash\n- [b](https://a.io)\n\n## Optional\n\n## Docs\n\n```\ncode\n```\n"
    assert lint_text(fixed, kind="full") == []


def test_fix_combined_relint_invariant():
    src = (
        "\ufeff# Proj\n\n> Summary\n\n"
        "## Optional\n\n"
        "- [Shared](https://x.io/shared) - opt copy\n"
        "- [Opt](https://x.io/opt) - extra\n\n"
        "## Docs\n\n"
        "- [Shared](https://x.io/shared) - main copy\n"
        "- [Guide](https://x.io/guide) - guide\n\n"
        "```py\nprint(1)\n"
    )
    fixed = fix_text(src)
    assert lint_text(fixed) == []
    assert fixed == (
        "# Proj\n\n> Summary\n\n"
        "## Docs\n\n"
        "- [Shared](https://x.io/shared): main copy\n"
        "- [Guide](https://x.io/guide): guide\n\n"
        "```py\nprint(1)\n```\n\n"
        "## Optional\n\n"
        "- [Opt](https://x.io/opt): extra\n"
    )


def test_fix_examples_bad_relints_without_fixable_issues():
    from pathlib import Path

    bad = (Path(__file__).parent.parent / "examples" / "bad.txt").read_text(encoding="utf-8")
    fixed = fix_text(bad)
    remaining = _rules(fixed)
    assert not (set(remaining) & FIXABLE_RULES)
    assert "invalid-url" in remaining


def test_fix_respects_inline_suppressions_and_ignore():
    src = (
        "# A\n\n> s\n\n"
        "<!-- llmstxt-lint-disable-next-line optional-not-last -->\n"
        "## Optional\n\n"
        "<!-- llmstxt-lint-disable-next-line link-notes-format -->\n"
        "- [a](https://a.io) - suppressed\n"
        "- [b](https://b.io) - fixed\n\n"
        "## Docs\n\n"
        "<!-- llmstxt-lint-disable duplicate-link -->\n"
        "- [a2](https://a.io)\n"
        "<!-- llmstxt-lint-enable duplicate-link -->\n"
        "- [a3](https://a.io)\n"
    )
    fixed = fix_text(src)
    assert "## Optional\n\n<!-- llmstxt-lint-disable-next-line link-notes-format -->\n- [a](https://a.io) - suppressed\n- [b](https://b.io): fixed" in fixed
    assert "- [a2](https://a.io)" in fixed
    assert "- [a3](https://a.io)" not in fixed
    assert lint_text(fixed) == []

    fixed_no_cfg = fix_text(src, inline_config=False)
    assert lint_text(fixed_no_cfg, inline_config=False) == []

    # --ignore skips ignored fixable rule while fixing others
    src2 = "# A\n\n> s\n\n## Optional\n\n- [a](https://a.io) - n\n\n## Docs\n\n- [b](https://b.io)\n"
    fixed_ignored = fix_text(src2, ignore={"optional-not-last"})
    assert fixed_ignored.index("## Optional") < fixed_ignored.index("## Docs")
    assert "- [a](https://a.io): n" in fixed_ignored
    assert not (set(_rules(fixed_ignored)) & (FIXABLE_RULES - {"optional-not-last"}))

    # Do not move ## Optional if an unclosed fence is suppressed/ignored at EOF
    src3 = "# A\n\n> s\n\n## Optional\n\n- [a](https://a.io)\n\n## Docs\n\n```\ncode\n"
    assert fix_text(src3, ignore={"unclosed-code-fence"}) == src3


def test_fix_optional_keeps_disable_next_line_attached_to_each_h2():
    src = (
        "# A\n\n> s\n\n"
        "<!-- llmstxt-lint-disable-next-line empty-section -->\n"
        "## Optional\n\n"
        "<!-- llmstxt-lint-disable-next-line empty-section -->\n"
        "## Docs\n"
    )
    fixed = fix_text(src)
    assert fixed == (
        "# A\n\n> s\n\n"
        "<!-- llmstxt-lint-disable-next-line empty-section -->\n"
        "## Docs\n\n"
        "<!-- llmstxt-lint-disable-next-line empty-section -->\n"
        "## Optional\n"
    )
    assert lint_text(fixed) == []


def test_fix_optional_skips_move_across_disable_enable_boundaries():
    # disable opens inside Optional and closes in Docs
    across_opt_to_docs = (
        "# A\n\n> s\n\n"
        "## Optional\n\n"
        "<!-- llmstxt-lint-disable duplicate-link -->\n"
        "- [a](https://a.io)\n\n"
        "## Docs\n\n"
        "- [a2](https://a.io)\n"
        "<!-- llmstxt-lint-enable duplicate-link -->\n"
    )
    assert fix_text(across_opt_to_docs) == across_opt_to_docs

    # disable opens before Optional and closes inside Docs
    before_opt_to_docs = (
        "# A\n\n> s\n\n"
        "<!-- llmstxt-lint-disable duplicate-link -->\n"
        "## Optional\n\n"
        "- [a](https://a.io)\n"
        "- [a2](https://a.io)\n\n"
        "## Docs\n\n"
        "- [b](https://b.io)\n"
        "<!-- llmstxt-lint-enable duplicate-link -->\n"
    )
    assert fix_text(before_opt_to_docs) == before_opt_to_docs

    # disable opens inside Docs and stays open at EOF
    open_in_docs = (
        "# A\n\n> s\n\n"
        "## Optional\n\n"
        "- [a](https://a.io)\n\n"
        "## Docs\n\n"
        "<!-- llmstxt-lint-disable link-notes-format -->\n"
        "- [b](https://b.io) - keep\n"
    )
    assert fix_text(open_in_docs) == open_in_docs

    # With inline_config=False, suppressions are ignored so Optional still moves
    moved = fix_text(open_in_docs, inline_config=False)
    assert moved.index("## Docs") < moved.index("## Optional")
    assert "- [b](https://b.io): keep" in moved


def test_fix_duplicate_link_drops_orphaned_disable_next_line():
    src = (
        "# A\n\n> s\n\n## Docs\n\n"
        "- [a](https://a.io)\n"
        "<!-- llmstxt-lint-disable-next-line invalid-url -->\n"
        "- [a2](https://a.io)\n"
        "- [bad](ftp://bad)\n"
        "<!-- llmstxt-lint-disable link-notes-format -->\n"
        "- [a3](https://a.io)\n"
        "- [c](https://c.io) - keep suppressed\n"
        "<!-- llmstxt-lint-enable link-notes-format -->\n"
    )
    fixed = fix_text(src)
    assert fixed == (
        "# A\n\n> s\n\n## Docs\n\n"
        "- [a](https://a.io)\n"
        "- [bad](ftp://bad)\n"
        "<!-- llmstxt-lint-disable link-notes-format -->\n"
        "- [c](https://c.io) - keep suppressed\n"
        "<!-- llmstxt-lint-enable link-notes-format -->\n"
    )
    # invalid-url on [bad] was NOT accidentally suppressed by an orphaned directive
    assert _rules(fixed) == ["invalid-url"]


def test_cli_fix_in_place_and_dry_run(tmp_path, capsys):
    f = tmp_path / "llms.txt"
    original = "\ufeff# A\n\n> s\n\n## Docs\n\n- [a](https://a.io) - note\n- [a2](https://a.io)\n"
    f.write_text(original, encoding="utf-8")

    # --fix --dry-run prints unified diff without modifying the file
    assert main([str(f), "--fix", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert f"--- {f}" in out
    assert f"+++ {f}" in out
    assert "-- [a](https://a.io) - note" in out
    assert "+- [a](https://a.io): note" in out
    assert "-- [a2](https://a.io)" in out
    assert f.read_text(encoding="utf-8") == original

    # --fix rewrites file in place and passes --strict
    assert main([str(f), "--fix", "--strict"]) == 0
    assert capsys.readouterr().out == ""
    assert f.read_text(encoding="utf-8") == "# A\n\n> s\n\n## Docs\n\n- [a](https://a.io): note\n"

    # Running --fix again is a no-op with empty diff on --dry-run
    assert main([str(f), "--fix", "--dry-run"]) == 0
    assert capsys.readouterr().out == ""


def test_cli_fix_preserves_crlf(tmp_path):
    f = tmp_path / "llms.txt"
    raw = b"# A\r\n\r\n> s\r\n\r\n## Docs\r\n\r\n- [a](https://a.io) - note\r\n"
    f.write_bytes(raw)
    assert main([str(f), "--fix"]) == 0
    assert f.read_bytes() == b"# A\r\n\r\n> s\r\n\r\n## Docs\r\n\r\n- [a](https://a.io): note\r\n"


def test_cli_fix_remaining_unfixable_error_exits_1(tmp_path, capsys):
    f = tmp_path / "llms.txt"
    f.write_text("# A\n\n> s\n\n## Docs\n\n- [bad](ftp://bad) - note\n", encoding="utf-8")
    assert main([str(f), "--fix"]) == 1
    out = capsys.readouterr().out
    assert "invalid-url" in out
    assert "link-notes-format" not in out
    assert f.read_text(encoding="utf-8") == "# A\n\n> s\n\n## Docs\n\n- [bad](ftp://bad): note\n"


def test_cli_fix_no_inline_config_and_ignore(tmp_path):
    f = tmp_path / "llms.txt"
    f.write_text(
        "# A\n\n> s\n\n## Docs\n\n"
        "<!-- llmstxt-lint-disable-next-line link-notes-format -->\n"
        "- [a](https://a.io) - note\n",
        encoding="utf-8",
    )
    assert main([str(f), "--fix", "--ignore", "link-notes-format"]) == 0
    assert "- [a](https://a.io) - note" in f.read_text(encoding="utf-8")

    assert main([str(f), "--fix", "--no-inline-config"]) == 0
    assert "- [a](https://a.io): note" in f.read_text(encoding="utf-8")


def test_cli_dry_run_requires_fix(tmp_path, capsys):
    f = tmp_path / "llms.txt"
    f.write_text("# A\n\n> s\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main([str(f), "--dry-run"])
    assert exc.value.code == 2
    assert "--dry-run requires --fix" in capsys.readouterr().err


def test_cli_fix_stdin_and_url_handling(tmp_path, monkeypatch, capsys):
    # stdin without --dry-run exits 2 with clear message
    monkeypatch.setattr("sys.stdin", io.StringIO("# A\n\n> s\n\n## Docs\n\n- [a](https://a.io) - note\n"))
    assert main(["-", "--fix"]) == 2
    assert "cannot --fix stdin" in capsys.readouterr().err

    # stdin with --fix --dry-run prints diff to stdout cleanly
    monkeypatch.setattr("sys.stdin", io.StringIO("# A\n\n> s\n\n## Docs\n\n- [a](https://a.io) - note\n"))
    assert main(["-", "--fix", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "--- -" in out
    assert "+- [a](https://a.io): note" in out

    # URL without --dry-run exits 2 without modifying earlier local files
    local = tmp_path / "llms.txt"
    orig = "# A\n\n> s\n\n## Docs\n\n- [a](https://a.io) - note\n"
    local.write_text(orig, encoding="utf-8")
    assert main([str(local), "https://example.com/llms.txt", "--fix"]) == 2
    assert "cannot --fix URL" in capsys.readouterr().err
    assert local.read_text(encoding="utf-8") == orig


def test_cli_fix_dry_run_url(capsys):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"# A\n\n> s\n\n## Docs\n\n- [a](https://a.io) - note\n")

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        url = f"http://127.0.0.1:{srv.server_port}/llms.txt"
        assert main([url, "--fix", "--dry-run"]) == 0
        out = capsys.readouterr().out
        assert f"--- {url}" in out
        assert "+- [a](https://a.io): note" in out
    finally:
        srv.shutdown()


def test_cli_fix_multiple_files_and_formats(tmp_path, capsys):
    import json
    import os

    dirty = tmp_path / "dirty.txt"
    clean = tmp_path / "clean.txt"
    dirty.write_text("# A\n\n> s\n\n## Docs\n\n- [a](https://a.io) - note\n", encoding="utf-8")
    clean.write_text("# B\n\n> s\n\n## Docs\n\n- [b](https://b.io)\n", encoding="utf-8")
    os.utime(clean, (1_000_000, 1_000_000))

    # --dry-run with --format json without -o is rejected
    with pytest.raises(SystemExit) as exc:
        main([str(dirty), "--fix", "--dry-run", "--format", "json"])
    assert exc.value.code == 2

    # --dry-run with --format json -o writes report and prints diff to stdout
    out_json = tmp_path / "report.json"
    assert main([str(dirty), str(clean), "--fix", "--dry-run", "--format", "json", "-o", str(out_json)]) == 0
    stdout = capsys.readouterr().out
    assert f"--- {dirty}" in stdout
    assert str(clean) not in stdout
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data == {str(dirty): [], str(clean): []}

    # --fix rewrites dirty, leaves clean's mtime untouched
    assert main([str(dirty), str(clean), "--fix"]) == 0
    assert clean.stat().st_mtime == 1_000_000
    assert "- [a](https://a.io): note" in dirty.read_text(encoding="utf-8")


def test_cli_fix_with_check_links(tmp_path, capsys):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_HEAD(self):
            self.send_response(404 if self.path == "/missing" else 200)
            self.end_headers()

        def do_GET(self):
            self.send_response(404 if self.path == "/missing" else 200)
            self.end_headers()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        f = tmp_path / "llms.txt"
        f.write_text(
            f"# A\n\n> s\n\n## Docs\n\n"
            f"- [Ok]({base}/ok) - note\n"
            f"- [Ok dup]({base}/ok)\n"
            f"- [Missing]({base}/missing)\n"
            f"- [Missing dup]({base}/missing)\n",
            encoding="utf-8",
        )
        assert main([str(f), "--fix", "--check-links"]) == 1
        out = capsys.readouterr().out
        # After dropping [Ok dup] (line 8) and [Missing dup] (line 10), [Missing] is line 8
        assert out.splitlines() == [f"{f}:8: error [broken-link] {base}/missing: HTTP 404"]
        assert f.read_text(encoding="utf-8") == (
            f"# A\n\n> s\n\n## Docs\n\n"
            f"- [Ok]({base}/ok): note\n"
            f"- [Missing]({base}/missing)\n"
        )
    finally:
        srv.shutdown()
