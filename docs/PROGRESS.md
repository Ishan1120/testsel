# Project Progress & Roadmap Tracking

> **How to update this file**:
> Update this document in every pull request that finishes or starts a task. Keep entries concise and factual. Tick finished checkboxes (`- [x]`), record a dated entry in the Log table, and update the "Current phase" and "Next up" sections accordingly.

- **Last updated**: 2026-12-12
- **Current phase**: Phase 1 (Data pipeline) in progress

---

## Phase Overview

| Phase | Name | Status | Planned Timeline |
| :---: | :--- | :---: | :--- |
| **0** | Setup & Foundation | **Done** | Month 1 |
| **1** | Data Pipeline | **In progress** | Month 1–2 |
| **2** | Baselines & Evaluation | **Not started** | Month 2 |
| **3** | ML Models | **Not started** | Month 3 |
| **4** | Backend Service | **Not started** | Month 4 |
| **5** | Frontend Dashboard | **Not started** | Month 5 |
| **6** | Production Hardening | **Not started** | Month 6 |
| **7** | Presentation & Showcase | **Not started** | Month 6–7 |

---

## Phase Checklists

### Phase 0: Setup & Foundation
- [x] Monorepo skeleton and standard folder layout
- [x] CI workflow (`.github/workflows/ci.yml`) with automated lint and test checks
- [x] Pre-commit hooks configuration (`.pre-commit-config.yaml`)
- [x] Docker Compose with PostgreSQL 16 container and health check
- [x] Migrated collector scaffold with 18 passing unit tests
- [x] ADR 0001 (Core Technology Stack Choices)
- [x] Developer documentation, architecture diagrams, and contribution guides
- [ ] Branch protection rules configured on `main` (require PR, CI green, 1 review)
- [ ] Issue labels and GitHub Project board setup
- [ ] Real GitHub usernames configured in `.github/CODEOWNERS`
- [ ] Teammate clones repo and verifies quickstart locally

### Phase 1: Data Pipeline
- [x] Repository discovery command (`testsel discover`) and automatic `.env` loading
- [x] Code-search discovery mode, workflow-name filtering, `--stars-range`, and JUnit artifact validation
- [x] Discovery `artifact_names_seen` column, `--event` filter, and `--max-runs` / `--max-scan` limits
- [ ] First real collection on 2 to 3 target repos
- [ ] Verify `PostgresStore` against a live PostgreSQL 16 database
- [x] Resumable parsed-artifact cache, `testsel stats`, archive limits (`5000` XML / `500 MB`), and branch fork-PR fallback
- [ ] Collect earlier run attempts to label flaky tests
- [x] Support pull request runs from forks
- [ ] Grow collection to 20+ active repositories
- [ ] Dataset export pipeline (JSON / Parquet)
- [ ] Freeze dataset v1 with DVC

### Phase 2: Baselines & Evaluation
- [ ] Temporal split harness (train on past runs, evaluate on future commits)
- [ ] Implement ranking evaluation metrics (APFD, Recall@Top-K, First-Failure-to-Rank)
- [ ] Baseline models: Random ordering, Recent Failure Frequency heuristic, Changed File test mapping
- [ ] Automated benchmark evaluation reporting and comparison

### Phase 3: ML Models
- [ ] Feature extraction pipeline (code churn, test history, author signals, file distances)
- [ ] LightGBM ranking model implementation (LambdaRank / binary classification)
- [ ] Hyperparameter tuning and cross-validation
- [ ] MLflow experiment tracking and model registry integration
- [ ] Model artifact serialization and versioning

### Phase 4: Backend Service
- [ ] FastAPI service for GitHub App webhook events
- [ ] Asynchronous task worker queue (Redis / Celery or background tasks)
- [ ] Model serving component with low-latency inference (< 5s)
- [ ] GitHub Check Run integration to publish test ordering
- [ ] End-to-end integration tests for webhook-to-check-run pipeline

### Phase 5: Frontend Dashboard
- [ ] React + Vite + TypeScript dashboard skeleton (`web/`)
- [ ] PR test risk and ranking visualization view
- [ ] Historical CI time saved and flaky test analytics
- [ ] API integration between frontend dashboard and FastAPI backend

### Phase 6: Production Hardening
- [ ] Kubernetes manifests (`infra/k8s/`) and ingress setup
- [ ] Prometheus metrics and Grafana monitoring dashboard (`infra/monitoring/`)
- [ ] Database backup and migration management (Alembic / dbmate)
- [ ] Security audit: rate limiting, token encryption, secret scanning

### Phase 7: Presentation & Showcase
- [ ] End-to-end demo recorded and documentation polish
- [ ] Performance benchmarking report (time saved vs. test failure recall)
- [ ] Project showcase slide deck and presentation

---

## Next Up
- **Person A**:
  - Re-run `testsel collect` on `home-assistant/core` and `huggingface/transformers` (parsed cache will avoid re-downloading already-parsed artifacts) and verify persistence with `testsel stats`.
  - Set up a daily collection job (needed because GitHub deletes artifacts after ~90 days).
  - Download and inspect RTPTorrent (CC BY 4.0) for early baseline/modeling work.
- **Person B**: Configure GitHub repository settings (branch protection, issue labels) and verify Docker Compose environment with teammate.

---

## Blocked or Needs a Decision
*(None currently)*

---

## Log

| Date | Change |
| :--- | :--- |
| 2026-11-22 | Phase 0 skeleton pushed, CI green |
| 2026-12-09 | Added `testsel discover` CLI command, GitHub Search API rate-limit handling, and automatic `.env` loading |
| 2026-12-10 | Added `code-search` discovery mode, workflow-name filter, `--stars-range`, JUnit validation (`report_size_mb`, `testcases_found`), and `CHANGELOG.md` |
| 2026-12-11 | Added fork PR commit lookup (`linked_via_commit`), `--max-scan` vs `--max-runs` saved cap, `artifact_names_seen` & `--event` in `discover`, ADR 0002, and discovery run 2 notes |
| 2026-12-12 | Fixed `PostgresStore` `autocommit=True` persistence bug, added `PostgresStore` integration test & CI Postgres service, raised JUnit archive limits, added branch fork-PR fallback, parsed artifact cache, and `testsel stats` |
