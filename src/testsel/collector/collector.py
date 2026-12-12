"""Collect (PR, run, changed files, test results) tuples for one repository."""

from __future__ import annotations

import gzip
import json
import logging
import os
import re
import zipfile
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Protocol

from testsel.collector.junit import UnsafeArchiveError, extract_results_from_zip
from testsel.shared.models import ChangedFile, RunRecord, TestResult
from testsel.shared.store import Store

log = logging.getLogger(__name__)

DEFAULT_ARTIFACT_PATTERN = r"(junit|test[-_ ]?results?|pytest|test[-_ ]?report|surefire)"
COLLECTED_CONCLUSIONS = {"success", "failure"}
MAX_PATCH_CHARS = 50_000


class GitHubSource(Protocol):
    def iter_workflow_runs(self, owner: str, repo: str, since: str) -> Iterator[dict]: ...
    def list_artifacts(self, owner: str, repo: str, run_id: int) -> list[dict]: ...
    def download_artifact(self, owner: str, repo: str, artifact_id: int) -> bytes | None: ...
    def get_pull(self, owner: str, repo: str, number: int) -> dict | None: ...
    def list_commit_pulls(self, owner: str, repo: str, sha: str) -> list[dict]: ...
    def list_branch_pulls(
        self, owner: str, repo: str, head_owner: str, head_branch: str
    ) -> list[dict]: ...
    def iter_compare_files(self, owner: str, repo: str, base: str, head: str) -> Iterator[dict]: ...


def _pick_branch_pr(pulls: Sequence[dict], head_sha: str) -> dict | None:
    if not pulls:
        return None
    for pr in pulls:
        if (pr.get("head") or {}).get("sha") == head_sha:
            return pr
    return max(pulls, key=lambda p: p.get("created_at") or "", default=pulls[0])


def collect_repo(
    gh: GitHubSource,
    store: Store,
    owner: str,
    repo: str,
    since: str,
    max_runs: int = 500,
    max_scan: int = 300,
    artifact_pattern: str = DEFAULT_ARTIFACT_PATTERN,
    parsed_cache_dir: Path | None = None,
) -> Counter:
    """Idempotent: runs already stored are skipped, so you can re-run it daily."""
    stats: Counter = Counter()
    pattern = re.compile(artifact_pattern, re.IGNORECASE)
    if parsed_cache_dir is None:
        gh_cache = getattr(gh, "cache_dir", None)
        if gh_cache is not None:
            parsed_cache_dir = Path(gh_cache) / "parsed"
    repo_id = store.upsert_repo(owner, repo)
    pr_cache: dict[int, int | None] = {}

    for run in gh.iter_workflow_runs(owner, repo, since):
        if stats["saved_runs"] >= max_runs or stats["seen"] >= max_scan:
            break
        stats["seen"] += 1
        run_id = run["id"]

        if run.get("conclusion") not in COLLECTED_CONCLUSIONS:
            stats["skipped_conclusion"] += 1
            continue
        if store.has_run(run_id):
            stats["already_have"] += 1
            continue

        head_sha = run["head_sha"]
        prs = run.get("pull_requests") or []
        if not prs and run.get("event") == "pull_request":
            prs = gh.list_commit_pulls(owner, repo, head_sha)
            if prs:
                stats["linked_via_commit"] += 1
            else:
                head_owner = ((run.get("head_repository") or {}).get("owner") or {}).get("login")
                head_branch = run.get("head_branch")
                if head_owner and head_branch:
                    branch_prs = gh.list_branch_pulls(owner, repo, head_owner, head_branch)
                    picked = _pick_branch_pr(branch_prs, head_sha)
                    if picked is not None:
                        prs = [picked]
                        stats["linked_via_branch"] += 1
        if not prs:
            stats["skipped_no_pr"] += 1
            continue
        pr_ref = prs[0]
        number = pr_ref["number"]
        base_sha = (pr_ref.get("base") or {}).get("sha")

        results = _results_for_run(gh, owner, repo, run_id, pattern, stats, parsed_cache_dir)
        if results is None:
            stats["skipped_no_results"] += 1
            continue

        pr_id = _ensure_pr(gh, store, owner, repo, repo_id, number, pr_cache)
        files = _changed_files(gh, owner, repo, base_sha, head_sha)

        record = RunRecord(
            run_id=run_id,
            head_sha=head_sha,
            base_sha=base_sha,
            run_attempt=run.get("run_attempt") or 1,
            workflow_name=run.get("name"),
            event=run.get("event"),
            conclusion=run.get("conclusion"),
            started_at=run.get("run_started_at") or run.get("created_at"),
            completed_at=run.get("updated_at"),
        )
        store.save_run(repo_id, pr_id, record, files, results)
        stats["saved_runs"] += 1
        stats["saved_results"] += len(results)

    log.info("%s/%s: %s", owner, repo, dict(stats))
    return stats


