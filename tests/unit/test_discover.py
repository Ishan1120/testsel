import csv
import io
import zipfile
from datetime import date

import pytest

from testsel.collector.discover import (
    MAX_VALIDATE_BYTES,
    discover_repos,
    format_discover_table,
    parse_stars_range,
    write_discover_csv,
)
from testsel.collector.github_client import GitHubError


def make_junit_zip(num_cases: int) -> bytes:
    cases = "".join(
        f'<testcase classname="pkg.test" name="test_{i}" time="0.1"/>' for i in range(num_cases)
    )
    xml = f"<testsuite>{cases}</testsuite>".encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("junit.xml", xml)
    return buf.getvalue()


class FakeDiscoverGitHub:
    def __init__(
        self,
        repos=(),
        code_items_by_query=None,
        repo_meta=None,
        runs_by_repo=None,
        artifacts_by_run=None,
        blobs_by_artifact=None,
        failing_repos=(),
        failing_queries=(),
    ):
        self.repos = list(repos)
        self.code_items_by_query = code_items_by_query or {}
        self.repo_meta = repo_meta or {}
        self.runs_by_repo = runs_by_repo or {}
        self.artifacts_by_run = artifacts_by_run or {}
        self.blobs_by_artifact = blobs_by_artifact or {}
        self.failing_repos = set(failing_repos)
        self.failing_queries = set(failing_queries)
        self.search_calls = []
        self.code_search_calls = []
        self.run_queries = []
        self.listed_runs = []
        self.downloaded_artifacts = []

    def search_repositories(self, query, sort="updated", order="desc", limit=None):
        self.search_calls.append({"query": query, "sort": sort, "order": order, "limit": limit})
        yield from self.repos[:limit]

    def search_code(self, query, limit=None):
        self.code_search_calls.append({"query": query, "limit": limit})
        if query in self.failing_queries:
            raise GitHubError("code search rate limit")
        yield from self.code_items_by_query.get(query, [])[:limit]

    def get_repo(self, owner, repo):
        return self.repo_meta.get(f"{owner}/{repo}")

    def iter_workflow_runs(self, owner, repo, since, event="pull_request"):
        full = f"{owner}/{repo}"
        self.run_queries.append((full, since, event))
        if full in self.failing_repos:
            raise GitHubError(f"boom for {full}")
        yield from self.runs_by_repo.get(full, [])

    def list_artifacts(self, owner, repo, run_id):
        self.listed_runs.append((f"{owner}/{repo}", run_id))
        return self.artifacts_by_run.get(run_id, [])

    def download_artifact(self, owner, repo, artifact_id):
        self.downloaded_artifacts.append(artifact_id)
        return self.blobs_by_artifact.get(artifact_id)


def test_parse_stars_range():
    assert parse_stars_range("100..20000") == (100, 20000)
    assert parse_stars_range("500..") == (500, None)
    assert parse_stars_range("..1000") == (0, 1000)
    with pytest.raises(ValueError):
        parse_stars_range("500")
    with pytest.raises(ValueError):
        parse_stars_range("500..100")


