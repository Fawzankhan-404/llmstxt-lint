"""Cross-file consistency checks between llms.txt and llms-full.txt."""
from __future__ import annotations

import re
from pathlib import PurePosixPath
from urllib.parse import unquote, urljoin, urlparse

from .linter import HEADING, LINK_ITEM, Issue, _url_ok
from .suppress import apply as apply_suppressions
from .suppress import parse_directives

MIN_CHARS_PER_PAGE = 50
MIN_PROSE_PER_PAGE = 20

_DOC_EXTS = (".md", ".mdx", ".html", ".htm", ".txt")
_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")
_LEADING_TRIVIA_RE = re.compile(r"(?:\s+|<!--.*?-->)*", re.DOTALL)
_LEADING_SYSTEM_RE = re.compile(
    r"<system\b[^>]*>.*?</system>", re.IGNORECASE | re.DOTALL
)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_META_COMMENT_RE = re.compile(
    r"<!--\s*(?:source|url|page|link|path)\s*:\s*([^\s>]+)\s*-->",
    re.IGNORECASE,
)
_DOC_TAG_RE = re.compile(r"<(?:doc|page|article)\b([^>]*)>", re.IGNORECASE)
_WRAPPER_TAG_RE = re.compile(r"</?(?:doc|page|article)\b[^>]*>", re.IGNORECASE)
_ATTR_RE = re.compile(r"""(\w+)\s*=\s*["']([^"']+)["']""")
_META_LINE_RE = re.compile(
    r"^(?:>\s*|[-*+]\s+)?(?:source|url|link|path|permalink|href|file|canonical)"
    r"\s*:\s*(.+)$",
    re.IGNORECASE,
)
_FM_KV_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*:\s*(.*)$")
_FM_LINE_RE = re.compile(r"^(?:[A-Za-z0-9_.-]+\s*:.*|\s+-\s+.*|\s*#.*)?$")
_THEMATIC_RE = re.compile(r"^(?:-{3,}|\*{3,}|_{3,})$")
_BARE_URL_RE = re.compile(r"^<?(https?://[^\s>]+)>?$")
_STANDALONE_LINK_RE = re.compile(r"^\[([^\]]+)\]\(([^)\s]+)\)$")
_INLINE_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_ANCHOR_RE = re.compile(r"\s*\{#[^}]+\}\s*$")
_APOSTROPHE_RE = re.compile(r"['’`*~]")
_NON_WORD_RE = re.compile(r"[\W_]+")


def _fence_toggle(
    line: str, fence_char: str | None, fence_len: int
) -> tuple[bool, str | None, int]:
    """Track fenced code block state; return (is_fence_line, char, len)."""
    m = _FENCE_RE.match(line)
    if not m:
        return False, fence_char, fence_len
    marker, info = m.group(1), m.group(2)
    if fence_char is None:
        if marker[0] == "`" and "`" in info:
            return False, None, 0
        return True, marker[0], len(marker)
    if marker[0] == fence_char and len(marker) >= fence_len and not info.strip():
        return True, None, 0
    return False, fence_char, fence_len


def _strip_system_preamble(text: str) -> str:
    """Strip leading <SYSTEM>...</SYSTEM> preamble block(s) from llms-full.txt."""
    text = text.removeprefix("\ufeff")
    pos = 0
    kept: list[str] = []
    while True:
        m_trivia = _LEADING_TRIVIA_RE.match(text, pos)
        assert m_trivia is not None
        trivia_end = m_trivia.end()
        m_sys = _LEADING_SYSTEM_RE.match(text, trivia_end)
        if not m_sys:
            kept.append(text[pos:])
            break
        kept.append(text[pos:trivia_end])
        pos = m_sys.end()
    return "".join(kept)


