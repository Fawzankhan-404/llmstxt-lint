import http.server
import json
import threading

import pytest

from llmstxt_lint import check_consistency, lint_text
from llmstxt_lint.cli import main

PAGE_BODY = (
    "Detailed guide covering installation, configuration, and usage examples "
    "for developers."
)


def _pad(title: str, body: str = PAGE_BODY) -> str:
    return f"# {title}\n\n{body}\n\n"


def test_matching_by_title_normalization():
    llms = (
        "# Project\n\n> Summary\n\n## Docs\n\n"
        "- [Quick-Start: Guide!](https://x.dev/a.md)\n"
        "- [`useState()` Hook](https://x.dev/b.md)\n"
        "- [What's New?](https://x.dev/c.md)\n"
        "- [Auth](https://x.dev/d.md)\n"
    )
    full = (
        _pad("Quick Start Guide {#quick-start}")
        + _pad("useState Hook")
        + _pad("Whats New")
        + _pad("Auth | Project Docs")
    )
    llms_issues, full_issues = check_consistency(llms, full)
    assert llms_issues == []
    assert full_issues == []


def test_matching_by_h2_headings():
    llms = (
        "# Project\n\n> Summary\n\n## Docs\n\n"
        "- [Installation](/docs/install.md)\n"
        "- [Routing](/docs/routing.md)\n"
    )
    full = (
        "# Project\n\n"
        f"## Installation\n\n{PAGE_BODY}\n\n"
        f"## Routing\n\n{PAGE_BODY}\n"
    )
    llms_issues, full_issues = check_consistency(llms, full)
    assert llms_issues == []
    assert full_issues == []


def test_matching_by_url_metadata_and_slug():
    llms = (
        "# Site\n\n> Summary\n\n## Docs\n\n"
        "- [First](https://www.example.com/docs/alpha.md)\n"
        "- [Second](/docs/beta/index.html#top)\n"
        "- [Third](./gamma.md)\n"
        "- [Fourth](https://example.com/docs/delta)\n"
        "- [Click here](/docs/getting-started.md)\n"
        "- [XML Page](/docs/xml-guide.md)\n"
        "- [Comment Page](/docs/comment-guide.md)\n"
    )
    full = (
        "# Custom Alpha Title\n"
        "Source: https://example.com/docs/alpha\n\n"
        f"{PAGE_BODY}\n\n"
        "---\n"
        "title: Beta Renamed\n"
        "url: /docs/beta/\n"
        "---\n\n"
        f"{PAGE_BODY}\n\n"
        "# [Gamma Link Heading](https://example.com/v2/gamma.md)\n\n"
        f"{PAGE_BODY}\n\n"
        "# Unrelated Delta Heading\n"
        "https://example.com/docs/delta.md\n\n"
        f"{PAGE_BODY}\n\n"
        "# Getting Started\n\n"
        f"{PAGE_BODY}\n\n"
        '<doc title="Custom XML" url="/docs/xml-guide">\n'
        f"{PAGE_BODY}\n</doc>\n\n"
        "<!-- source: /docs/comment-guide.md -->\n"
        "# Comment Heading\n\n"
        f"{PAGE_BODY}\n"
    )
    llms_issues, full_issues = check_consistency(
        llms, full, base="https://example.com/v2/llms.txt"
    )
    assert llms_issues == []
    assert full_issues == []


def test_host_mismatch_does_not_match():
    llms = (
        "# Site\n\n> Summary\n\n## Docs\n\n"
        "- [Alpha](https://a.dev/guide.md)\n"
        "- [Beta](https://b.dev/guide.md)\n"
    )
    full = (
        "# Different A\nSource: https://a.dev/guide.md\n\n"
        f"{PAGE_BODY}\n\n"
        "# Extra Page\n\n"
        f"{PAGE_BODY}\n"
    )
    llms_issues, _ = check_consistency(llms, full)
    assert [(i.line, i.rule) for i in llms_issues] == [(8, "missing-in-full")]


