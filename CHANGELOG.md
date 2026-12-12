# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [2026-12-12]

### Added
- `testsel stats` CLI command and `PostgresStore.get_stats()` printing counts of repos, PRs, runs, tests, results, failures, runs per repo, and `started_at` date range.
- Second fork-PR fallback (`GitHubClient.list_branch_pulls()`, `linked_via_branch` counter) using `GET /repos/{owner}/{repo}/pulls?state=all&head={head_owner}:{head_branch}`, preferring a PR matching `head_sha` or otherwise the most recent.
- Resumable parsed-artifact disk cache (`data/cache/parsed/<artifact_id>.json.gz`) so crashes or re-runs avoid re-downloading and re-parsing valid artifacts.
- PostgreSQL integration test (`tests/integration/test_postgres_store.py`) and PostgreSQL 16 service container in `.github/workflows/ci.yml`.

### Changed
- Updated `junit.py` zip archive limits to count only `.xml` entries against `MAX_ENTRIES` (raised from `500` to `5000`) and raised `MAX_TOTAL_BYTES` from `200 MB` to `500 MB`.

### Fixed
- Data loss bug where `testsel collect` writes were never committed: `PostgresStore` now connects with `autocommit=True` so standalone reads like `has_run()` do not open implicit transactions that turn subsequent `conn.transaction()` blocks into uncommitted savepoints.

## [2026-12-11]

### Added
- Fork PR fallback linking in `collect_repo`: calls `GitHubClient.list_commit_pulls()` (`GET /repos/{owner}/{repo}/commits/{head_sha}/pulls`) when `event == "pull_request"` and `pull_requests` is empty, increments `linked_via_commit`, and resolves `base_sha` from the returned PR.
- `--max-scan` option (default `300`) in `testsel collect`, `collect-all`, and `configs/repos.yaml` to cap total workflow runs inspected.
- `artifact_names_seen` column (up to 5 distinct artifact names per repository) and `--event` option (default `pull_request`) in `testsel discover`.
- `Discovery run 2 and first collection attempt` findings in `docs/dataset-notes.md` and `docs/adr/0002-data-source-strategy.md` (Status: Proposed).

### Changed
- Changed `--max-runs` semantics in `collect_repo` and `testsel collect` to stop after saving `max_runs` runs rather than after scanning `max_runs` runs.
- Updated `GitHubClient.iter_workflow_runs()` to accept an `event` parameter (default `pull_request`).

## [2026-12-10]

### Added
- `testsel discover --mode code-search` (now the default) using GitHub Code Search for `.github/workflows` files mentioning `upload-artifact` and `junit`/`xml`, skipping forks and archived repositories.
- `GitHubClient.search_code()` and `GitHubClient.get_repo()` with separate `code_search` rate-limit bucket tracking and 10 req/min pacing.
- `--stars-range` option (default `100..20000`) to skip tiny and oversized repositories in both discovery modes.
- Artifact validation step in `testsel discover`: downloads up to one matching artifact under 20 MB per repository, counts `<testcase>` entries via the safe JUnit parser, and adds `report_size_mb` and `testcases_found` columns to the stdout table and `data/discover.csv`.
- `Discovery run 1` findings and strategy notes in `docs/dataset-notes.md`.
- Changelog policy documented in `CONTRIBUTING.md`, `.github/PULL_REQUEST_TEMPLATE.md`, and `AGENTS.md`.

### Changed
- Kept previous repository search discovery available via `testsel discover --mode repo-search`.
- Increased default `--runs-per-repo` in `testsel discover` from `10` to `30` and filtered inspected runs to workflows matching `test|ci|build|pytest|unit` (case-insensitive).

## [2026-12-09]

### Added
- Automatic `.env` loading via `python-dotenv` in `Settings.from_env()` without overriding variables already set in the environment.
- `testsel discover` CLI command and `GitHubClient.search_repositories()` with separate `search` rate-limit bucket pacing to find repositories publishing JUnit XML artifacts.

### Changed
- Updated default `since` in `configs/repos.yaml` to `2026-10-10` (~60 days prior) with a note explaining GitHub's ~90-day artifact retention limit.

## [2026-11-22]

### Added
- Phase 0 monorepo skeleton, `pyproject.toml`, Docker Compose PostgreSQL 16 setup, `db/schema.sql`, GitHub Actions CI, and pre-commit configuration.
- Migrated GitHub collector, ETag-cached `GitHubClient`, safe JUnit XML/zip parser, and `Store` (`PostgresStore` / `InMemoryStore`) with 18 unit tests.

### Changed
- Restructured project documentation across `README.md`, `docs/architecture.md`, `docs/development.md`, `docs/dataset-notes.md`, `docs/PROGRESS.md`, `CONTRIBUTING.md`, and ADR 0001.