def _strip_comments_outside_code(text: str) -> str:
    """Remove HTML comments outside fenced code blocks."""
    out: list[str] = []
    buf: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines(keepends=True):
        toggled, new_char, new_len = _fence_toggle(line, fence_char, fence_len)
        if fence_char is None and toggled:
            if buf:
                out.append(_COMMENT_RE.sub("", "".join(buf)))
                buf.clear()
            fence_char, fence_len = new_char, new_len
            out.append(line)
        elif fence_char is not None:
            out.append(line)
            if toggled:
                fence_char, fence_len = new_char, new_len
        else:
            buf.append(line)
    if buf:
        out.append(_COMMENT_RE.sub("", "".join(buf)))
    return "".join(out)


def _extract_comment_urls_and_strip(
    text: str, urls: set[tuple[str, str]], base: str | None
) -> str:
    """Extract metadata comment URLs and strip HTML comments outside code blocks."""
    out: list[str] = []
    buf: list[str] = []
    fence_char: str | None = None
    fence_len = 0

    def _flush_chunk(chunk: str) -> None:
        for cm in _META_COMMENT_RE.finditer(chunk):
            if _url_ok(cm.group(1)):
                _add_url(urls, cm.group(1), base)
        out.append(_COMMENT_RE.sub("", chunk))

    for line in text.splitlines(keepends=True):
        toggled, new_char, new_len = _fence_toggle(line, fence_char, fence_len)
        if fence_char is None and toggled:
            if buf:
                _flush_chunk("".join(buf))
                buf.clear()
            fence_char, fence_len = new_char, new_len
            out.append(line)
        elif fence_char is not None:
            out.append(line)
            if toggled:
                fence_char, fence_len = new_char, new_len
        else:
            buf.append(line)
    if buf:
        _flush_chunk("".join(buf))
    return "".join(out)


def _norm_text(s: str) -> str:
    """Normalize title/heading text ignoring case, markdown, and minor punctuation."""
    s = _ANCHOR_RE.sub("", s.strip())
    s = _INLINE_LINK_RE.sub(r"\1", s)
    s = s.replace("__", "")
    s = _APOSTROPHE_RE.sub("", s)
    return _NON_WORD_RE.sub(" ", s.lower()).strip()


def _title_variants(raw: str) -> set[str]:
    """Return normalized title candidates (handling optional ' | Site' suffix)."""
    clean = _ANCHOR_RE.sub("", raw.strip())
    clean = _INLINE_LINK_RE.sub(r"\1", clean)
    variants: set[str] = set()
    main = _norm_text(clean)
    if main:
        variants.add(main)
    if " | " in clean:
        left = _norm_text(clean.split(" | ", 1)[0])
        if left:
            variants.add(left)
    return variants


def _strip_doc_ext(seg: str) -> str:
    low = seg.lower()
    for ext in _DOC_EXTS:
        if low.endswith(ext):
            return seg[: -len(ext)]
    return seg


def _norm_url(url: str) -> tuple[str, str]:
    """Return (normalized_host, normalized_path) for matching URLs and paths."""
    p = urlparse(url.strip())
    host = p.netloc.lower().removeprefix("www.")
    raw_path = unquote(p.path or "/")
    parts = [part for part in raw_path.split("/") if part and part != "."]
    resolved: list[str] = []
    for part in parts:
        if part == "..":
            if resolved:
                resolved.pop()
        else:
            resolved.append(part)
    if resolved:
        resolved[-1] = _strip_doc_ext(resolved[-1])
        if resolved[-1].lower() == "index":
            resolved.pop()
    norm_path = "/" + "/".join(p_part.lower() for p_part in resolved)
    return host, norm_path


def _add_url(urls: set[tuple[str, str]], raw_url: str, base: str | None) -> None:
    if base and not raw_url.startswith(("http://", "https://")):
        urls.add(_norm_url(urljoin(base, raw_url)))
    else:
        urls.add(_norm_url(raw_url))