def test_repo_search_filters_workflows_stars_validates_and_sorts(tmp_path):
    repos = [
        {"full_name": "org/tiny", "stargazers_count": 50},
        {"full_name": "org/giant", "stargazers_count": 50000},
        {"full_name": "org/low", "stargazers_count": 900},
        {"full_name": "org/broken", "stargazers_count": 5000},
        {"full_name": "org/high", "stargazers_count": 1200},
        {"full_name": "org/none", "stargazers_count": 800},
    ]
    runs_by_repo = {
        "org/low": [
            {"id": 100, "name": "Lint"},  # non-test workflow -> skipped before runs_per_repo cap
            {"id": 101, "name": "CI"},
            {"id": 102, "name": "Unit Tests"},
            {"id": 103, "name": "Pytest"},  # beyond runs_per_repo=2
        ],
        "org/high": [
            {"id": 201, "name": "Build & Test"},
            {"id": 202, "name": "CI"},
        ],
        "org/none": [{"id": 301, "name": "CI"}],
    }
    zip_low = make_junit_zip(4)
    zip_high = make_junit_zip(12)
    artifacts_by_run = {
        101: [
            {"id": 1, "name": "pytest-junit", "expired": True, "size_in_bytes": 1000},
            {"id": 2, "name": "coverage-html", "expired": False, "size_in_bytes": 1000},
        ],
        102: [
            {
                "id": 3,
                "name": "test-results-py311",
                "expired": False,
                "size_in_bytes": len(zip_low),
            },
            {
                "id": 4,
                "name": "test-results-py312",
                "expired": False,
                "size_in_bytes": len(zip_low),
            },
        ],
        103: [{"id": 5, "name": "junit-extra", "expired": False, "size_in_bytes": 1000}],
        201: [{"id": 6, "name": "junit-report", "expired": False, "size_in_bytes": len(zip_high)}],
        202: [
            {"id": 7, "name": "pytest-results", "expired": False, "size_in_bytes": len(zip_high)}
        ],
        301: [{"id": 8, "name": "wheels", "expired": False, "size_in_bytes": 500}],
    }
    gh = FakeDiscoverGitHub(
        repos=repos,
        runs_by_repo=runs_by_repo,
        artifacts_by_run=artifacts_by_run,
        blobs_by_artifact={3: zip_low, 6: zip_high},
        failing_repos={"org/broken"},
    )

    results = discover_repos(
        gh,
        mode="repo-search",
        language="python",
        stars_range="100..20000",
        limit=10,
        runs_per_repo=2,
        today=date(2026, 12, 10),
    )

    assert gh.search_calls == [
        {
            "query": "language:python stars:100..20000 pushed:>=2026-10-11 archived:false",
            "sort": "updated",
            "order": "desc",
            "limit": 10,
        }
    ]
    assert ("org/low", 100) not in gh.listed_runs  # Lint workflow was skipped
    assert ("org/low", 103) not in gh.listed_runs  # capped at runs_per_repo=2
    assert set(gh.downloaded_artifacts) == {3, 6}  # only 1 artifact downloaded per matching repo

    summary = [
        (r.repo, r.stars, r.runs_checked, r.matching_runs, r.example_artifact, r.testcases_found)
        for r in results
    ]
    assert summary == [
        ("org/high", 1200, 2, 2, "junit-report", 12),
        ("org/low", 900, 2, 1, "test-results-py311", 4),
        ("org/none", 800, 1, 0, "", None),
    ]

    csv_path = tmp_path / "discover.csv"
    write_discover_csv(results, csv_path)
    with csv_path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == [
        "repo",
        "stars",
        "runs_checked",
        "runs_with_report",
        "example_artifact",
        "report_size_mb",
        "testcases_found",
        "artifact_names_seen",
    ]
    assert rows[1][0] == "org/high"
    assert rows[1][6] == "12"
    assert rows[1][7] == "junit-report, pytest-results"
    assert rows[2][7] == "pytest-junit, coverage-html, test-results-py311, test-results-py312"
    assert rows[3][5:] == ["", "", "wheels"]


def test_code_search_dedups_skips_forks_archived_and_validates():
    q1 = "upload-artifact junit path:.github/workflows"
    q2 = "upload-artifact junit xml path:.github/workflows"
    zip_blob = make_junit_zip(7)
    gh = FakeDiscoverGitHub(
        code_items_by_query={
            q1: [
                {"repository": {"full_name": "org/forked", "fork": True}},
                {"repository": {"full_name": "org/archived", "fork": False}},
                {"repository": {"full_name": "org/js-repo", "fork": False}},
                {"repository": {"full_name": "org/valid", "fork": False}},
            ],
            q2: [
                {"repository": {"full_name": "org/valid", "fork": False}},  # duplicate
                {"repository": {"full_name": "org/too-big-stars", "fork": False}},
            ],
        },
        repo_meta={
            "org/archived": {
                "full_name": "org/archived",
                "fork": False,
                "archived": True,
                "stargazers_count": 500,
                "language": "Python",
            },
            "org/js-repo": {
                "full_name": "org/js-repo",
                "fork": False,
                "archived": False,
                "stargazers_count": 500,
                "language": "JavaScript",
            },
            "org/valid": {
                "full_name": "org/valid",
                "fork": False,
                "archived": False,
                "stargazers_count": 1500,
                "language": "Python",
            },
            "org/too-big-stars": {
                "full_name": "org/too-big-stars",
                "fork": False,
                "archived": False,
                "stargazers_count": 25000,
                "language": "Python",
            },
        },
        runs_by_repo={"org/valid": [{"id": 11, "name": "Pytest CI"}]},
        artifacts_by_run={
            11: [
                {"id": 91, "name": "pytest-junit", "expired": False, "size_in_bytes": len(zip_blob)}
            ]
        },
        blobs_by_artifact={91: zip_blob},
        failing_queries={"upload-artifact junitxml path:.github/workflows"},
    )

    results = discover_repos(
        gh,
        mode="code-search",
        language="python",
        stars_range="100..20000",
        limit=10,
        today=date(2026, 12, 10),
    )

    assert len(results) == 1
    assert results[0].repo == "org/valid"
    assert results[0].matching_runs == 1
    assert results[0].testcases_found == 7


