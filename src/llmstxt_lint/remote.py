"""Network helpers: fetch a remote llms.txt and check links. Only used when asked."""
from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
from urllib.parse import urljoin

from . import __version__
from .linter import LINK_ITEM, Issue

USER_AGENT = f"llmstxt-lint/{__version__} (+https://github.com/Fuji643/llmstxt-lint)"
MAX_BYTES = 20 * 1024 * 1024


def is_url(s: str) -> bool:
    return s.startswith(("http://", "https://"))


def fetch(url: str, timeout: float = 15.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/plain, text/markdown, */*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(MAX_BYTES + 1)
        charset = r.headers.get_content_charset() or "utf-8"
    if len(data) > MAX_BYTES:
        raise ValueError("response larger than 20 MiB")
    return data.decode(charset, errors="replace")


def extract_links(text: str) -> list[tuple[int, str]]:
    out, in_code = [], False
    for i, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            in_code = not in_code
            continue
        m = None if in_code else LINK_ITEM.match(line.strip())
        if m:
            out.append((i, m["url"]))
    return out


def _status(url: str, timeout: float) -> str | None:
    """Return None if reachable, else a short reason."""
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if r.status < 400:
                    return None
        except urllib.error.HTTPError as e:
            if method == "HEAD" and e.code in (403, 405, 501):
                continue  # some servers reject HEAD; retry with GET
            if e.code in (401, 403, 429):
                return None  # exists but needs auth / blocks bots / rate-limits: not "broken"
            return f"HTTP {e.code}"
        except Exception as e:  # noqa: BLE001 - report any network failure
            return type(e).__name__ if not str(e) else str(e)[:80]
    return "unreachable"


def _is_excluded(raw: str, resolved: str, patterns: Sequence[str]) -> bool:
    for pat in patterns:
        if not pat:
            continue
        if raw.startswith(pat) or resolved.startswith(pat) or fnmatchcase(raw, pat) or fnmatchcase(resolved, pat):
            return True
    return False


def check_links(text: str, base: str | None = None, timeout: float = 10.0,
                concurrency: int = 8, status=_status,
                exclude: Sequence[str] | None = None) -> list[Issue]:
    links = extract_links(text)
    targets = []
    patterns = tuple(exclude) if exclude else ()
    for line, url in links:
        if url.startswith(("http://", "https://")):
            resolved = url
        elif base:
            resolved = urljoin(base, url)
        else:
            continue
        if patterns and _is_excluded(url, resolved, patterns):
            continue
        targets.append((line, resolved))
    seen: dict[str, str | None] = {}
    uniq = list(dict.fromkeys(u for _, u in targets))
    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as ex:
        for u, res in zip(uniq, ex.map(lambda u: status(u, timeout), uniq)):
            seen[u] = res
    return [Issue(line, "broken-link", "error", f"{url}: {seen[url]}")
            for line, url in targets if seen.get(url)]