def _url_slug(url: str) -> str:
    """Extract normalized slug from the tail segment of a URL or path."""
    p = urlparse(url.strip())
    segs = [
        unquote(s)
        for s in p.path.split("/")
        if s and s not in (".", "..")
    ]
    if not segs:
        return ""
    tail = _strip_doc_ext(segs[-1])
    if tail.lower() == "index":
        if len(segs) < 2:
            return ""
        tail = _strip_doc_ext(segs[-2])
    return _norm_text(tail)


def _extract_meta_url(val: str) -> str | None:
    """Extract a URL or path from a metadata value string."""
    val = val.strip()
    m = _STANDALONE_LINK_RE.match(val)
    if m and _url_ok(m.group(2)):
        return m.group(2)
    m = _BARE_URL_RE.match(val)
    if m and _url_ok(m.group(1)):
        return m.group(1)
    if val.startswith(("<", '"', "'")) and val.endswith((">", '"', "'")):
        val = val[1:-1].strip()
    token = val.split()[0] if val else ""
    if token and _url_ok(token):
        return token
    return None


def _try_frontmatter(
    lines: list[str],
    start: int,
    titles: set[str],
    urls: set[tuple[str, str]],
    base: str | None,
) -> int | None:
    """If lines[start] starts YAML frontmatter, extract fields and return end index."""
    if lines[start].strip() != "---":
        return None
    end_idx: int | None = None
    saw_kv = False
    limit = min(len(lines), start + 26)
    for j in range(start + 1, limit):
        s = lines[j].strip()
        if s == "---":
            end_idx = j
            break
        if not _FM_LINE_RE.match(lines[j]):
            return None
        if _FM_KV_RE.match(s):
            saw_kv = True
    if end_idx is None or not saw_kv:
        return None
    for j in range(start + 1, end_idx):
        m = _FM_KV_RE.match(lines[j].strip())
        if not m:
            continue
        key, val = m.group(1).lower(), m.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1].strip()
        if not val:
            continue
        if key == "title":
            titles |= _title_variants(val)
        elif key == "slug":
            if val.startswith(("/", "./", "../")):
                _add_url(urls, val, base)
            nt = _norm_text(val)
            if nt:
                titles.add(nt)
        elif key in ("url", "source", "permalink", "path", "canonical", "href"):
            u = _extract_meta_url(val)
            if u:
                _add_url(urls, u, base)
    return end_idx


