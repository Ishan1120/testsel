"""Discover GitHub repositories that publish JUnit XML test report artifacts."""

from __future__ import annotations

import csv
import itertools
import logging
import re
import zipfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Protocol

from testsel.collector.collector import DEFAULT_ARTIFACT_PATTERN
from testsel.collector.junit import UnsafeArchiveError, extract_results_from_zip

log = logging.getLogger(__name__)

DEFAULT_STARS_RANGE = "100..20000"
DEFAULT_WORKFLOW_PATTERN = r"(test|ci|build|pytest|unit)"
MAX_VALIDATE_BYTES = 20 * 1024 * 1024
CODE_SEARCH_QUERIES = (
    "upload-artifact junit path:.github/workflows",
    "upload-artifact junit xml path:.github/workflows",
    "upload-artifact junitxml path:.github/workflows",
    "upload-artifact test-results xml path:.github/workflows",
)

CSV_HEADERS = (
    "repo",
    "stars",
    "runs_checked",
    "runs_with_report",
    "example_artifact",
    "report_size_mb",
    "testcases_found",
    "artifact_names_seen",
)
TABLE_HEADERS = (
    "repo",
    "stars",
    "runs checked",
    "runs with report",
    "example artifact",
    "report_size_mb",
    "testcases_found",
    "artifact_names_seen",
)


class DiscoverGitHubSource(Protocol):
    """Minimal GitHub interface needed by repository discovery."""

    def search_repositories(
        self,
        query: str,
        sort: str = "updated",
        order: str = "desc",
        limit: int | None = None,
    ) -> Iterator[dict]: ...

    def search_code(self, query: str, limit: int | None = None) -> Iterator[dict]: ...

    def get_repo(self, owner: str, repo: str) -> dict | None: ...

    def iter_workflow_runs(
        self, owner: str, repo: str, since: str, event: str = "pull_request"
    ) -> Iterator[dict]: ...

    def list_artifacts(self, owner: str, repo: str, run_id: int) -> list[dict]: ...

    def download_artifact(self, owner: str, repo: str, artifact_id: int) -> bytes | None: ...


@dataclass(frozen=True)
class RepoDiscoveryResult:
    """Summary of matching test report artifacts and validation stats for one repository."""

    repo: str
    stars: int
    runs_checked: int
    matching_runs: int
    example_artifact: str
    report_size_mb: float | None = None
    testcases_found: int | str | None = None
    artifact_names_seen: tuple[str, ...] = ()


def parse_stars_range(value: str) -> tuple[int, int | None]:
    """Parse a ``MIN..MAX`` star filter string into ``(min_stars, max_stars)``."""
    if ".." not in value:
        raise ValueError(f"invalid stars range {value!r}; expected MIN..MAX")
    low_s, _, high_s = value.partition("..")
    min_stars = int(low_s) if low_s.strip() else 0
    max_stars = int(high_s) if high_s.strip() else None
    if min_stars < 0 or (max_stars is not None and max_stars < min_stars):
        raise ValueError(f"invalid stars range {value!r}")
    return min_stars, max_stars


def _is_under_limit(artifact: dict) -> bool:
    size = artifact.get("size_in_bytes")
    return size is None or int(size) < MAX_VALIDATE_BYTES


def _choose_best_artifact(current: dict | None, matches: Sequence[dict]) -> dict:
    under = [a for a in matches if _is_under_limit(a)]
    if under:
        candidate = max(under, key=lambda a: int(a.get("size_in_bytes") or 0))
    else:
        candidate = matches[0]
    if current is None:
        return candidate
    if not _is_under_limit(current) and _is_under_limit(candidate):
        return candidate
    return current


def count_matching_runs(
    gh: DiscoverGitHubSource,
    owner: str,
    repo: str,
    since: str,
    runs_per_repo: int,
    pattern: re.Pattern[str],
    workflow_pattern: re.Pattern[str] | None = None,
    event: str = "pull_request",
) -> tuple[int, int, dict | None, tuple[str, ...]]:
    """Inspect up to ``runs_per_repo`` matching-workflow runs and collect artifact stats."""
    wf_re = workflow_pattern or re.compile(DEFAULT_WORKFLOW_PATTERN, re.IGNORECASE)
    runs_checked = 0
    matching_runs = 0
    best_artifact: dict | None = None
    seen_names: list[str] = []

    max_raw_runs = max(runs_per_repo * 5, 100) if runs_per_repo > 0 else 0
    for run in itertools.islice(
        gh.iter_workflow_runs(owner, repo, since, event=event), max_raw_runs
    ):
        if runs_checked >= runs_per_repo:
            break
        if not wf_re.search(run.get("name") or ""):
            continue
        runs_checked += 1
        artifacts = gh.list_artifacts(owner, repo, run["id"])
        for a in artifacts:
            art_name = a.get("name", "")
            if art_name and art_name not in seen_names and len(seen_names) < 5:
                seen_names.append(art_name)
        matches = [
            a for a in artifacts if not a.get("expired") and pattern.search(a.get("name", ""))
        ]
        if matches:
            matching_runs += 1
            best_artifact = _choose_best_artifact(best_artifact, matches)

    return runs_checked, matching_runs, best_artifact, tuple(seen_names)


