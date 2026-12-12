# Dataset Notes & Quality Log

## Repositories Chosen
Document target open-source repositories verified to publish JUnit XML test reports via GitHub Actions artifacts.
- Target candidates:
  - Repositories using `pytest --junitxml=...`, Maven Surefire, or Jest JUnit reporters.
  - Repositories with frequent pull request activity, non-trivial test suites, and mixed pass/fail signals.

| Repository | Tech Stack | Report Pattern | Notes / Validation Date |
|------------|------------|----------------|-------------------------|
| *Example: owner/repo* | Python / Pytest | `pytest-junit` | Initial verification pending |

## Data-Quality Problems Found
Log edge cases and anomalies encountered during historical data collection:
- **Missing or Expired Artifacts**: GitHub Actions artifacts expire after 90 days (or repo-specific retention windows).
- **Flaky Tests**: Tests that fail on run attempt 1 but pass on run attempt 2 without code changes.
- **Fork PR Disconnection**: GitHub Actions workflow runs triggered from fork pull requests omit PR associations in API responses.
- **XML Format Deviations**: Differences in JUnit XML schemas across frameworks (e.g., missing `classname` or non-standard time attributes).
- **Large Diffs**: PRs with massive generated files or vendored dependencies requiring patch truncation.

## Decisions & Filtering Strategies
- **Deduplication**: Keep the most severe outcome (`error` > `fail` > `pass` > `skip`) when duplicate test IDs occur within a single run.
- **Security Limits**: Enforce maximum uncompressed size and entry limits on zip files to guard against archive bombs; reject XML containing `DOCTYPE` or `ENTITY` declarations.
- **Scope Constraints**: Skip runs whose conclusions are neither `success` nor `failure` (e.g., `cancelled`, `timed_out`, `action_required`).
- **Baseline Freezing**: Freeze finalized datasets into versioned Parquet splits using DVC before training baseline models.

## Discovery run 1 (2026-12-09)
- **Setup**: Ran `testsel discover` in `repo-search` mode (`language:python stars:>=500`, 40 repos checked, 10 most recent `pull_request` runs per repo).
- **Results**: Only 2 of 40 repositories had matching test report artifacts:
  - `huggingface/transformers`: 5 of 10 runs
  - `home-assistant/core`: 2 of 10 runs
- **Why this was weak**:
  - Sampling only 10 runs across *all* workflows meant non-test workflows (linting, docs, release, labeling) crowded out CI test runs.
  - Most sampled repositories upload coverage reports to Codecov rather than uploading JUnit XML test artifacts via `actions/upload-artifact`.
- **Decision**: Add `--mode code-search` to search `.github/workflows` directly for workflows containing `upload-artifact` and `junit`/`xml`, filter inspected runs to test/CI workflows (`test|ci|build|pytest|unit`), increase default `--runs-per-repo` to `30`, restrict `--stars-range` to `100..20000`, and validate one `< 20 MB` artifact per repo with the JUnit parser.

## Discovery run 2 and first collection attempt (2026-12-11)
- **Code-search discovery**: Checking 15 repositories via `testsel discover --mode code-search` found 0 repositories with matching report artifacts in recent runs (many workflows using `upload-artifact` + `junit` only ran on `push`, schedules, or non-matching workflow names, or had no artifacts on recent PR runs).
- **First collection attempt**:
  - `home-assistant/core`: all 5 of 5 checked runs were skipped (`skipped_no_pr`) because GitHub omits `pull_requests` on workflow runs triggered from fork pull requests.
  - `huggingface/transformers`: 4 of 5 recent runs were `cancelled`, and 1 had no matching artifact.
  - **Scanning limit issue**: `--max-runs` previously stopped after *scanning* `max_runs` total runs instead of *saving* `max_runs` runs, so a streak of cancelled or skipped runs exhausted the budget before any usable run was saved.
- **Artifact retention constraint**: GitHub deletes Actions artifacts after about 90 days by default, so historical backfills cannot reach further back; collection must run daily to accumulate longitudinal history.
- **Follow-up changes**: Added commit-based PR lookup (`GET /repos/{owner}/{repo}/commits/{head_sha}/pulls`) for fork PRs, separated `--max-runs` (saved cap) from `--max-scan` (total scanned cap), and added `artifact_names_seen` plus `--event` to `testsel discover`.

## First real collection & persistence fixes (2026-12-12)
- **First collection volume**:
  - `home-assistant/core`: 3 runs (~367k test results parsed).
  - `huggingface/transformers`: 10 runs (~865k test results parsed).
- **Issues encountered**:
  - **6 artifacts rejected** for exceeding the 500-entry zip archive limit (`too many entries in archive`, often caused by non-XML entries or large sharded suites).
  - **Many fork PRs still unlinked** when `GET /commits/{head_sha}/pulls` returned empty (requiring a branch-based fallback via `GET /pulls?state=all&head={head_owner}:{head_branch}`).
  - **Data loss on exit**: `PostgresStore` opened `psycopg` in non-autocommit mode, so `has_run()` opened an implicit transaction and subsequent `conn.transaction()` blocks became uncommitted savepoints.
- **Fixes applied**: Switched `PostgresStore` to `autocommit=True`, counted only `.xml` entries toward `MAX_ENTRIES` (raised to `5000`) with `MAX_TOTAL_BYTES` raised to `500 MB`, added branch-based PR fallback (`linked_via_branch`), and added gzipped parsed-artifact caching under `data/cache/parsed/<artifact_id>.json.gz` so re-runs resume without re-downloading.