def _extract_full_targets(
    stripped_full: str, base: str | None = None
) -> tuple[set[str], set[tuple[str, str]], int]:
    """Extract normalized page titles, URLs, and non-metadata content size."""
    h1_titles: set[str] = set()
    h1_urls: set[tuple[str, str]] = set()
    h2_titles: set[str] = set()
    h2_urls: set[tuple[str, str]] = set()
    other_titles: set[str] = set()
    urls: set[tuple[str, str]] = set()
    h1_count = 0
    prose_chars = 0

    clean_full = _extract_comment_urls_and_strip(stripped_full, urls, base)
    lines = clean_full.splitlines()
    fence_char: str | None = None
    fence_len = 0
    idx = 0
    while idx < len(lines):
        raw = lines[idx]
        toggled, new_char, new_len = _fence_toggle(raw, fence_char, fence_len)
        if fence_char is None and toggled:
            fence_char, fence_len = new_char, new_len
            idx += 1
            continue
        if fence_char is not None:
            if toggled:
                fence_char, fence_len = new_char, new_len
            else:
                s = raw.strip()
                if s:
                    prose_chars += len(s)
            idx += 1
            continue

        fm_end = _try_frontmatter(lines, idx, other_titles, urls, base)
        if fm_end is not None:
            idx = fm_end + 1
            continue

        for tm in _DOC_TAG_RE.finditer(raw):
            for attr, aval in _ATTR_RE.findall(tm.group(1)):
                aname = attr.lower()
                if aname in ("title", "name"):
                    other_titles |= _title_variants(aval)
                elif aname in ("url", "href", "src", "source", "path") and _url_ok(
                    aval
                ):
                    _add_url(urls, aval, base)

        stripped = _WRAPPER_TAG_RE.sub("", raw).strip()
        if not stripped:
            idx += 1
            continue

        hm = HEADING.match(stripped)
        if hm:
            level, htext = len(hm["hashes"]), hm["text"].strip()
            if level == 1:
                h1_count += 1
                for _, link_url in _INLINE_LINK_RE.findall(htext):
                    if _url_ok(link_url):
                        _add_url(h1_urls, link_url, base)
                if htext and _url_ok(htext):
                    _add_url(h1_urls, htext, base)
                h1_titles |= _title_variants(htext)
            elif level == 2:
                for _, link_url in _INLINE_LINK_RE.findall(htext):
                    if _url_ok(link_url):
                        _add_url(h2_urls, link_url, base)
                if htext and _url_ok(htext):
                    _add_url(h2_urls, htext, base)
                h2_titles |= _title_variants(htext)
            idx += 1
            continue

        mm = _META_LINE_RE.match(stripped)
        if mm:
            u = _extract_meta_url(mm.group(1))
            if u:
                _add_url(urls, u, base)
            idx += 1
            continue

        bm = _BARE_URL_RE.match(stripped)
        if bm and _url_ok(bm.group(1)):
            _add_url(urls, bm.group(1), base)
            idx += 1
            continue

        sm = _STANDALONE_LINK_RE.match(stripped)
        if sm and _url_ok(sm.group(2)):
            _add_url(urls, sm.group(2), base)
            idx += 1
            continue

        if not _THEMATIC_RE.match(stripped):
            prose_chars += len(stripped)
        idx += 1

    titles = h1_titles | other_titles
    urls |= h1_urls
    if h1_count <= 1:
        titles |= h2_titles
        urls |= h2_urls

    return titles, urls, prose_chars


def _is_companion_self_link(url: str, llms_name: str, full_name: str) -> bool:
    """Return True if a link in llms.txt points to llms.txt or llms-full.txt itself."""
    path = urlparse(url.strip()).path.rstrip("/").lower()
    tail = PurePosixPath(path).name
    targets = {"llms.txt", "llms-full.txt", llms_name.lower(), full_name.lower()}
    return tail in targets


def _extract_llms_links(
    llms_text: str, llms_name: str, full_name: str
) -> list[tuple[int, str, str]]:
    """Extract unique valid doc links (line_no, title, url) from H2 sections."""
    out: list[tuple[int, str, str]] = []
    seen_urls: set[str] = set()
    fence_char: str | None = None
    fence_len = 0
    in_section = False
    in_optional = False
    for n, raw in enumerate(llms_text.splitlines(), 1):
        toggled, new_char, new_len = _fence_toggle(raw, fence_char, fence_len)
        if fence_char is None and toggled:
            fence_char, fence_len = new_char, new_len
            continue
        if fence_char is not None:
            if toggled:
                fence_char, fence_len = new_char, new_len
            continue
        hm = HEADING.match(raw.rstrip())
        if hm:
            level = len(hm["hashes"])
            if level == 1:
                in_section = False
                in_optional = False
            elif level == 2:
                in_section = True
                in_optional = hm["text"].strip().lower() == "optional"
            continue
        if not in_section or in_optional:
            continue
        lm = LINK_ITEM.match(raw.strip())
        if not lm:
            continue
        name, url = lm["name"].strip(), lm["url"].strip()
        if not _url_ok(url) or _is_companion_self_link(url, llms_name, full_name):
            continue
        if url in seen_urls:
            continue
        seen_urls.add(url)
        out.append((n, name, url))
    return out