def validate_artifact(
    gh: DiscoverGitHubSource,
    owner: str,
    repo: str,
    artifact: dict,
) -> tuple[float | None, int | str]:
    """Download one artifact if under 20 MB and count parsed JUnit test cases."""
    raw_size = artifact.get("size_in_bytes")
    if raw_size is not None and int(raw_size) >= MAX_VALIDATE_BYTES:
        return round(int(raw_size) / (1024 * 1024), 2), "skipped (>20 MB)"

    blob = gh.download_artifact(owner, repo, artifact["id"])
    if blob is None:
        size_mb = round(int(raw_size) / (1024 * 1024), 2) if raw_size is not None else None
        return size_mb, "unavailable"

    actual_bytes = int(raw_size) if raw_size is not None else len(blob)
    size_mb = round(actual_bytes / (1024 * 1024), 2)
    if len(blob) >= MAX_VALIDATE_BYTES:
        return size_mb, "skipped (>20 MB)"

    try:
        parsed = extract_results_from_zip(blob)
    except (UnsafeArchiveError, zipfile.BadZipFile) as exc:
        log.warning(
            "artifact validation failed for %s/%s (%s): %s", owner, repo, artifact["id"], exc
        )
        return size_mb, "invalid archive"
    return size_mb, len(parsed)


def _repo_in_filters(
    repo_info: dict,
    language: str,
    min_stars: int,
    max_stars: int | None,
) -> tuple[bool, int]:
    if repo_info.get("fork") or repo_info.get("archived"):
        return False, 0
    lang_val = repo_info.get("language")
    if language and language.lower() not in ("any", "all") and lang_val:
        if lang_val.lower() != language.lower():
            return False, 0
    stars = int(repo_info.get("stargazers_count") or 0)
    if stars < min_stars or (max_stars is not None and stars > max_stars):
        return False, stars
    return True, stars


def _repo_search_candidates(
    gh: DiscoverGitHubSource,
    language: str,
    min_stars: int,
    max_stars: int | None,
    since: str,
    limit: int,
) -> Iterator[tuple[str, int]]:
    stars_qual = f"{min_stars}..{max_stars}" if max_stars is not None else f">={min_stars}"
    query = f"language:{language} stars:{stars_qual} pushed:>={since} archived:false"
    for item in itertools.islice(
        gh.search_repositories(query, sort="updated", order="desc", limit=limit),
        max(limit, 0),
    ):
        full_name = item.get("full_name") or ""
        if "/" not in full_name:
            continue
        ok, stars = _repo_in_filters(item, language, min_stars, max_stars)
        if ok:
            yield full_name, stars


def _code_search_candidates(
    gh: DiscoverGitHubSource,
    language: str,
    min_stars: int,
    max_stars: int | None,
    limit: int,
    queries: Sequence[str] = CODE_SEARCH_QUERIES,
) -> Iterator[tuple[str, int]]:
    if limit <= 0:
        return
    seen: set[str] = set()
    yielded = 0
    per_query_limit = max(limit * 2, 100)

    for query in queries:
        try:
            items = gh.search_code(query, limit=per_query_limit)
            for item in items:
                repo_obj = item.get("repository") or {}
                full_name = repo_obj.get("full_name") or ""
                if not full_name or "/" not in full_name or full_name in seen:
                    continue
                seen.add(full_name)
                if repo_obj.get("fork"):
                    continue

                if "stargazers_count" in repo_obj and "archived" in repo_obj:
                    repo_info: dict | None = repo_obj
                else:
                    owner, _, name = full_name.partition("/")
                    try:
                        repo_info = gh.get_repo(owner, name)
                    except Exception as exc:
                        log.warning("failed to fetch repo metadata for %s: %s", full_name, exc)
                        continue
                if repo_info is None:
                    continue

                ok, stars = _repo_in_filters(repo_info, language, min_stars, max_stars)
                if not ok:
                    continue
                yield full_name, stars
                yielded += 1
                if yielded >= limit:
                    return
        except Exception as exc:
            log.warning("code search query %r failed: %s", query, exc)
            continue


