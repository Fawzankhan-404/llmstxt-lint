from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

from . import __version__
from .consistency import check_consistency
from .linter import Issue, lint_text
from .remote import check_links, fetch, is_url
from .sarif import to_sarif
from .suppress import apply as apply_suppressions


def _kind(name: str, forced: bool) -> str:
    return "full" if forced or name.rstrip("/").endswith("llms-full.txt") else "llms"


def _pair_info(f: str, kind: str) -> tuple[str, tuple, str] | None:
    """Return (role, location_key, prefix) for pairing llms.txt with llms-full.txt."""
    if f == "-":
        return None
    if is_url(f):
        p = urlparse(f)
        path = p.path.rstrip("/")
        dir_part, name = path.rsplit("/", 1) if "/" in path else ("", path)
        loc: tuple = ("url", p.scheme.lower(), p.netloc.lower(), dir_part)
    else:
        abs_path = Path(os.path.abspath(f))
        name = abs_path.name
        loc = ("path", abs_path.parent)
    if kind == "full" and name.endswith("llms-full.txt"):
        return ("full", loc, name[: -len("llms-full.txt")])
    if kind == "llms" and name.endswith("llms.txt"):
        return ("llms", loc, name[: -len("llms.txt")])
    return None


def _display_name(f: str) -> str:
    if is_url(f):
        return urlparse(f).path.rstrip("/").rsplit("/", 1)[-1] or "llms.txt"
    return Path(f).name


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="llmstxt-lint",
        description="Lint llms.txt and llms-full.txt files or URLs.",
    )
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
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args(argv)
    ignored = {r.strip() for r in a.ignore.split(",") if r.strip()}
    report: dict[str, list[Issue]] = {}
    parsed: dict[str, tuple[str, str, str | None, list[Issue]]] = {}
    for f in a.files:
        report[f] = []
        base = a.base_url
        try:
            if f == "-":
                text = sys.stdin.read()
            elif is_url(f):
                text = fetch(f, timeout=a.timeout)
                base = base or f
            else:
                text = Path(f).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError) as e:
            if is_url(f):
                issue = Issue(1, "fetch-error", "error", f"cannot fetch: {e}")
                report[f] = [issue] if issue.rule not in ignored else []
                continue
            print(f"{f}: cannot read: {e}", file=sys.stderr)
            return 2
        kind = _kind(f, a.full)
        issues = lint_text(text, kind=kind)
        if a.check_links:
            issues += check_links(text, base=base, timeout=a.timeout, concurrency=a.concurrency)
            issues.sort(key=lambda i: (i.line, i.rule))
        parsed[f] = (kind, text, base, issues)

    groups: dict[tuple[tuple, str], dict[str, list[str]]] = {}
    for f, (kind, _text, _base, issues) in parsed.items():
        if any(i.rule in ("empty-file", "html-content") for i in issues):
            continue
        info = _pair_info(f, kind)
        if info is not None:
            role, loc, prefix = info
            groups.setdefault((loc, prefix), {"llms": [], "full": []})[role].append(f)

    for group in groups.values():
        for lf in group["llms"]:
            for ff in group["full"]:
                _, ltext, lbase, lissues = parsed[lf]
                _, ftext, _fbase, fissues = parsed[ff]
                lx, fx = check_consistency(
                    ltext,
                    ftext,
                    base=lbase,
                    llms_name=_display_name(lf),
                    full_name=_display_name(ff),
                    inline_config=not a.no_inline_config,
                )
                for item in lx:
                    if item not in lissues:
                        lissues.append(item)
                for item in fx:
                    if item not in fissues:
                        fissues.append(item)

    for f, (_kind_val, text, _base, issues) in parsed.items():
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
    if a.output:
        Path(a.output).write_text(out + "\n", encoding="utf-8")
    elif out:
        print(out)
    if a.format == "text":
        total = sum(len(v) for v in report.values())
        print(f"{total} issue(s) in {len(report)} file(s)", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
