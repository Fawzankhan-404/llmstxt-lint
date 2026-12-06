# Changelog

All notable changes follow [Keep a Changelog](https://keepachangelog.com/) and [SemVer](https://semver.org/).

## [Unreleased]
### Added
- Configuration file support via `.llmstxt-lint.toml` or `[tool.llmstxt-lint]` in `pyproject.toml` (auto-discovered upward, plus `--config`), supporting `ignore`, `strict`, per-rule `rules` severity overrides (`error`/`warning`/`off`), and `exclude-links` / `check-links-exclude` (#4).
- `--no-strict`, `--no-full`, `--no-check-links`, and `--inline-config` flags so CLI options can override config settings.

## [0.3.0] - 2026-10-21
### Added
- Inline suppression comments: `llmstxt-lint-disable`, `-enable`, `-disable-next-line`, `-disable-file`, with or without rule lists (#7).
- `--no-inline-config` CLI flag and `inline_config=` parameter of `lint_text()`.

### Fixed
- HTML comment lines inside sections are no longer reported as `prose-in-section`.

## [0.2.0] - 2026-10-21
### Added
- Lint remote files: `llmstxt-lint https://site/llms.txt`.
- `--check-links` with `--timeout`, `--concurrency` and `--base-url` (HEAD, then GET fallback; 401/403/429 count as reachable).
- `--format sarif` and `--output` for GitHub code scanning.
- `llms-full.txt` mode (auto-detected by file name, or `--full`).
- New rules: `html-content`, `unclosed-code-fence`, `broken-link`, `fetch-error`.
- Reusable GitHub Action (`uses: Fuji643/llmstxt-lint@v0`) and pre-commit hook.
- `docs/rules.md` reference, `docs/real-world.md` survey of 19 public llms.txt files, GitHub Pages site.
- CI on Linux/macOS/Windows, plus Action and pre-commit self-tests. PyPI release workflow (Trusted Publishing), Dependabot, CODEOWNERS, Code of Conduct.

### Changed (tuned from the real-world survey)
- H3 sub-group headings are allowed; `heading-level` only warns on H4+.
- Note-only H2 sections are reported once as `empty-section` instead of once per bullet.
- `list-item-not-link` is now a warning and only fires in sections that contain links.
- A UTF-8 BOM is ignored.

## [0.1.0] - 2026-10-21
### Added
- 16 rules covering title, summary, sections, link lists, URLs and duplicates.
- CLI with text/JSON output, `--strict`, `--ignore`, stdin support.
- Python API `lint_text()`.
- CI on Python 3.9–3.13.