def _urls_match(
    cand_urls: list[tuple[str, str]], full_urls: set[tuple[str, str]]
) -> bool:
    for chost, cpath in cand_urls:
        for fhost, fpath in full_urls:
            if cpath != fpath:
                continue
            if cpath == "/":
                if chost == fhost:
                    return True
            elif not chost or not fhost or chost == fhost:
                return True
    return False


def check_consistency(
    llms_text: str,
    full_text: str,
    base: str | None = None,
    llms_name: str = "llms.txt",
    full_name: str = "llms-full.txt",
    inline_config: bool = True,
) -> tuple[list[Issue], list[Issue]]:
    """Check consistency between paired llms.txt and llms-full.txt contents.

    Returns (llms_issues, full_issues).
    """
    llms_clean_text = llms_text.removeprefix("\ufeff")
    links = _extract_llms_links(llms_clean_text, llms_name, full_name)
    if not links:
        return [], []

    stripped_full = _strip_system_preamble(full_text)
    full_titles, full_urls, prose_chars = _extract_full_targets(
        stripped_full, base=base
    )

    site_host = _norm_url(base)[0] if base else ""
    full_hosts = {h for h, _ in full_urls if h}

    llms_issues: list[Issue] = []
    full_issues: list[Issue] = []

    for line_no, name, raw_url in links:
        if base and not raw_url.startswith(("http://", "https://")):
            cand_urls = [_norm_url(urljoin(base, raw_url))]
        else:
            cand_urls = [_norm_url(raw_url)]
        matched = _urls_match(cand_urls, full_urls)
        if not matched:
            matched = bool(_title_variants(name) & full_titles)
        if not matched:
            chost = cand_urls[0][0]
            allow_slug = not chost or (
                chost == site_host
                if site_host
                else (not full_hosts or chost in full_hosts)
            )
            if allow_slug:
                slug = _url_slug(raw_url)
                matched = bool(slug and slug in full_titles)
        if not matched:
            llms_issues.append(
                Issue(
                    line_no,
                    "missing-in-full",
                    "warning",
                    f"Linked page '{name}' ({raw_url}) is missing from {full_name}",
                )
            )

    llms_chars = len(_strip_comments_outside_code(llms_clean_text).strip())
    full_chars = len(_strip_comments_outside_code(stripped_full).strip())
    n_links = len(links)
    if full_chars < llms_chars:
        full_issues.append(
            Issue(
                1,
                "full-too-small",
                "warning",
                f"{full_name} ({full_chars} chars) is smaller than "
                f"{llms_name} ({llms_chars} chars)",
            )
        )
    elif full_chars == llms_chars:
        full_issues.append(
            Issue(
                1,
                "full-too-small",
                "warning",
                f"{full_name} ({full_chars} chars) is no larger than "
                f"{llms_name} ({llms_chars} chars)",
            )
        )
    elif full_chars < n_links * MIN_CHARS_PER_PAGE:
        full_issues.append(
            Issue(
                1,
                "full-too-small",
                "warning",
                f"{full_name} ({full_chars} chars) is suspiciously small for "
                f"{n_links} linked page(s) in {llms_name}",
            )
        )
    elif prose_chars < n_links * MIN_PROSE_PER_PAGE:
        full_issues.append(
            Issue(
                1,
                "full-too-small",
                "warning",
                f"{full_name} has very little page content ({prose_chars} chars) for "
                f"{n_links} linked page(s) in {llms_name}",
            )
        )

    if inline_config:
        llms_file_rules, _ = parse_directives(llms_text)
        full_file_rules, _ = parse_directives(full_text)
        llms_issues = apply_suppressions(llms_text, llms_issues)
        # Only honor explicit rule names from the companion file (not wildcard '*').
        if full_file_rules:
            llms_issues = [i for i in llms_issues if i.rule not in full_file_rules]
        full_issues = apply_suppressions(full_text, full_issues)
        if llms_file_rules:
            full_issues = [i for i in full_issues if i.rule not in llms_file_rules]

    return llms_issues, full_issues