def test_validation_skips_artifact_larger_than_20_mb():
    oversized = MAX_VALIDATE_BYTES + 1024 * 1024
    gh = FakeDiscoverGitHub(
        repos=[{"full_name": "org/heavy", "stargazers_count": 800}],
        runs_by_repo={"org/heavy": [{"id": 1, "name": "CI"}]},
        artifacts_by_run={
            1: [{"id": 50, "name": "junit-huge", "expired": False, "size_in_bytes": oversized}]
        },
    )

    results = discover_repos(gh, mode="repo-search", today=date(2026, 12, 10))

    assert gh.downloaded_artifacts == []  # never downloaded
    assert len(results) == 1
    assert results[0].report_size_mb == 21.0
    assert results[0].testcases_found == "skipped (>20 MB)"
    table = format_discover_table(results)
    assert "skipped (>20 MB)" in table
    assert "21.00" in table


def test_discover_cli_default_code_search(monkeypatch, tmp_path, capsys):
    from testsel import cli
    from testsel.shared.config import Settings

    zip_blob = make_junit_zip(3)
    fake_gh = FakeDiscoverGitHub(
        code_items_by_query={
            "upload-artifact junit path:.github/workflows": [
                {
                    "repository": {
                        "full_name": "org/repo",
                        "fork": False,
                        "archived": False,
                        "stargazers_count": 750,
                        "language": "Python",
                    }
                }
            ]
        },
        runs_by_repo={"org/repo": [{"id": 1, "name": "Unit Tests"}]},
        artifacts_by_run={
            1: [
                {"id": 10, "name": "pytest-junit", "expired": False, "size_in_bytes": len(zip_blob)}
            ]
        },
        blobs_by_artifact={10: zip_blob},
    )

    monkeypatch.setattr(
        cli.Settings,
        "from_env",
        classmethod(
            lambda cls: Settings(
                database_url="postgresql://x:x@localhost:5432/x",
                github_tokens=("tok",),
                data_dir=tmp_path,
            )
        ),
    )
    monkeypatch.setattr(cli, "GitHubClient", lambda tokens, cache_dir: fake_gh)

    rc = cli.main(["discover", "--limit", "5"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "org/repo" in out
    assert "pytest-junit" in out
    assert "report_size_mb" in out
    assert "testcases_found" in out
    assert "artifact_names_seen" in out
    assert (tmp_path / "discover.csv").exists()


def test_discover_artifact_names_seen_cap_and_event_filter():
    gh = FakeDiscoverGitHub(
        repos=[{"full_name": "org/pushy", "stargazers_count": 400}],
        runs_by_repo={"org/pushy": [{"id": 1, "name": "CI"}, {"id": 2, "name": "Tests"}]},
        artifacts_by_run={
            1: [
                {"id": 1, "name": "dist-a", "expired": False},
                {"id": 2, "name": "dist-b", "expired": False},
                {"id": 3, "name": "dist-c", "expired": False},
            ],
            2: [
                {"id": 4, "name": "dist-b", "expired": False},  # duplicate
                {"id": 5, "name": "dist-d", "expired": False},
                {"id": 6, "name": "dist-e", "expired": False},
                {"id": 7, "name": "dist-f", "expired": False},  # 6th distinct name -> omitted
            ],
        },
    )

    results = discover_repos(gh, mode="repo-search", event="push", today=date(2026, 12, 11))

    assert gh.run_queries == [("org/pushy", "2026-10-12", "push")]
    assert len(results) == 1
    assert results[0].artifact_names_seen == ("dist-a", "dist-b", "dist-c", "dist-d", "dist-e")
