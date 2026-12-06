"""Network helpers: fetch a remote llms.txt and check links. Only used when asked."""
from __future__ import annotations

import http.client
import math
import threading
import time
import urllib.error
import urllib.request
import urllib.robotparser
from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from urllib.parse import urljoin, urlparse

from . import __version__
from .linter import LINK_ITEM, Issue

USER_AGENT = f"llmstxt-lint/{__version__} (+https://github.com/Fuji643/llmstxt-lint)"
MAX_BYTES = 20 * 1024 * 1024
ROBOTS_MAX_BYTES = 512 * 1024
DEFAULT_PER_HOST_CONCURRENCY = 2
DEFAULT_PER_HOST_DELAY = 0.0


def is_url(s: str) -> bool:
    return s.lower().startswith(("http://", "https://"))


def _is_http_url(url: str) -> bool:
    p = urlparse(url)
    return p.scheme in ("http", "https") and bool(p.netloc)


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme.lower()}://{p.netloc.lower()}"


def _host(url: str) -> str:
    return urlparse(url).netloc.lower() or url


def _response_code(resp) -> int:
    code = getattr(resp, "status", None)
    if code is None:
        code = getattr(resp, "code", None)
    return 200 if code is None else int(code)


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


def _fetch_robots(origin: str, user_agent: str, timeout: float) -> urllib.robotparser.RobotFileParser:
    rp = urllib.robotparser.RobotFileParser()
    robots_url = f"{origin}/robots.txt"
    rp.set_url(robots_url)
    req = urllib.request.Request(robots_url, headers={"User-Agent": user_agent})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            code = _response_code(r)
            if code in (401, 403):
                rp.disallow_all = True
                rp.modified()
                return rp
            if code >= 400:
                rp.allow_all = True
                rp.modified()
                return rp
            data = r.read(ROBOTS_MAX_BYTES)
            headers = getattr(r, "headers", None)
            charset = headers.get_content_charset() if hasattr(headers, "get_content_charset") else None
            try:
                text = data.decode(charset or "utf-8", errors="replace")
            except LookupError:
                text = data.decode("utf-8", errors="replace")
            rp.parse(text.lstrip("\ufeff").splitlines())
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            rp.disallow_all = True
        else:
            rp.allow_all = True
        rp.modified()
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError):
        # Fail open on network/5xx errors so broken hosts still get diagnosed.
        rp.allow_all = True
        rp.modified()
    return rp


class RobotsCache:
    """Thread-safe per-origin cache of parsed robots.txt rules."""

    def __init__(self, user_agent: str = USER_AGENT, timeout: float = 10.0) -> None:
        self.user_agent = user_agent
        self.timeout = timeout
        self._lock = threading.Lock()
        self._origin_locks: dict[str, threading.Lock] = {}
        self._parsers: dict[str, urllib.robotparser.RobotFileParser] = {}

    def _get_origin_lock(self, origin: str) -> threading.Lock:
        with self._lock:
            lock = self._origin_locks.get(origin)
            if lock is None:
                lock = threading.Lock()
                self._origin_locks[origin] = lock
            return lock

    def has_origin(self, origin: str) -> bool:
        with self._lock:
            return origin in self._parsers

    def peek_allowed(self, url: str) -> bool | None:
        origin = _origin(url)
        with self._lock:
            rp = self._parsers.get(origin)
        if rp is None:
            return None
        return rp.can_fetch(self.user_agent, url)

    def warm(self, origin: str) -> bool:
        """Fetch and cache robots.txt for origin if not cached. Return True if fetched."""
        with self._lock:
            if origin in self._parsers:
                return False
        with self._get_origin_lock(origin):
            with self._lock:
                if origin in self._parsers:
                    return False
            rp = _fetch_robots(origin, self.user_agent, self.timeout)
            with self._lock:
                self._parsers[origin] = rp
            return True

    def check(self, url: str) -> tuple[bool, bool]:
        """Return (allowed, fetched) for url, fetching and caching robots.txt once per origin."""
        origin = _origin(url)
        fetched = self.warm(origin)
        with self._lock:
            rp = self._parsers[origin]
        return rp.can_fetch(self.user_agent, url), fetched


def _status(url: str, timeout: float) -> str | None:
    """Return None if reachable, else a short reason."""
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if _response_code(r) < 400:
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


