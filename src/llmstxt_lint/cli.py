from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

from . import __version__
from .linter import Issue, lint_text
from .remote import (
    DEFAULT_PER_HOST_CONCURRENCY,
    DEFAULT_PER_HOST_DELAY,
    RobotsCache,
    check_links,
    fetch,
    is_url,
)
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
    ap.add_argument("--per-host-concurrency", type=int, default=DEFAULT_PER_HOST_CONCURRENCY,
                    help=f"Max parallel link checks per host (default {DEFAULT_PER_HOST_CONCURRENCY})")
    ap.add_argument("--per-host-delay", type=float, default=DEFAULT_PER_HOST_DELAY,
                    help="Minimum delay in seconds between requests to the same host (default 0)")
    ap.add_argument("--respect-robots", action="store_true",
                    help="Check each origin's robots.txt before fetching links with --check-links")
    ap.add_argument("--max-links", type=int, default=None,
                    help="Maximum unique links to check per run with --check-links")
    ap.add_argument("--no-inline-config", action="store_true",
                    help="Ignore <!-- llmstxt-lint-disable --> comments in files")
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args(argv)
    if a.per_host_concurrency < 1:
        ap.error("--per-host-concurrency must be >= 1")
    if not math.isfinite(a.per_host_delay) or a.per_host_delay < 0:
        ap.error("--per-host-delay must be a finite number >= 0")
    if a.max_links is not None and a.max_links < 0:
        ap.error("--max-links must be >= 0")
    ignored = {r.strip() for r in a.ignore.split(",") if r.strip()}
    remaining_links = a.max_links
    robots_cache = RobotsCache(timeout=a.timeout) if (a.check_links and a.respect_robots) else None
    report: dict[str, list[Issue]] = {}
    for f in a.files:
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
                report[f] = [Issue(1, "fetch-error", "error", f"cannot fetch: {e}")]
                continue
            print(f"{f}: cannot read: {e}", file=sys.stderr)
            return 2
        issues = lint_text(text, kind=_kind(f, a.full))
        if a.check_links:
            link_stats: dict[str, int] = {}
            issues += check_links(
                text,
                base=base,
                timeout=a.timeout,
                concurrency=a.concurrency,
                per_host_concurrency=a.per_host_concurrency,
                per_host_delay=a.per_host_delay,
                respect_robots=a.respect_robots,
                max_links=remaining_links,
                robots_cache=robots_cache,
                stats=link_stats,
            )
            if remaining_links is not None:
                remaining_links = max(0, remaining_links - link_stats["checked"])
                if link_stats["truncated"]:
                    print(
                        f"{f}: warning: --max-links capped link checking at {link_stats['checked']} "
                        f"of {link_stats['total']} unique link(s)",
                        file=sys.stderr,
                    )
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