def test_system_preamble_ignored_for_matching_and_size():
    llms = (
        "# Hono\n\n> Fast web framework\n\n## Docs\n\n"
        "- [Getting Started](https://hono.dev/docs/getting-started.md)\n"
        "- [Middleware](https://hono.dev/docs/middleware.md)\n"
    )
    # Huge <SYSTEM> preamble mentioning Middleware must neither satisfy
    # Middleware nor hide full-too-small when actual doc body is tiny.
    preamble = (
        "<SYSTEM>\n"
        "Instructions for agents.\n"
        "```markdown\n# Fake Fence\n```\n"
        "# Middleware\n"
        "Source: https://hono.dev/docs/middleware.md\n"
        + ("padding words " * 25)
        + "\n</SYSTEM>\n\n"
    )
    full = preamble + "# Getting Started\n\nShort stub.\n"
    llms_issues, full_issues = check_consistency(llms, full)
    assert [(i.line, i.rule) for i in llms_issues] == [(8, "missing-in-full")]
    assert [(i.line, i.rule) for i in full_issues] == [(1, "full-too-small")]


def test_system_tag_inside_code_block_preserved():
    llms = (
        "# Site\n\n> Summary\n\n## Docs\n\n"
        "- [Prompts](https://x.dev/prompts.md)\n"
    )
    full = (
        "# Prompts\n\n"
        "Use a system block like this:\n\n"
        "```xml\n"
        "<SYSTEM>You are helpful.</SYSTEM>\n"
        "```\n\n"
        f"{PAGE_BODY}\n"
    )
    llms_issues, full_issues = check_consistency(llms, full)
    assert llms_issues == []
    assert full_issues == []


def test_code_fences_ignored_and_self_links_skipped():
    llms = (
        "# Site\n\n> Summary\n\n## Docs\n\n"
        "- [Present](/present.md)\n"
        "- [Present Again](/present.md)\n"
        "- [Missing](/missing.md)\n"
        "- [Full Docs](/llms-full.txt)\n"
        "```\n- [Inside Code](/code.md)\n```\n"
    )
    full = (
        "# Present\n\n"
        f"{PAGE_BODY}\n\n{PAGE_BODY}\n\n"
        "```markdown\n"
        "# Missing\n"
        "Source: /missing.md\n"
        "```\n"
    )
    llms_issues, full_issues = check_consistency(llms, full)
    assert [(i.line, i.rule, i.severity) for i in llms_issues] == [
        (9, "missing-in-full", "warning")
    ]
    assert "Missing" in llms_issues[0].message
    assert full_issues == []


def test_full_too_small_variants():
    llms = (
        "# Site\n\n> Summary\n\n## Docs\n\n"
        + "".join(f"- [Page {n}](/p{n}.md)\n" for n in range(1, 7))
    )
    # 1. Smaller than llms.txt
    _, full_issues = check_consistency(llms, "# Page 1\n\nTiny.\n")
    assert [(i.line, i.rule) for i in full_issues] == [(1, "full-too-small")]
    assert "smaller than" in full_issues[0].message

    # 2. Accidental copy of llms.txt (same content)
    llms_copy_issues, full_copy_issues = check_consistency(llms, llms)
    assert len(llms_copy_issues) == 6
    assert all(i.rule == "missing-in-full" for i in llms_copy_issues)
    assert [(i.line, i.rule) for i in full_copy_issues] == [(1, "full-too-small")]
    assert "no larger than" in full_copy_issues[0].message

    # 3. Larger than llms.txt (>142 chars) but < 50 chars per page (<300 chars)
    tiny_per_page = "".join(
        f"# Page {n}\n\nShort stub text here.\n\n" for n in range(1, 7)
    )
    assert len(llms) < len(tiny_per_page) < 6 * 50
    _, full_small_issues = check_consistency(llms, tiny_per_page)
    assert [(i.line, i.rule) for i in full_small_issues] == [(1, "full-too-small")]
    assert "suspiciously small" in full_small_issues[0].message

    # 4. Long headings only, zero prose content
    headings_only = "".join(
        f"# Page {n} with a very long descriptive heading title\n\n"
        for n in range(1, 7)
    )
    assert len(headings_only) > 6 * 50
    _, full_no_prose = check_consistency(llms, headings_only)
    assert [(i.line, i.rule) for i in full_no_prose] == [(1, "full-too-small")]
    assert "very little page content" in full_no_prose[0].message