def check_links(
    text: str,
    base: str | None = None,
    timeout: float = 10.0,
    concurrency: int = 8,
    status=_status,
    per_host_concurrency: int = DEFAULT_PER_HOST_CONCURRENCY,
    per_host_delay: float = DEFAULT_PER_HOST_DELAY,
    respect_robots: bool = False,
    max_links: int | None = None,
    robots_cache: RobotsCache | None = None,
    stats: dict[str, int] | None = None,
) -> list[Issue]:
    if per_host_concurrency < 1:
        raise ValueError("per_host_concurrency must be >= 1")
    if not math.isfinite(per_host_delay) or per_host_delay < 0:
        raise ValueError("per_host_delay must be a finite number >= 0")
    if max_links is not None and max_links < 0:
        raise ValueError("max_links must be >= 0")

    links = extract_links(text)
    targets: list[tuple[int, str]] = []
    for line, url in links:
        resolved = url if _is_http_url(url) else (urljoin(base, url) if base else "")
        if resolved and _is_http_url(resolved):
            targets.append((line, resolved))

    uniq_all = list(dict.fromkeys(u for _, u in targets))
    total = len(uniq_all)
    uniq = uniq_all if max_links is None else uniq_all[:max_links]
    if not uniq:
        if stats is not None:
            stats.update({
                "total": total,
                "checked": 0,
                "truncated": total,
                "robots_disallowed": 0,
                "broken": 0,
            })
        return []

    cache = robots_cache if robots_cache is not None else (RobotsCache(timeout=timeout) if respect_robots else None)
    max_workers = min(max(1, concurrency), len(uniq))
    host_cap = per_host_concurrency
    delay = float(per_host_delay)

    queues: dict[str, deque[str]] = {}
    for u in uniq:
        queues.setdefault(_host(u), deque()).append(u)
    host_ring: deque[str] = deque(queues.keys())
    in_flight: dict[str, int] = {h: 0 for h in queues}
    next_ready: dict[str, float] = {h: 0.0 for h in queues}
    host_locks: dict[str, threading.Lock] = {h: threading.Lock() for h in queues}
    host_next_at: dict[str, float] = {h: 0.0 for h in queues}
    robots_inflight: set[str] = set()

    broken: dict[str, str] = {}
    disallowed: set[str] = set()

    def _pace_host(h: str) -> float:
        if delay <= 0:
            return time.monotonic()
        with host_locks[h]:
            now = time.monotonic()
            wait_s = host_next_at[h] - now
            if wait_s > 0:
                time.sleep(wait_s)
                now = time.monotonic()
            host_next_at[h] = now + delay
            return now

    def _warm_robots(origin: str, h: str) -> tuple[str, str | None, bool, float]:
        assert cache is not None
        if cache.has_origin(origin):
            return "warm", None, False, 0.0
        started = _pace_host(h)
        fetched = cache.warm(origin)
        return "warm", None, fetched, started if fetched else 0.0

    def _check_status(u: str, h: str) -> tuple[str, str | None, bool, float]:
        started = _pace_host(h)
        return "link", status(u, timeout), False, started

    def _waiting_for_robots(h: str) -> bool:
        if cache is None:
            return False
        q = queues[h]
        return bool(q) and cache.peek_allowed(q[0]) is None and _origin(q[0]) in robots_inflight

    def _dispatch(
        ex: ThreadPoolExecutor,
        running: dict[Future[tuple[str, str | None, bool, float]], tuple[str, str, str]],
    ) -> None:
        while len(running) < max_workers and host_ring:
            now = time.monotonic()
            dispatched = False
            for _ in range(len(host_ring)):
                if not host_ring:
                    break
                h = host_ring[0]
                q = queues[h]
                while q and cache is not None:
                    if cache.peek_allowed(q[0]) is False:
                        disallowed.add(q.popleft())
                    else:
                        break
                if not q:
                    host_ring.popleft()
                    continue
                if in_flight[h] < host_cap and (delay <= 0 or now >= next_ready[h]):
                    if cache is not None and cache.peek_allowed(q[0]) is None:
                        origin = _origin(q[0])
                        if origin in robots_inflight:
                            host_ring.rotate(-1)
                            continue
                        robots_inflight.add(origin)
                        host_ring.rotate(-1)
                        in_flight[h] += 1
                        if delay > 0:
                            next_ready[h] = now + delay
                        fut = ex.submit(_warm_robots, origin, h)
                        running[fut] = ("warm", origin, h)
                        dispatched = True
                        break
                    u = q.popleft()
                    if not q:
                        host_ring.popleft()
                    else:
                        host_ring.rotate(-1)
                    in_flight[h] += 1
                    if delay > 0:
                        next_ready[h] = now + delay
                    fut = ex.submit(_check_status, u, h)
                    running[fut] = ("link", u, h)
                    dispatched = True
                    break
                host_ring.rotate(-1)
            if not dispatched:
                break

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        running: dict[Future[tuple[str, str | None, bool, float]], tuple[str, str, str]] = {}
        while host_ring or running:
            _dispatch(ex, running)
            if not host_ring and not running:
                break
            if not running:
                now = time.monotonic()
                wait_s = min(
                    (max(0.0, next_ready[h] - now) for h in host_ring if in_flight[h] < host_cap),
                    default=0.0,
                )
                if wait_s > 0:
                    time.sleep(wait_s)
                continue
            wait_timeout: float | None = None
            if delay > 0 and host_ring and len(running) < max_workers:
                now = time.monotonic()
                delays = [
                    max(0.0, next_ready[h] - now)
                    for h in host_ring
                    if in_flight[h] < host_cap and not _waiting_for_robots(h)
                ]
                if delays:
                    wait_timeout = min(delays)
            done, _ = wait(running, timeout=wait_timeout, return_when=FIRST_COMPLETED)
            for fut in done:
                kind, target, h = running.pop(fut)
                in_flight[h] -= 1
                _, err, fetched, last_req = fut.result()
                if kind == "warm":
                    robots_inflight.discard(target)
                    if delay > 0 and fetched and last_req > 0:
                        next_ready[h] = max(next_ready[h], last_req + delay)
                else:
                    if err:
                        broken[target] = err
                    if delay > 0 and last_req > 0:
                        next_ready[h] = max(next_ready[h], last_req + delay)

    if stats is not None:
        stats.update({
            "total": total,
            "checked": len(uniq),
            "truncated": total - len(uniq),
            "robots_disallowed": len(disallowed),
            "broken": len(broken),
        })

    issues: list[Issue] = []
    for line, url in targets:
        if url in disallowed:
            issues.append(Issue(line, "robots-disallowed", "warning", f"{url}: disallowed by robots.txt"))
        elif url in broken:
            issues.append(Issue(line, "broken-link", "error", f"{url}: {broken[url]}"))
    return issues
