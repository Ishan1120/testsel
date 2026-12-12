from datetime import UTC, datetime

from testsel import cli
from testsel.shared.config import Settings


class FakeStatsStore:
    def __init__(self, stats):
        self._stats = stats

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def get_stats(self):
        return self._stats


def test_stats_cli_prints_counts_and_date_range(monkeypatch, capsys):
    sample = {
        "repos": 2,
        "prs": 12,
        "runs": 13,
        "tests": 45000,
        "results": 1232000,
        "failures": 142,
        "min_started_at": datetime(2026, 11, 10, 1, 0, tzinfo=UTC),
        "max_started_at": datetime(2026, 12, 11, 18, 0, tzinfo=UTC),
        "runs_per_repo": [("huggingface/transformers", 10), ("home-assistant/core", 3)],
    }
    monkeypatch.setattr(
        cli.Settings,
        "from_env",
        classmethod(
            lambda cls: Settings(
                database_url="postgresql://x:x@localhost:5432/x",
                github_tokens=(),
                data_dir=cli.Path("data"),
            )
        ),
    )
    monkeypatch.setattr(cli, "PostgresStore", lambda url: FakeStatsStore(sample))

    rc = cli.main(["stats"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "repos:       2" in out
    assert "prs:         12" in out
    assert "runs:        13" in out
    assert "tests:       45000" in out
    assert "results:     1232000" in out
    assert "failures:    142" in out
    assert "2026-11-10T01:00:00+00:00 .. 2026-12-11T18:00:00+00:00" in out
    assert "huggingface/transformers: 10" in out
    assert "home-assistant/core: 3" in out