def _load_cached_results(cache_file: Path) -> list[TestResult] | None:
    if not cache_file.exists():
        return None
    try:
        with gzip.open(cache_file, "rt", encoding="utf-8") as fh:
            raw = json.load(fh)
        return [TestResult(**row) for row in raw]
    except (OSError, EOFError, json.JSONDecodeError, TypeError, KeyError, ValueError):
        return None


def _save_cached_results(cache_file: Path, results: Sequence[TestResult]) -> None:
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cache_file.with_suffix(".tmp")
    with gzip.open(tmp_path, "wt", encoding="utf-8") as fh:
        json.dump([asdict(r) for r in results], fh)
    os.replace(tmp_path, cache_file)


def _results_for_run(gh, owner, repo, run_id, pattern, stats, parsed_cache_dir=None):
    """Return parsed results, or None when the run has no usable test report."""
    artifacts = [
        a
        for a in gh.list_artifacts(owner, repo, run_id)
        if pattern.search(a["name"]) and not a.get("expired")
    ]
    if not artifacts:
        return None
    merged = {}
    for art in artifacts:
        cache_file = parsed_cache_dir / f"{art['id']}.json.gz" if parsed_cache_dir else None
        if cache_file is not None:
            cached = _load_cached_results(cache_file)
            if cached is not None:
                stats["artifact_cache_hits"] += 1
                for r in cached:
                    merged[r.test_id] = r
                continue
        blob = gh.download_artifact(owner, repo, art["id"])
        if blob is None:
            stats["artifact_unavailable"] += 1
            continue
        try:
            parsed = extract_results_from_zip(blob)
        except (UnsafeArchiveError, zipfile.BadZipFile) as exc:
            log.warning("run %s artifact %s rejected: %s", run_id, art["id"], exc)
            stats["artifact_rejected"] += 1
            continue
        if parsed and cache_file is not None:
            _save_cached_results(cache_file, parsed)
        for r in parsed:
            merged[r.test_id] = r
    return list(merged.values()) or None


def _ensure_pr(gh, store, owner, repo, repo_id, number, cache) -> int | None:
    if number in cache:
        return cache[number]
    pull = gh.get_pull(owner, repo, number)
    if pull is None:
        cache[number] = None
    else:
        cache[number] = store.upsert_pr(
            repo_id,
            number,
            pull.get("title"),
            (pull.get("user") or {}).get("login"),
            pull.get("created_at"),
        )
    return cache[number]


def _changed_files(gh, owner, repo, base_sha, head_sha) -> list[ChangedFile]:
    if not base_sha:
        return []
    out = []
    for f in gh.iter_compare_files(owner, repo, base_sha, head_sha):
        patch = f.get("patch")
        out.append(
            ChangedFile(
                filename=f["filename"],
                status=f.get("status"),
                additions=f.get("additions"),
                deletions=f.get("deletions"),
                patch=patch[:MAX_PATCH_CHARS] if patch else None,
            )
        )
    return out
