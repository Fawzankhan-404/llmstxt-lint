from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .config import Config, ConfigError, apply_config, discover_config, load_config
from .linter import Issue, lint_text
from .remote import check_links, fetch, is_url
from .sarif import to_sarif
from .suppress import apply as apply_suppressions


def _kind(name: str, forced: bool) -> str:
    return "full" if forced or name.rstrip("/").endswith("llms-full.txt") else "llms"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="llmstxt-lint", description="Lint llms.txt and llms-full.txt files or URLs.")
    ap.add_argument("files", nargs="+", help="Files or http(s) URLs to lint ('-' for stdin)")
    ap.add_argument("--config", help="Path to .llmstxt-lint.toml or pyproject.toml")
    ap.add_argument("--format", choices=["text", "json", "sarif"], default=None)
    ap.add_argument("--output", "-o", help="Write the report to this file instead of stdout")
    ap.add_argument("--strict", action=argparse.BooleanOptionalAction, default=None, help="Treat warnings as errors")
    ap.add_argument("--ignore", default=None, help="Comma-separated rule ids to ignore")
    ap.add_argument("--full", action=argparse.BooleanOptionalAction, default=None,
                    help="Treat input as llms-full.txt (auto for *llms-full.txt)")
    ap.add_argument("--check-links", action=argparse.BooleanOptionalAction, default=None,
                    help="Check that linked URLs respond (network)")
    ap.add_argument("--base-url", default=None, help="Resolve relative links against this URL with --check-links")
    ap.add_argument("--timeout", type=float, default=None, help="Network timeout in seconds (default 10)")
    ap.add_argument("--concurrency", type=int, default=None, help="Parallel link checks (default 8)")
    ap.add_argument("--inline-config", action=argparse.BooleanOptionalAction, default=None,
                    help="Honour <!-- llmstxt-lint-disable --> comments in files")
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args(argv)

    explicit_cfg: Config | None = None
    if a.config is not None:
        try:
            explicit_cfg = load_config(a.config)
        except ConfigError as e:
            print(f"llmstxt-lint: {e}", file=sys.stderr)
            return 2

    cli_ignored = None if a.ignore is None else {r.strip() for r in a.ignore.split(",") if r.strip()}
    discovered: dict[Path, Config] = {}
    warned: set[str] = set()

    def _warn(msg: str) -> None:
        if msg not in warned:
            warned.add(msg)
            print(msg, file=sys.stderr)

    report: dict[str, list[Issue]] = {}
    failed = False
    first_cfg: Config | None = explicit_cfg

    for f in a.files:
        if explicit_cfg is not None:
            cfg = explicit_cfg
        else:
            start_dir = Path.cwd() if (f == "-" or is_url(f)) else Path(os.path.abspath(f)).parent
            if start_dir not in discovered:
                try:
                    discovered[start_dir] = discover_config(start_dir, warn=_warn)
                except ConfigError as e:
                    print(f"llmstxt-lint: {e}", file=sys.stderr)
                    return 2
            cfg = discovered[start_dir]
            if first_cfg is None or (first_cfg.source is None and cfg.source is not None):
                first_cfg = cfg

        full = cfg.full if a.full is None else a.full
        do_check_links = cfg.check_links if a.check_links is None else a.check_links
        base = cfg.base_url if a.base_url is None else a.base_url
        timeout = cfg.timeout if a.timeout is None else a.timeout
        concurrency = cfg.concurrency if a.concurrency is None else a.concurrency
        inline_config = cfg.inline_config if a.inline_config is None else a.inline_config
        strict = cfg.strict if a.strict is None else a.strict
        ignored = set(cfg.ignore) if cli_ignored is None else cli_ignored

        try:
            if f == "-":
                text = sys.stdin.read()
            elif is_url(f):
                text = fetch(f, timeout=timeout)
                base = base or f
            else:
                text = Path(f).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError) as e:
            if is_url(f):
                issues = apply_config([Issue(1, "fetch-error", "error", f"cannot fetch: {e}")],
                                      rules=cfg.rules, ignored=ignored)
                report[f] = issues
                if any(i.severity == "error" or strict for i in issues):
                    failed = True
                continue
            print(f"{f}: cannot read: {e}", file=sys.stderr)
            return 2

        issues = lint_text(text, kind=_kind(f, full))
        if do_check_links:
            issues += check_links(text, base=base, timeout=timeout, concurrency=concurrency,
                                  exclude=cfg.exclude_links)
            issues.sort(key=lambda i: (i.line, i.rule))
        if inline_config:
            issues = apply_suppressions(text, issues)
        issues = apply_config(issues, rules=cfg.rules, ignored=ignored)
        report[f] = issues
        if any(i.severity == "error" or strict for i in issues):
            failed = True

    fmt = a.format if a.format is not None else (first_cfg.format if first_cfg is not None else "text")
    if fmt == "json":
        out = json.dumps({f: [i.to_dict() for i in v] for f, v in report.items()}, indent=2)
    elif fmt == "sarif":
        out = json.dumps(to_sarif(report), indent=2)
    else:
        out = "\n".join(f"{f}:{i.line}: {i.severity} [{i.rule}] {i.message}" for f, v in report.items() for i in v)
    if a.output:
        Path(a.output).write_text(out + "\n", encoding="utf-8")
    elif out:
        print(out)
    if fmt == "text":
        total = sum(len(v) for v in report.values())
        print(f"{total} issue(s) in {len(report)} file(s)", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
