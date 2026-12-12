# ADR 0002: Data Source Strategy for Test Selection Modeling

## Status
Proposed

## Context
Building predictive test selection models requires historical mappings between pull request code changes (diffs, changed files, commit metadata) and per-test outcomes (`pass`, `fail`, `error`, `skip`) across many sequential runs.

Initial live discovery and collection attempts highlighted several constraints with relying solely on ad-hoc GitHub Actions scraping:
- **Short artifact retention**: GitHub deletes Actions artifacts after approximately 90 days by default, preventing deep retrospective backfills.
- **Sparse JUnit XML adoption**: Many repositories upload coverage to Codecov or retain logs in stdout rather than publishing JUnit XML artifacts.
- **Fork PR disconnection & noisy runs**: Fork PR workflow runs leave `pull_requests` empty, and busy repositories contain many `cancelled` or non-test workflow runs.

## Decision
We adopt a dual data source strategy combining **live daily collection** with a **public benchmark dataset**:

1. **Live daily collection on a small set of large, active repositories**:
   - Curate a focused set of high-activity repositories verified to publish JUnit XML artifacts (starting with `home-assistant/core` and `huggingface/transformers`).
   - Run the collector on a daily schedule so newly completed runs and artifacts are captured continuously into PostgreSQL before GitHub's ~90-day retention window expires.
2. **Public benchmark dataset (RTPTorrent, CC BY 4.0) for early modeling**:
   - Ingest RTPTorrent (a publicly available regression test prioritization dataset licensed under CC BY 4.0) to unblock Phase 2 baseline evaluation and Phase 3 feature/ranking model development immediately while live GitHub history accumulates.

## Trade-offs

### Live Daily Collection (GitHub Actions)
- **Pros**:
  - Exact schema alignment with the target production environment (GitHub PR diffs, Actions workflows, Python/pytest test suites, real fork PRs, and flaky re-runs).
  - Captures rich file-level patches and PR metadata needed for online inference in Phase 4.
- **Cons / Risks**:
  - Cold-start accumulation: even with daily collection, building multi-month history takes weeks to months because artifacts older than ~90 days are expired.
  - Requires operating a reliable daily collection job, handling GitHub API rate limits, and adapting to repository-specific artifact naming or workflow changes.

### RTPTorrent Public Dataset (CC BY 4.0)
- **Pros**:
  - Immediate access to thousands of historical builds and test outcomes with no API scraping or waiting period.
  - Permissive CC BY 4.0 license suitable for research, benchmarking, and reproducible baseline comparisons.
- **Cons / Risks**:
  - Domain and stack mismatch: RTPTorrent primarily covers Java/Maven projects on Travis CI rather than Python/pytest on GitHub Actions, so models trained on RTPTorrent cannot be deployed directly to target Python repos without retraining on live-collected data.
  - Lacks GitHub-specific signals (PR review/title metadata, Actions workflow structure, raw unified diffs in the exact `run_files` schema).

## Consequences
- Phase 1 proceeds by verifying live JUnit collection on `home-assistant/core` and `huggingface/transformers` and scheduling a daily collection job.
- Phase 2 evaluation harnesses and Phase 3 LightGBM ranking prototypes can be validated early against RTPTorrent while live data grows to sufficient failure volume.
