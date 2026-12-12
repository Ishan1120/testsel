import io
import zipfile

from testsel.collector.collector import collect_repo
from testsel.shared.store import InMemoryStore

REPORT = b"""<testsuite>
<testcase classname="t.a" name="test_ok" time="0.1"/>
<testcase classname="t.a" name="test_bad" time="0.2"><failure type="AssertionError"/></testcase>
</testsuite>"""


def zip_of(xml: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("junit.xml", xml)
    return buf.getvalue()


def run_dict(run_id, **over):
    base = {
        "id": run_id,
        "head_sha": f"head{run_id}",
        "name": "CI",
        "event": "pull_request",
        "conclusion": "failure",
        "run_attempt": 1,
        "run_started_at": "2026-01-02T00:00:00Z",
        "updated_at": "2026-01-02T00:10:00Z",
        "pull_requests": [{"number": 7, "base": {"sha": "basesha"}}],
    }
    base.update(over)
    return base


class FakeGitHub:
    def __init__(self):
        self.runs = [
            run_dict(1),
            run_dict(2, conclusion="cancelled"),
            run_dict(3, pull_requests=[]),  # fork PR
            run_dict(4),  # no artifact
            run_dict(5, conclusion="success"),
        ]
        self.artifacts = {
            1: [{"id": 11, "name": "pytest-junit", "expired": False}],
            4: [{"id": 41, "name": "coverage-html", "expired": False}],
            5: [
                {"id": 51, "name": "test-results", "expired": False},
                {"id": 52, "name": "test-results-old", "expired": False},
            ],
        }
        self.blobs = {11: zip_of(REPORT), 51: zip_of(REPORT), 52: None}
        self.commit_pulls = {}
        self.branch_pulls = {}
        self.calls = {"download": 0, "compare": 0, "commit_pulls": 0, "branch_pulls": 0}

    def iter_workflow_runs(self, owner, repo, since):
        yield from self.runs

    def list_artifacts(self, owner, repo, run_id):
        return self.artifacts.get(run_id, [])

    def download_artifact(self, owner, repo, artifact_id):
        self.calls["download"] += 1
        return self.blobs[artifact_id]

    def get_pull(self, owner, repo, number):
        return {
            "title": "Fix bug",
            "user": {"login": "alice"},
            "created_at": "2026-01-01T00:00:00Z",
        }

    def list_commit_pulls(self, owner, repo, sha):
        self.calls["commit_pulls"] += 1
        return self.commit_pulls.get(sha, [])

    def list_branch_pulls(self, owner, repo, head_owner, head_branch):
        self.calls["branch_pulls"] += 1
        return self.branch_pulls.get((head_owner, head_branch), [])

    def iter_compare_files(self, owner, repo, base, head):
        self.calls["compare"] += 1
        yield {
            "filename": "src/app.py",
            "status": "modified",
            "additions": 3,
            "deletions": 1,
            "patch": "@@ -1 +1 @@",
        }


def test_collect_saves_only_usable_runs():
    gh, store = FakeGitHub(), InMemoryStore()
    stats = collect_repo(gh, store, "o", "r", "2026-01-01")

    assert set(store.runs) == {1, 5}
    assert stats["saved_runs"] == 2
    assert stats["skipped_conclusion"] == 1
    assert stats["skipped_no_pr"] == 1
    assert stats["skipped_no_results"] == 1
    assert stats["artifact_unavailable"] == 1  # test-results-old returned None

    outcomes = {r.test_id: r.outcome for r in store.results[1]}
    assert outcomes == {"t.a::test_ok": "pass", "t.a::test_bad": "fail"}
    assert store.run_files[1][0].filename == "src/app.py"
    assert store.runs[1]["run"].base_sha == "basesha"
    assert len(store.prs) == 1  # PR 7 fetched once and shared by both runs


def test_collect_is_idempotent():
    gh, store = FakeGitHub(), InMemoryStore()
    collect_repo(gh, store, "o", "r", "2026-01-01")
    downloads_after_first = gh.calls["download"]
    stats = collect_repo(gh, store, "o", "r", "2026-01-01")

    assert stats["saved_runs"] == 0
    assert stats["already_have"] == 2
    assert len(store.runs) == 2
    assert gh.calls["download"] == downloads_after_first  # stored runs are never re-downloaded


def test_max_runs_limits_work():
    gh, store = FakeGitHub(), InMemoryStore()
    stats = collect_repo(gh, store, "o", "r", "2026-01-01", max_runs=1)
    assert stats["seen"] == 1
    assert set(store.runs) == {1}


def test_corrupt_artifact_is_rejected_not_fatal():
    gh, store = FakeGitHub(), InMemoryStore()
    gh.blobs[11] = b"this is not a zip"
    stats = collect_repo(gh, store, "o", "r", "2026-01-01")
    assert stats["artifact_rejected"] == 1
    assert 1 not in store.runs and 5 in store.runs


def test_collect_links_fork_pr_via_commit():
    gh, store = FakeGitHub(), InMemoryStore()
    gh.commit_pulls["head3"] = [
        {"number": 42, "base": {"sha": "forkbase"}},
        {"number": 99, "base": {"sha": "ignored"}},
    ]
    gh.artifacts[3] = [{"id": 31, "name": "pytest-junit", "expired": False}]
    gh.blobs[31] = zip_of(REPORT)

    stats = collect_repo(gh, store, "o", "r", "2026-01-01")

    assert stats["linked_via_commit"] == 1
    assert stats["skipped_no_pr"] == 0
    assert stats["saved_runs"] == 3
    assert 3 in store.runs
    assert store.runs[3]["run"].base_sha == "forkbase"
    assert (1, 42) in store.prs


def test_collect_does_not_lookup_commit_pulls_for_push_event():
    gh, store = FakeGitHub(), InMemoryStore()
    gh.runs = [run_dict(10, event="push", pull_requests=[])]
    stats = collect_repo(gh, store, "o", "r", "2026-01-01")

    assert stats["skipped_no_pr"] == 1
    assert stats["linked_via_commit"] == 0
    assert gh.calls["commit_pulls"] == 0


def test_max_runs_stops_after_saving_and_max_scan_caps_total():
    gh, store = FakeGitHub(), InMemoryStore()
    gh.runs = [
        run_dict(10, conclusion="cancelled"),
        run_dict(11, conclusion="cancelled"),
        run_dict(1),
        run_dict(5, conclusion="success"),
    ]
    stats = collect_repo(gh, store, "o", "r", "2026-01-01", max_runs=1, max_scan=10)
    assert stats["seen"] == 3
    assert stats["skipped_conclusion"] == 2
    assert stats["saved_runs"] == 1
    assert set(store.runs) == {1}

    gh2, store2 = FakeGitHub(), InMemoryStore()
    gh2.runs = gh.runs
    stats2 = collect_repo(gh2, store2, "o", "r", "2026-01-01", max_runs=10, max_scan=2)
    assert stats2["seen"] == 2
    assert stats2["saved_runs"] == 0
    assert store2.runs == {}


def test_collect_links_fork_pr_via_branch_prefers_matching_sha():
    gh, store = FakeGitHub(), InMemoryStore()
    gh.runs = [
        run_dict(
            3,
            pull_requests=[],
            head_branch="fix-bug",
            head_repository={"owner": {"login": "forkuser"}},
        )
    ]
    gh.branch_pulls[("forkuser", "fix-bug")] = [
        {
            "number": 80,
            "head": {"sha": "older_sha"},
            "base": {"sha": "wrong_base"},
            "created_at": "2026-01-05T00:00:00Z",
        },
        {
            "number": 81,
            "head": {"sha": "head3"},
            "base": {"sha": "matched_base"},
            "created_at": "2026-01-01T00:00:00Z",
        },
    ]
    gh.artifacts[3] = [{"id": 31, "name": "pytest-junit", "expired": False}]
    gh.blobs[31] = zip_of(REPORT)

    stats = collect_repo(gh, store, "o", "r", "2026-01-01")

    assert stats["linked_via_branch"] == 1
    assert stats["linked_via_commit"] == 0
    assert stats["skipped_no_pr"] == 0
    assert store.runs[3]["run"].base_sha == "matched_base"
    assert (1, 81) in store.prs


def test_collect_links_fork_pr_via_branch_falls_back_to_most_recent():
    gh, store = FakeGitHub(), InMemoryStore()
    gh.runs = [
        run_dict(
            3,
            pull_requests=[],
            head_branch="fix-bug",
            head_repository={"owner": {"login": "forkuser"}},
        )
    ]
    gh.branch_pulls[("forkuser", "fix-bug")] = [
        {
            "number": 70,
            "head": {"sha": "old"},
            "base": {"sha": "old_base"},
            "created_at": "2026-01-01T00:00:00Z",
        },
        {
            "number": 71,
            "head": {"sha": "rebased"},
            "base": {"sha": "newest_base"},
            "created_at": "2026-01-03T00:00:00Z",
        },
    ]
    gh.artifacts[3] = [{"id": 31, "name": "pytest-junit", "expired": False}]
    gh.blobs[31] = zip_of(REPORT)

    stats = collect_repo(gh, store, "o", "r", "2026-01-01")

    assert stats["linked_via_branch"] == 1
    assert store.runs[3]["run"].base_sha == "newest_base"
    assert (1, 71) in store.prs


def test_parsed_artifact_cache_avoids_redownload_and_skips_failures(tmp_path):
    gh, store1 = FakeGitHub(), InMemoryStore()
    gh.runs = [run_dict(1)]
    stats1 = collect_repo(gh, store1, "o", "r", "2026-01-01", parsed_cache_dir=tmp_path)

    assert stats1["saved_runs"] == 1
    assert gh.calls["download"] == 1
    assert (tmp_path / "11.json.gz").exists()

    # Re-run against a fresh store (simulating crash recovery before DB commit)
    gh2, store2 = FakeGitHub(), InMemoryStore()
    gh2.runs = [run_dict(1)]
    gh2.blobs = {}  # would KeyError if download_artifact were called
    stats2 = collect_repo(gh2, store2, "o", "r", "2026-01-01", parsed_cache_dir=tmp_path)

    assert stats2["saved_runs"] == 1
    assert stats2["artifact_cache_hits"] == 1
    assert gh2.calls["download"] == 0
    assert store2.results[1] == store1.results[1]

    # Corrupt / unavailable artifacts must never be cached
    gh3, store3 = FakeGitHub(), InMemoryStore()
    gh3.runs = [run_dict(9)]
    gh3.artifacts[9] = [
        {"id": 91, "name": "pytest-bad", "expired": False},
        {"id": 92, "name": "pytest-missing", "expired": False},
    ]
    gh3.blobs = {91: b"not a zip", 92: None}
    stats3 = collect_repo(gh3, store3, "o", "r", "2026-01-01", parsed_cache_dir=tmp_path)

    assert stats3["artifact_rejected"] == 1
    assert stats3["artifact_unavailable"] == 1
    assert not (tmp_path / "91.json.gz").exists()
    assert not (tmp_path / "92.json.gz").exists()
