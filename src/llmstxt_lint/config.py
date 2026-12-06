"""Configuration file discovery, loading, and validation."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
import math
import os
from pathlib import Path
import re
import sys
from typing import Any

from .linter import Issue

VALID_SEVERITIES = ("error", "warning", "off")
VALID_FORMATS = ("text", "json", "sarif")
_PYPROJECT_HINT = re.compile(r"^\s*\[?\s*tool\.['\"]?llmstxt-lint\b", re.M)

_ALIASES = {
    "ignore": "ignore",
    "strict": "strict",
    "rules": "rules",
    "exclude_links": "exclude_links",
    "check_links_exclude": "exclude_links",
    "check_links": "check_links",
    "base_url": "base_url",
    "timeout": "timeout",
    "concurrency": "concurrency",
    "full": "full",
    "inline_config": "inline_config",
    "format": "format",
}


class ConfigError(ValueError):
    """Raised when a configuration file cannot be read or is invalid."""


@dataclass
class Config:
    ignore: tuple[str, ...] = ()
    strict: bool = False
    rules: dict[str, str] = field(default_factory=dict)
    exclude_links: tuple[str, ...] = ()
    check_links: bool = False
    base_url: str | None = None
    timeout: float = 10.0
    concurrency: int = 8
    full: bool = False
    inline_config: bool = True
    format: str = "text"
    source: Path | None = None


def _get_toml_loader() -> Any | None:
    try:
        import tomllib
        return tomllib
    except ImportError:
        try:
            import tomli
            return tomli
        except ImportError:
            return None


def _read_toml(path: Path, loader: Any) -> dict[str, Any]:
    try:
        raw_bytes = path.read_bytes()
    except OSError as e:
        raise ConfigError(f"cannot read {path}: {e}") from e
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ConfigError(f"cannot decode {path} as UTF-8: {e}") from e
    decode_err = getattr(loader, "TOMLDecodeError", ValueError)
    try:
        if hasattr(loader, "loads"):
            data = loader.loads(text)
        else:
            with path.open("rb") as f:
                data = loader.load(f)
    except (ValueError, decode_err) as e:
        raise ConfigError(f"invalid TOML in {path}: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"invalid TOML root in {path}")
    return data


def _extract_pyproject_table(data: dict[str, Any], path: Path) -> dict[str, Any] | None:
    if "tool" not in data:
        return None
    tool = data["tool"]
    if not isinstance(tool, dict):
        raise ConfigError(f"{path}: [tool] must be a table")
    if "llmstxt-lint" not in tool:
        return None
    section = tool["llmstxt-lint"]
    if not isinstance(section, dict):
        raise ConfigError(f"{path}: [tool.llmstxt-lint] must be a table")
    return section


def _parse_str_list(val: Any, key: str, path: Path, *, strip: bool) -> tuple[str, ...]:
    if not isinstance(val, list) or not all(isinstance(x, str) and x.strip() for x in val):
        raise ConfigError(f"{path}: '{key}' must be a list of non-empty strings")
    return tuple(x.strip() if strip else x for x in val)


def _parse_rules(val: Any, path: Path) -> dict[str, str]:
    if not isinstance(val, dict):
        raise ConfigError(f"{path}: 'rules' must be a table mapping rule id to severity")
    out: dict[str, str] = {}
    for k, v in val.items():
        if not isinstance(k, str) or not k.strip():
            raise ConfigError(f"{path}: 'rules' keys must be non-empty strings")
        if not isinstance(v, str) or v not in VALID_SEVERITIES:
            opts = ", ".join(VALID_SEVERITIES)
            raise ConfigError(f"{path}: severity for rule {k!r} must be one of {opts}")
        rk = k.strip()
        if rk in out:
            raise ConfigError(f"{path}: duplicate rule override {rk!r}")
        out[rk] = v
    return out


def _parse_table(raw: dict[str, Any], path: Path) -> Config:
    cfg = Config(source=path)
    seen: dict[str, str] = {}
    for raw_key, v in raw.items():
        canon = _ALIASES.get(raw_key.replace("-", "_"))
        if canon is None:
            raise ConfigError(f"{path}: unknown config option {raw_key!r}")
        if canon in seen:
            raise ConfigError(f"{path}: conflicting config options {seen[canon]!r} and {raw_key!r}")
        seen[canon] = raw_key

        if canon == "ignore":
            cfg.ignore = _parse_str_list(v, raw_key, path, strip=True)
        elif canon == "exclude_links":
            cfg.exclude_links = _parse_str_list(v, raw_key, path, strip=False)
        elif canon == "rules":
            cfg.rules = _parse_rules(v, path)
        elif canon in ("strict", "check_links", "full", "inline_config"):
            if not isinstance(v, bool):
                raise ConfigError(f"{path}: '{raw_key}' must be a boolean")
            setattr(cfg, canon, v)
        elif canon == "base_url":
            if not isinstance(v, str) or not v.strip():
                raise ConfigError(f"{path}: '{raw_key}' must be a non-empty string")
            cfg.base_url = v.strip()
        elif canon == "timeout":
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
                raise ConfigError(f"{path}: '{raw_key}' must be a positive number")
            cfg.timeout = float(v)
        elif canon == "concurrency":
            if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                raise ConfigError(f"{path}: '{raw_key}' must be an integer >= 1")
            cfg.concurrency = v
        elif canon == "format":
            if not isinstance(v, str) or v not in VALID_FORMATS:
                opts = ", ".join(VALID_FORMATS)
                raise ConfigError(f"{path}: '{raw_key}' must be one of {opts}")
            cfg.format = v
    return cfg


def load_config(path: str | Path) -> Config:
    """Load and validate configuration from a .llmstxt-lint.toml or pyproject.toml file."""
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"cannot read {p}: no such file")
    if p.is_dir():
        raise ConfigError(f"cannot read {p}: is a directory")
    loader = _get_toml_loader()
    if loader is None:
        raise ConfigError(f"cannot read {p}: TOML support requires Python 3.11+ or 'tomli'")
    data = _read_toml(p, loader)
    if p.name == "pyproject.toml":
        table = _extract_pyproject_table(data, p)
        if table is None:
            return Config(source=p)
    else:
        table = data
    return _parse_table(table, p)


def _default_warn(msg: str) -> None:
    print(msg, file=sys.stderr)


def discover_config(
    start: str | Path | None = None,
    warn: Callable[[str], None] | None = None,
) -> Config:
    """Walk upward from start (or CWD) looking for .llmstxt-lint.toml or [tool.llmstxt-lint]."""
    base = Path.cwd() if start is None else Path(os.path.abspath(start))
    cur = base if base.is_dir() else base.parent
    loader = _get_toml_loader()
    emit_warn = warn or _default_warn

    for directory in (cur, *cur.parents):
        dot = directory / ".llmstxt-lint.toml"
        if dot.is_file():
            if loader is None:
                emit_warn(f"llmstxt-lint: warning: ignoring {dot} (TOML support requires Python 3.11+ or 'tomli')")
                return Config()
            return load_config(dot)
        pyproj = directory / "pyproject.toml"
        if pyproj.is_file():
            if loader is None:
                try:
                    text = pyproj.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                if _PYPROJECT_HINT.search(text):
                    emit_warn(
                        f"llmstxt-lint: warning: ignoring {pyproj} (TOML support requires Python 3.11+ or 'tomli')"
                    )
                    return Config()
                continue
            data = _read_toml(pyproj, loader)
            table = _extract_pyproject_table(data, pyproj)
            if table is not None:
                return _parse_table(table, pyproj)
    return Config()


def apply_config(
    issues: list[Issue],
    rules: dict[str, str] | None = None,
    ignored: Iterable[str] = (),
) -> list[Issue]:
    """Filter ignored/off rules and apply per-rule severity overrides."""
    ign = set(ignored)
    rule_map = rules or {}
    out: list[Issue] = []
    for issue in issues:
        if issue.rule in ign:
            continue
        sev = rule_map.get(issue.rule)
        if sev == "off":
            continue
        if sev and sev != issue.severity:
            out.append(replace(issue, severity=sev))
        else:
            out.append(issue)
    return out
