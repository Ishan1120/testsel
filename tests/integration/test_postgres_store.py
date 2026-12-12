from __future__ import annotations

import uuid

import psycopg
import pytest

from testsel.shared.config import Settings
from testsel.shared.models import ChangedFile, RunRecord, TestResult
from testsel.shared.store import PostgresStore

pytestmark = pytest.mark.integration


@pytest.fixture
def pg_url() -> str:
    db_url = Settings.from_env().database_url
    try:
        with psycopg.connect(db_url, connect_timeout=2, autocommit=True) as conn:
            conn.execute("SELECT 1")
    except Exception as exc:
        pytest.skip(f"PostgreSQL unreachable at {db_url}: {exc}")
    return db_url


def test_postgres_store_persists_across_connections_and_is_idempotent(pg_url: str) -> None:
    suffix = uuid.uuid4().hex[:8]
    owner = "__testsel_integration__"
    name = f"repo_{suffix}"
    run_id = 9_000_000_000 + (uuid.uuid4().int % 1_000_000_000)

    run = RunRecord(
        run_id=run_id,
        head_sha=f"head_{suffix}",
        base_sha=f"base_{suffix}",
        run_attempt=1,
        workflow_name="CI",
        event="pull_request",
        conclusion="failure",
        started_at="2026-12-10T00:00:00Z",
        completed_at="2026-12-10T00:10:00Z",
    )
    files = [
        ChangedFile(
            filename="src/app.py",
            status="modified",
            additions=4,
            deletions=1,
            patch="@@ -1 +1 @@",
        )
    ]
    results = [
        TestResult("t.a::test_ok", "pass", 0.1, None),
        TestResult("t.a::test_fail", "fail", 0.2, "AssertionError"),
    ]

    store1 = PostgresStore(pg_url)
    store2 = PostgresStore(pg_url)
    repo_id: int | None = None
    try:
        store1.init_schema()
        repo_id = store1.upsert_repo(owner, name)
        pr_id = store1.upsert_pr(repo_id, 77, "Integration PR", "tester", "2026-12-10T00:00:00Z")

        # Calling has_run() before save_run() must not trap subsequent writes in an uncommitted tx.
        assert store1.has_run(run_id) is False
        store1.save_run(repo_id, pr_id, run, files, results)

        # Read back on a completely separate connection.
        assert store2.has_run(run_id) is True
        row = store2._conn.execute(
            "SELECT repo_id, pr_id, head_sha, base_sha FROM ci_runs WHERE run_id = %s",
            (run_id,),
        ).fetchone()
        assert row == (repo_id, pr_id, f"head_{suffix}", f"base_{suffix}")

        file_count = store2._conn.execute(
            "SELECT COUNT(*) FROM run_files WHERE run_id = %s", (run_id,)
        ).fetchone()[0]
        res_count = store2._conn.execute(
            "SELECT COUNT(*) FROM test_results WHERE run_id = %s", (run_id,)
        ).fetchone()[0]
        assert (file_count, res_count) == (1, 2)

        stats = store2.get_stats()
        assert stats["runs"] >= 1
        assert stats["results"] >= 2
        assert stats["failures"] >= 1

        # Saving the same run a second time must be idempotent.
        store1.save_run(repo_id, pr_id, run, files, results)
        res_count_after = store2._conn.execute(
            "SELECT COUNT(*) FROM test_results WHERE run_id = %s", (run_id,)
        ).fetchone()[0]
        assert res_count_after == 2
    finally:
        try:
            with psycopg.connect(pg_url, autocommit=True) as cleanup_conn:
                cleanup_conn.execute("DELETE FROM ci_runs WHERE run_id = %s", (run_id,))
                if repo_id is not None:
                    cleanup_conn.execute("DELETE FROM repos WHERE id = %s", (repo_id,))
        finally:
            store1.close()
            store2.close()
