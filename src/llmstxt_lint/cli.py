from __future__ import annotations

import argparse
import difflib
import json
import sys
from pathlib import Path

from . import __version__
from .fixer import fix_text
from .linter import Issue, lint_text
from .remote import check_links, fetch, is_url
from .sarif import to_sarif
from .suppress import apply as apply_suppressions


def _kind(name: str, forced: bool) -> str:
    return "full" if forced or name.rstrip("/").endswith("llms-full.txt") else "llms"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="llmstxt-lint", description="Lint llms.txt and llms-full.txt files or URLs.")
    ap.add_argument("files", nargs="+", help="Files or http(s) URLs to lint ('-' for stdin)")
    ap.add_argument("--format", choices=["text", "json", "sarif"], default="text")
    ap.add_argument("--output", "-o", help="Write the report to this file instead of stdout")
    ap.add_argument("--strict", action="store_true", help="Treat warnings as errors")
    ap.add_argument("--ignore", default="", help="Comma-separated rule ids to ignore")
    ap.add_argument("--full", action="store_true", help="Treat input as llms-full.txt (auto for *llms-full.txt)")
    ap.add_argument("--check-links", action="store_true", help="Check that linked URLs respond (network)")
    ap.add_argument("--base-url", help="Resolve relative links against this URL with --check-links")
    ap.add_argument("--timeout", type=float, default=10.0, help="Network timeout in seconds (default 10)")
    ap.add_argument("--concurrency", type=int, default=8, help="Parallel link checks (default 8)")
    ap.add_argument("--no-inline-config", action="store_true",
                    help="Ignore <!-- llmstxt-lint-disable --> comments in files")
    ap.add_argument("--fix", action="store_true", help="Automatically fix safe issues in place")
    ap.add_argument("--dry-run", action="store_true",
                    help="With --fix, print a unified diff to stdout without modifying files")
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args(argv)
    if a.dry_run and not a.fix:
        ap.error("--dry-run requires --fix")
    if a.dry_run and a.format != "text" and not a.output:
        ap.error("--dry-run cannot be used with --format json/sarif without --output")
    if a.fix and not a.dry_run:
        for f in a.files:
            if f == "-":
                print("-: cannot --fix stdin in place (use --dry-run)", file=sys.stderr)
                return 2
            if is_url(f):
                print(f"{f}: cannot --fix URL in place (use --dry-run)", file=sys.stderr)
                return 2
    ignored = {r.strip() for r in a.ignore.split(",") if r.strip()}
    report: dict[str, list[Issue]] = {}
    diffs: list[str] = []
    fixed_count = 0
    for f in a.files:
        base = a.base_url
        try:
            if f == "-":
                text = sys.stdin.read()
            elif is_url(f):
                text = fetch(f, timeout=a.timeout)
                base = base or f
            else:
                with open(f, "r", encoding="utf-8", newline="") as fh:
                    text = fh.read()
        except (OSError, UnicodeDecodeError, ValueError) as e:
            if is_url(f):
                report[f] = [Issue(1, "fetch-error", "error", f"cannot fetch: {e}")]
                continue
            print(f"{f}: cannot read: {e}", file=sys.stderr)
            return 2
        kind = _kind(f, a.full)
        if a.fix:
            fixed = fix_text(text, kind=kind, inline_config=not a.no_inline_config, ignore=ignored)
            if fixed != text:
                fixed_count += 1
                if a.dry_run:
                    diff = "\n".join(difflib.unified_diff(
                        text.splitlines(), fixed.splitlines(),
                        fromfile=f, tofile=f, lineterm="",
                    ))
                    if diff:
                        diffs.append(diff)
                else:
                    try:
                        with open(f, "w", encoding="utf-8", newline="") as fh:
                            fh.write(fixed)
                    except OSError as e:
                        print(f"{f}: cannot write: {e}", file=sys.stderr)
                        return 2
            text = fixed
        issues = lint_text(text, kind=kind)
        if a.check_links:
            issues += check_links(text, base=base, timeout=a.timeout, concurrency=a.concurrency)
            issues.sort(key=lambda i: (i.line, i.rule))
        if not a.no_inline_config:
            issues = apply_suppressions(text, issues)
        report[f] = [i for i in issues if i.rule not in ignored]
    failed = any(i.severity == "error" or a.strict for v in report.values() for i in v)
    if a.format == "json":
        out = json.dumps({f: [i.to_dict() for i in v] for f, v in report.items()}, indent=2)
    elif a.format == "sarif":
        out = json.dumps(to_sarif(report), indent=2)
    else:
        out = "\n".join(f"{f}:{i.line}: {i.severity} [{i.rule}] {i.message}" for f, v in report.items() for i in v)
    if diffs:
        print("\n".join(diffs))
    if a.output:
        Path(a.output).write_text(out + "\n", encoding="utf-8")
    elif out:
        print(out)
    if a.format == "text":
        total = sum(len(v) for v in report.values())
        if a.fix:
            verb = "would fix" if a.dry_run else "fixed"
            print(f"{total} issue(s) in {len(report)} file(s) ({verb} {fixed_count} file(s))", file=sys.stderr)
        else:
            print(f"{total} issue(s) in {len(report)} file(s)", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
