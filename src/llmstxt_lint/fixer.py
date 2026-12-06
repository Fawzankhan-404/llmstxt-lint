"""Safe autofixes for unambiguous lint issues."""
from __future__ import annotations

import re
from typing import Iterable

from .linter import HEADING, LINK_ITEM, Issue, lint_text as _lint
from .suppress import ALL, DIRECTIVE, _rules, apply as _apply_suppressions

FIXABLE_RULES = frozenset({
    "link-notes-format",
    "duplicate-link",
    "optional-not-last",
    "unclosed-code-fence",
})

_NOTES_SEP = re.compile(
    r"^\s*(?:-{1,3}(?:\s+(?P<dnotes>.*)|\s*)|[–—:,;]\s*(?P<snotes>.*))$"
    r"|^\s+(?P<plain>.*)$"
)
_OPEN_FENCE = re.compile(r"^(?P<ws>\s*)(?P<ticks>`{3,})")


def _active_issues(text: str, kind: str, inline_config: bool, ignored: set[str]) -> list[Issue]:
    issues = _lint(text, kind=kind)
    if inline_config:
        issues = _apply_suppressions(text, issues)
    if ignored:
        issues = [i for i in issues if i.rule not in ignored]
    return issues


def _join_lines(lines: list[str], nl: str, had_trailing_nl: bool) -> str:
    if not lines:
        return ""
    return nl.join(lines) + (nl if had_trailing_nl else "")


def _fence_state(lines: list[str]) -> tuple[bool, str]:
    in_code = False
    fence = "```"
    for raw in lines:
        s = raw.lstrip()
        if s.startswith("```"):
            if not in_code:
                m = _OPEN_FENCE.match(raw)
                fence = (m["ws"] + m["ticks"]) if m else "```"
            in_code = not in_code
    return in_code, fence


def _is_disable_next_line(line: str) -> bool:
    matches = list(DIRECTIVE.finditer(line))
    return (
        bool(matches)
        and all(m["kind"] == "disable-next-line" for m in matches)
        and not DIRECTIVE.sub("", line).strip()
    )


def _suppress_state_before(lines: list[str]) -> list[tuple[frozenset[str], frozenset[str]]]:
    active: set[str] = set()
    next_line: set[str] = set()
    states: list[tuple[frozenset[str], frozenset[str]]] = []
    for line in lines:
        states.append((frozenset(active), frozenset(next_line)))
        next_line = set()
        for m in DIRECTIVE.finditer(line):
            kind, rules = m["kind"], _rules(m["rules"])
            if kind == "disable":
                active |= rules
            elif kind == "enable":
                active = set() if ALL in rules else active - rules
            elif kind == "disable-next-line":
                next_line |= rules
    states.append((frozenset(active), frozenset(next_line)))
    return states


def _optional_span(lines: list[str], opt_line: int) -> tuple[int, int]:
    opt_idx = opt_line - 1
    start = opt_idx
    while start > 0 and _is_disable_next_line(lines[start - 1]):
        start -= 1

    in_code = False
    end = len(lines)
    for idx in range(opt_idx + 1, len(lines)):
        line = lines[idx].rstrip()
        if line.lstrip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        m = HEADING.match(line)
        if m and len(m["hashes"]) == 2:
            end = idx
            break
    if end < len(lines):
        while end > opt_idx + 1 and _is_disable_next_line(lines[end - 1]):
            end -= 1
    return start, end


def _can_move_optional(lines: list[str], start: int, end: int) -> bool:
    states = _suppress_state_before(lines)
    return states[start] == states[end] == states[len(lines)]


def _move_optional_last(lines: list[str], start: int, end: int) -> list[str]:
    opt_block = lines[start:end]
    opt_body_end = len(opt_block)
    while opt_body_end > 0 and not opt_block[opt_body_end - 1].strip():
        opt_body_end -= 1
    opt_body = opt_block[:opt_body_end]
    opt_sep = opt_block[opt_body_end:]

    rest = lines[:start] + lines[end:]
    rest_body_end = len(rest)
    while rest_body_end > 0 and not rest[rest_body_end - 1].strip():
        rest_body_end -= 1
    rest_body = rest[:rest_body_end]
    eof_blanks = rest[rest_body_end:]

    return rest_body + opt_sep + opt_body + eof_blanks


def _fix_link_notes(raw: str) -> str:
    line = raw.rstrip()
    lead = len(line) - len(line.lstrip())
    indent = line[:lead]
    stripped = line[lead:]
    lm = LINK_ITEM.match(stripped)
    if not lm:
        return raw
    rest = lm["rest"]
    if not rest or rest.startswith(":"):
        return raw
    m = _NOTES_SEP.match(rest)
    if not m:
        return raw
    notes = next((m[g] for g in ("dnotes", "snotes", "plain") if m[g] is not None), "")
    notes = notes.strip()
    prefix = indent + stripped[:lm.start("rest")]
    return f"{prefix}: {notes}" if notes else prefix


def fix_text(
    text: str,
    kind: str = "llms",
    inline_config: bool = True,
    ignore: Iterable[str] = (),
) -> str:
    """Return text with safe, unambiguous lint issues fixed."""
    ignored = {ignore} if isinstance(ignore, str) else set(ignore)
    cur = text[1:] if text.startswith("\ufeff") else text
    nl = "\r\n" if "\r\n" in cur else ("\r" if "\r" in cur and "\n" not in cur else "\n")
    had_trailing_nl = cur.endswith(("\n", "\r"))
    lines = cur.splitlines()

    issues = _active_issues(cur, kind, inline_config, ignored)
    if any(i.rule == "unclosed-code-fence" for i in issues):
        in_code, fence = _fence_state(lines)
        if in_code:
            lines.append(fence)
            cur = _join_lines(lines, nl, had_trailing_nl)
            issues = _active_issues(cur, kind, inline_config, ignored)

    opt_issue = next((i for i in issues if i.rule == "optional-not-last"), None)
    if opt_issue is not None:
        in_code, _ = _fence_state(lines)
        if not in_code:
            start, end = _optional_span(lines, opt_issue.line)
            if not inline_config or _can_move_optional(lines, start, end):
                moved = _move_optional_last(lines, start, end)
                if moved != lines:
                    lines = moved
                    cur = _join_lines(lines, nl, had_trailing_nl)
                    issues = _active_issues(cur, kind, inline_config, ignored)

    dup_lines = {i.line for i in issues if i.rule == "duplicate-link"}
    notes_lines = {i.line for i in issues if i.rule == "link-notes-format"}
    if dup_lines or notes_lines:
        changed = False
        kept: list[tuple[int, str]] = []
        for n, raw in enumerate(lines, 1):
            if n in dup_lines:
                if kept and kept[-1][0] == n - 1 and _is_disable_next_line(kept[-1][1]):
                    kept.pop()
                changed = True
                continue
            if n in notes_lines:
                fixed_line = _fix_link_notes(raw)
                if fixed_line != raw:
                    changed = True
                    raw = fixed_line
            kept.append((n, raw))
        if changed:
            lines = [raw for _, raw in kept]
            cur = _join_lines(lines, nl, had_trailing_nl)

    return cur