def test_cli_exit_codes_ignore_and_order(tmp_path, capsys):
    llms = tmp_path / "llms.txt"
    full = tmp_path / "llms-full.txt"
    llms.write_text(
        "# Site\n\n> Summary\n\n## Docs\n\n"
        "- [Alpha](/alpha.md)\n"
        "- [Beta](/beta.md)\n"
    )
    full.write_text("# Alpha\n\nShort.\n")

    # Warnings only -> exit 0 without --strict
    assert main([str(llms), str(full)]) == 0
    out = capsys.readouterr().out
    assert "missing-in-full" in out
    assert "full-too-small" in out

    # Reverse argument order produces the same findings
    assert main([str(full), str(llms), "--strict"]) == 1
    out_rev = capsys.readouterr().out
    assert "missing-in-full" in out_rev
    assert "full-too-small" in out_rev

    # Ignoring both rules makes --strict pass
    assert (
        main([
            str(llms),
            str(full),
            "--strict",
            "--ignore",
            "missing-in-full,full-too-small",
        ])
        == 0
    )
    capsys.readouterr()


def test_inline_suppressions_and_no_inline_config(tmp_path, capsys):
    llms = tmp_path / "llms.txt"
    full = tmp_path / "llms-full.txt"
    llms.write_text(
        "# Site\n\n> Summary\n\n## Docs\n\n"
        "- [Alpha](/alpha.md)\n"
        "<!-- llmstxt-lint-disable-next-line missing-in-full -->\n"
        "- [Beta](/beta.md)\n"
        "<!-- llmstxt-lint-disable missing-in-full -->\n"
        "- [Gamma](/gamma.md)\n"
        "<!-- llmstxt-lint-enable missing-in-full -->\n"
    )
    full.write_text(
        "<!-- llmstxt-lint-disable-file full-too-small -->\n"
        "# Alpha\n\nShort.\n"
    )
    assert main([str(llms), str(full), "--strict"]) == 0
    assert main([str(llms), str(full), "--strict", "--no-inline-config"]) == 1

    # Disabling missing-in-full from inside llms-full.txt also works
    full.write_text(
        "<!-- llmstxt-lint-disable-file missing-in-full, full-too-small -->\n"
        "# Alpha\n\nShort.\n"
    )
    llms.write_text(
        "# Site\n\n> Summary\n\n## Docs\n\n"
        "- [Alpha](/alpha.md)\n"
        "- [Beta](/beta.md)\n"
    )
    assert main([str(llms), str(full), "--strict"]) == 0
    assert main([str(llms), str(full), "--strict", "--no-inline-config"]) == 1

    # Disabling a different rule on the link line does not hide missing-in-full
    llms.write_text(
        "# Site\n\n> Summary\n\n## Docs\n\n"
        "- [Alpha](/alpha.md)\n"
        "<!-- llmstxt-lint-disable-next-line link-notes-format -->\n"
        "- [Beta](/beta.md) - note\n"
    )
    full.write_text(_pad("Alpha", PAGE_BODY + " Additional explanation."))
    capsys.readouterr()
    assert main([str(llms), str(full), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [i["rule"] for i in data[str(llms)]] == ["missing-in-full"]
    assert data[str(full)] == []

    # Disabling missing-in-full via disable-file inside llms.txt works
    llms.write_text(
        "# Site\n\n> Summary\n\n## Docs\n\n"
        "- [Alpha](/alpha.md)\n"
        "- [Beta](/beta.md)\n"
        "<!-- llmstxt-lint-disable-file missing-in-full -->\n"
    )
    assert main([str(llms), str(full), "--strict"]) == 0


def test_json_and_sarif_output(tmp_path, capsys):
    llms = tmp_path / "llms.txt"
    full = tmp_path / "llms-full.txt"
    llms.write_text(
        "# Site\n\n> Summary\n\n## Docs\n\n"
        "- [Alpha](/alpha.md)\n"
        "- [Beta](/beta.md)\n"
    )
    full.write_text("# Alpha\n\nShort.\n")

    assert main([str(llms), str(full), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [i["rule"] for i in data[str(llms)]] == ["missing-in-full"]
    assert data[str(llms)][0]["line"] == 8
    assert [i["rule"] for i in data[str(full)]] == ["full-too-small"]
    assert data[str(full)][0]["line"] == 1

    sarif_out = tmp_path / "out.sarif"
    assert (
        main([str(llms), str(full), "--format", "sarif", "-o", str(sarif_out)])
        == 0
    )
    sarif = json.loads(sarif_out.read_text())
    assert sarif["version"] == "2.1.0"
    run = sarif["runs"][0]
    rule_ids = {r["id"] for r in run["tool"]["driver"]["rules"]}
    assert rule_ids == {"missing-in-full", "full-too-small"}
    assert {r["ruleId"] for r in run["results"]} == rule_ids
    assert all(
        r["locations"][0]["physicalLocation"]["region"]["startLine"] >= 1
        for r in run["results"]
    )


def test_no_op_single_file_and_unrelated_pairs(tmp_path):
    d1 = tmp_path / "a"
    d2 = tmp_path / "b"
    d1.mkdir()
    d2.mkdir()

    a_llms = d1 / "llms.txt"
    a_full = d1 / "llms-full.txt"
    b_llms = d2 / "llms.txt"
    b_full = d2 / "llms-full.txt"

    a_llms.write_text(
        "# Site A\n\n> Summary\n\n## Docs\n\n- [Alpha](/alpha.md)\n"
    )
    a_full.write_text(_pad("Alpha"))
    b_llms.write_text(
        "# Site B\n\n> Summary\n\n## Docs\n\n- [Beta](/beta.md)\n"
    )
    b_full.write_text(_pad("Beta"))

    # Single file alone is unaffected
    assert main([str(a_llms), "--strict"]) == 0
    assert main([str(a_full), "--strict"]) == 0

    # Two files from different directories do not pair
    assert main([str(a_llms), str(b_full), "--strict"]) == 0

    # Two complete pairs in one invocation do not cross-contaminate
    assert main([str(a_llms), str(a_full), str(b_llms), str(b_full), "--strict"]) == 0

    # Different prefixes in same directory do not pair; matching prefixes do
    p1 = d1 / "api-llms.txt"
    p2 = d1 / "web-llms-full.txt"
    p1.write_text("# API\n\n> Summary\n\n## Docs\n\n- [Auth](/auth.md)\n")
    p2.write_text(_pad("Home"))
    assert main([str(p1), str(p2), "--strict"]) == 0

    p1_full = d1 / "api-llms-full.txt"
    p1_full.write_text("# Home\n\nShort.\n")
    assert main([str(p1), str(p1_full), "--strict"]) == 1

    # --full forces everything to full mode -> no llms.txt to pair
    assert main([str(a_llms), str(b_full), "--full", "--strict"]) == 0

    # Standalone lint_text API remains unchanged
    assert lint_text(a_llms.read_text()) == []
    assert lint_text(a_full.read_text(), kind="full") == []


def test_empty_or_html_skips_consistency(tmp_path, capsys):
    llms = tmp_path / "llms.txt"
    full = tmp_path / "llms-full.txt"
    llms.write_text("# Site\n\n> Summary\n\n## Docs\n\n- [A](/a.md)\n")
    full.write_text("<!DOCTYPE html><html></html>")
    assert main([str(llms), str(full)]) == 1
    out = capsys.readouterr().out
    assert "html-content" in out
    assert "missing-in-full" not in out
    assert "full-too-small" not in out


class _PairHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        pages = {
            "/docs/llms.txt": (
                "# Remote\n\n> Summary\n\n## Docs\n\n"
                "- [Guide](./guide.md)\n"
                "- [Missing](./missing.md)\n"
            ),
            "/docs/llms-full.txt": (
                "<SYSTEM>Remote preamble</SYSTEM>\n\n"
                "# Renamed Guide\n"
                "Source: /docs/guide.md\n\n"
                + PAGE_BODY
            ),
            "/other/llms-full.txt": "# Other\n\n" + PAGE_BODY,
        }
        body = pages.get(self.path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode("utf-8"))


@pytest.fixture(scope="module")
def pair_server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _PairHandler)
    thr = threading.Thread(target=srv.serve_forever, daemon=True)
    thr.start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_remote_url_pairing(pair_server, capsys):
    # Matching URL path prefix resolves relative ./guide.md and flags ./missing.md
    assert (
        main([
            f"{pair_server}/docs/llms.txt",
            f"{pair_server}/docs/llms-full.txt",
            "--format",
            "json",
        ])
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert [i["rule"] for i in data[f"{pair_server}/docs/llms.txt"]] == [
        "missing-in-full"
    ]
    assert data[f"{pair_server}/docs/llms-full.txt"] == []

    # Different URL directory path does not pair
    assert (
        main([
            f"{pair_server}/docs/llms.txt",
            f"{pair_server}/other/llms-full.txt",
            "--strict",
        ])
        == 0
    )
    capsys.readouterr()


def test_relative_url_resolution_with_base():
    base = "https://example.com/docs/llms.txt"

    # Relative ./guide.md in llms.txt must not falsely match other host or wrong dir
    llms = (
        "# Docs\n\n> Summary\n\n## Guides\n\n"
        "- [My Guide](./guide.md)\n"
        "- [Root Link](/guide.md)\n"
    )
    full = (
        "# Alpha\n"
        "Source: https://other.com/docs/guide.md\n\n"
        f"{PAGE_BODY}\n\n"
        "# Beta\n"
        "Source: https://example.com/guide.md\n\n"
        f"{PAGE_BODY}\n"
    )
    llms_issues, full_issues = check_consistency(llms, full, base=base)
    assert [(i.line, i.rule) for i in llms_issues] == [(7, "missing-in-full")]
    assert full_issues == []

    # Root-relative /guide.md must not match other.com/guide.md either
    full_other_root = (
        "# Alpha\n"
        "Source: https://other.com/guide.md\n\n"
        f"{PAGE_BODY}\n\n"
        f"{PAGE_BODY}\n"
    )
    llms_issues_other, _ = check_consistency(llms, full_other_root, base=base)
    assert [(i.line, i.rule) for i in llms_issues_other] == [
        (7, "missing-in-full"),
        (8, "missing-in-full"),
    ]

    # Relative Source: ./guide.md in llms-full.txt resolves against base too
    llms_abs = (
        "# Docs\n\n> Summary\n\n## Guides\n\n"
        "- [Doc Page](https://example.com/docs/guide.md)\n"
        "- [Other Host](https://other.com/docs/guide.md)\n"
    )
    full_rel = (
        "# Guide Title\n"
        "Source: ./guide.md\n\n"
        f"{PAGE_BODY}\n\n"
        f"{PAGE_BODY}\n"
    )
    llms_issues, full_issues = check_consistency(llms_abs, full_rel, base=base)
    assert [(i.line, i.rule) for i in llms_issues] == [(8, "missing-in-full")]
    assert full_issues == []


def test_root_slash_and_slug_host_guards():
    # Root '/' matches '/' when neither has a host, but not against an explicit host
    llms = (
        "# Site\n\n> Summary\n\n## Docs\n\n"
        "- [Home Page](/)\n"
    )
    full_rel = f"# Landing\nSource: /\n\n{PAGE_BODY}\n\n{PAGE_BODY}\n"
    assert check_consistency(llms, full_rel) == ([], [])

    full_host = (
        f"# Landing\nSource: https://a.dev/\n\n{PAGE_BODY}\n\n{PAGE_BODY}\n"
    )
    llms_issues, _ = check_consistency(llms, full_host)
    assert [(i.line, i.rule) for i in llms_issues] == [(7, "missing-in-full")]

    # Slug fallback blocked across conflicting hosts (with or without base)
    llms_ext = (
        "# Site\n\n> Summary\n\n## Docs\n\n"
        "- [Ext Label](https://b.dev/docs/guide.md)\n"
    )
    full_a = f"# Guide\nSource: https://a.dev/docs/intro.md\n\n{PAGE_BODY}\n"
    issues_no_base, _ = check_consistency(llms_ext, full_a)
    assert [(i.line, i.rule) for i in issues_no_base] == [(7, "missing-in-full")]

    full_headings_only = f"# Guide\n\n{PAGE_BODY}\n"
    issues_with_base, _ = check_consistency(
        llms_ext, full_headings_only, base="https://a.dev/llms.txt"
    )
    assert [(i.line, i.rule) for i in issues_with_base] == [(7, "missing-in-full")]


def test_multi_h1_h2_subsection_does_not_mask_missing_page():
    llms = (
        "# Site\n\n> Summary\n\n## Docs\n\n"
        "- [Intro](/intro.md)\n"
        "- [Setup](/setup.md)\n"
        "- [API](https://example.com/api.md)\n"
    )
    full = (
        "# Intro\n\n"
        f"{PAGE_BODY}\n\n"
        "## API\n\n"
        "Subsection details inside Intro.\n\n"
        "# Setup\n\n"
        f"{PAGE_BODY}\n"
    )
    llms_issues, full_issues = check_consistency(llms, full)
    assert [(i.line, i.rule) for i in llms_issues] == [(9, "missing-in-full")]
    assert full_issues == []


def test_prose_system_mentions_and_comment_before_preamble():
    llms = (
        "# Site\n\n> Summary\n\n## Docs\n\n"
        "- [Alpha](/alpha.md)\n"
        "- [Beta](/beta.md)\n"
        "- [Gamma](/gamma.md)\n"
    )
    full = (
        "<!-- llmstxt-lint-disable-file full-too-small -->\n"
        "<SYSTEM>\n"
        "Agent preamble.\n"
        "```markdown\n# Fake\n```\n"
        "</SYSTEM>\n\n"
        "# Alpha\n\n"
        "Prose mentioning <system> tag.\n\n"
        f"{PAGE_BODY}\n\n"
        "# Beta\n\n"
        f"{PAGE_BODY}\n\n"
        "# Gamma\n\n"
        "Prose mentioning closing </system> tag.\n\n"
        f"{PAGE_BODY}\n"
    )
    llms_issues, full_issues = check_consistency(llms, full)
    assert llms_issues == []
    assert full_issues == []


def test_wrapper_tags_and_multiline_comments_excluded_from_prose_and_headings():
    llms = (
        "# Site\n\n> Summary\n\n## Docs\n\n"
        "- [A](/a.md)\n"
        "- [B](/b.md)\n"
        "- [C](/c.md)\n"
    )
    # Multi-line comment containing a fake heading and lots of text, plus <doc> tags
    # with zero actual prose -> must still warn both missing-in-full and full-too-small.
    full = (
        "<!--\n"
        "# B\n"
        + ("comment padding words " * 20)
        + "\n-->\n"
        '<doc title="A" url="/a.md">\n'
        "# A\n"
        "</doc>\n"
        '<doc title="C" url="/c.md">\n'
        "# C\n"
        "</doc>\n"
    )
    llms_issues, full_issues = check_consistency(llms, full)
    assert [(i.line, i.rule) for i in llms_issues] == [(8, "missing-in-full")]
    assert [(i.line, i.rule) for i in full_issues] == [(1, "full-too-small")]


def test_pre_h2_and_optional_links_skipped_and_cli_dedup(tmp_path, capsys):
    llms = tmp_path / "llms.txt"
    full = tmp_path / "llms-full.txt"
    llms.write_text(
        "# Site\n\n> Summary\n\n"
        "- [PreH2](/pre.md)\n\n"
        "## Docs\n\n"
        "- [Alpha](/alpha.md)\n"
        "- [Beta](/beta.md)\n\n"
        "## Optional\n\n"
        "- [Changelog](https://example.com/changelog.md)\n"
    )
    full.write_text(f"# Alpha\n\n{PAGE_BODY}\n\n{PAGE_BODY}\n")

    llms_issues, full_issues = check_consistency(
        llms.read_text(), full.read_text()
    )
    # PreH2 and Optional Changelog are skipped; only Beta is flagged
    assert [(i.line, i.rule) for i in llms_issues] == [(10, "missing-in-full")]
    assert full_issues == []

    # Passing multiple aliases of full file in the same CLI run does not duplicate
    # missing-in-full on llms.txt or full-too-small on full file.
    full.write_text("# Alpha\n\nShort.\n")
    capsys.readouterr()
    assert main([str(llms), str(full), str(tmp_path / "." / "llms-full.txt"),
                 "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [i["rule"] for i in data[str(llms)]] == ["missing-in-full"]
    assert [i["rule"] for i in data[str(full)]] == ["full-too-small"]