def discover_repos(
    gh: DiscoverGitHubSource,
    mode: str = "code-search",
    language: str = "python",
    stars_range: str = DEFAULT_STARS_RANGE,
    min_stars: int | None = None,
    limit: int = 40,
    runs_per_repo: int = 30,
    artifact_pattern: str = DEFAULT_ARTIFACT_PATTERN,
    workflow_pattern: str = DEFAULT_WORKFLOW_PATTERN,
    event: str = "pull_request",
    today: date | None = None,
) -> list[RepoDiscoveryResult]:
    """Discover repositories publishing JUnit test report artifacts and validate one sample."""
    if mode not in ("code-search", "repo-search"):
        raise ValueError(f"unsupported discovery mode {mode!r}")

    range_min, max_stars = parse_stars_range(stars_range)
    eff_min_stars = range_min if min_stars is None else min_stars
    ref_date = today or datetime.now(UTC).date()
    since = (ref_date - timedelta(days=60)).isoformat()
    art_re = re.compile(artifact_pattern, re.IGNORECASE)
    wf_re = re.compile(workflow_pattern, re.IGNORECASE)

    if mode == "repo-search":
        candidates = _repo_search_candidates(gh, language, eff_min_stars, max_stars, since, limit)
    else:
        candidates = _code_search_candidates(gh, language, eff_min_stars, max_stars, limit)

    results: list[RepoDiscoveryResult] = []
    for full_name, stars in candidates:
        owner, _, name = full_name.partition("/")
        try:
            runs_checked, matching_runs, best_art, seen_names = count_matching_runs(
                gh, owner, name, since, runs_per_repo, art_re, wf_re, event=event
            )
            if best_art is not None:
                size_mb, testcases = validate_artifact(gh, owner, name, best_art)
                example = best_art.get("name", "")
            else:
                size_mb, testcases, example = None, None, ""
        except Exception as exc:
            log.warning("failed to inspect %s: %s", full_name, exc)
            continue

        results.append(
            RepoDiscoveryResult(
                repo=full_name,
                stars=stars,
                runs_checked=runs_checked,
                matching_runs=matching_runs,
                example_artifact=example,
                report_size_mb=size_mb,
                testcases_found=testcases,
                artifact_names_seen=seen_names,
            )
        )

    results.sort(
        key=lambda r: (
            r.matching_runs,
            r.testcases_found if isinstance(r.testcases_found, int) else 0,
            r.stars,
        ),
        reverse=True,
    )
    return results


def _fmt_size(val: float | None, *, csv_mode: bool = False) -> str:
    if val is None:
        return "" if csv_mode else "-"
    return f"{val:.2f}"


def _fmt_testcases(val: int | str | None, *, csv_mode: bool = False) -> str:
    if val is None:
        return "" if csv_mode else "-"
    return str(val)


def format_discover_table(results: Sequence[RepoDiscoveryResult]) -> str:
    """Format discovery results as an aligned plain-text table."""
    rows = [
        (
            r.repo,
            str(r.stars),
            str(r.runs_checked),
            str(r.matching_runs),
            r.example_artifact or "-",
            _fmt_size(r.report_size_mb),
            _fmt_testcases(r.testcases_found),
            ", ".join(r.artifact_names_seen) or "-",
        )
        for r in results
    ]
    widths = [
        max([len(TABLE_HEADERS[i]), *(len(row[i]) for row in rows)])
        for i in range(len(TABLE_HEADERS))
    ]
    align = ("<", ">", ">", ">", "<", ">", ">", "<")

    def _fmt(cols: Sequence[str]) -> str:
        return "  ".join(f"{cols[i]:{align[i]}{widths[i]}}" for i in range(len(cols)))

    lines = [_fmt(TABLE_HEADERS), "  ".join("-" * w for w in widths)]
    lines.extend(_fmt(row) for row in rows)
    return "\n".join(lines)


def write_discover_csv(results: Sequence[RepoDiscoveryResult], path: Path) -> None:
    """Write discovery results to a CSV file, creating parent directories if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(CSV_HEADERS)
        for r in results:
            writer.writerow(
                [
                    r.repo,
                    r.stars,
                    r.runs_checked,
                    r.matching_runs,
                    r.example_artifact,
                    _fmt_size(r.report_size_mb, csv_mode=True),
                    _fmt_testcases(r.testcases_found, csv_mode=True),
                    ", ".join(r.artifact_names_seen),
                ]
            )
