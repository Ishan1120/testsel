from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import yaml

from testsel.collector.collector import DEFAULT_ARTIFACT_PATTERN, collect_repo
from testsel.collector.discover import (
    DEFAULT_STARS_RANGE,
    discover_repos,
    format_discover_table,
    write_discover_csv,
)
from testsel.collector.github_client import GitHubClient
from testsel.shared.config import Settings
from testsel.shared.store import PostgresStore


def _split_repo(full_name: str) -> tuple[str, str]:
    owner, _, name = full_name.partition("/")
    if not owner or not name:
        raise SystemExit(f"repo must look like owner/name, got {full_name!r}")
    return owner, name


def _cmd_init_db(args, settings: Settings) -> int:
    with PostgresStore(settings.database_url) as store:
        store.init_schema(Path(args.schema))
    print("schema applied")
    return 0


def _cmd_collect(args, settings: Settings) -> int:
    owner, name = _split_repo(args.repo)
    gh = GitHubClient(settings.github_tokens, settings.data_dir / "cache")
    with PostgresStore(settings.database_url) as store:
        stats = collect_repo(
            gh,
            store,
            owner,
            name,
            since=args.since,
            max_runs=args.max_runs,
            max_scan=args.max_scan,
            artifact_pattern=args.artifact_pattern,
            parsed_cache_dir=settings.data_dir / "cache" / "parsed",
        )
    print(dict(stats))
    return 0


def _cmd_collect_all(args, settings: Settings) -> int:
    cfg = yaml.safe_load(Path(args.config).read_text())
    defaults = cfg.get("defaults", {})
    gh = GitHubClient(settings.github_tokens, settings.data_dir / "cache")
    with PostgresStore(settings.database_url) as store:
        for entry in cfg["repos"]:
            owner, name = _split_repo(entry["name"])
            merged = {**defaults, **entry}
            collect_repo(
                gh,
                store,
                owner,
                name,
                since=merged["since"],
                max_runs=merged.get("max_runs", 500),
                max_scan=merged.get("max_scan", 300),
                artifact_pattern=merged.get("artifact_pattern", DEFAULT_ARTIFACT_PATTERN),
                parsed_cache_dir=settings.data_dir / "cache" / "parsed",
            )
    return 0


def _cmd_stats(args, settings: Settings) -> int:
    with PostgresStore(settings.database_url) as store:
        stats = store.get_stats()
    min_dt = stats["min_started_at"]
    max_dt = stats["max_started_at"]
    date_range = f"{min_dt.isoformat()} .. {max_dt.isoformat()}" if min_dt and max_dt else "n/a"
    print(f"repos:       {stats['repos']}")
    print(f"prs:         {stats['prs']}")
    print(f"runs:        {stats['runs']}")
    print(f"tests:       {stats['tests']}")
    print(f"results:     {stats['results']}")
    print(f"failures:    {stats['failures']}")
    print(f"started_at:  {date_range}")
    print("runs per repo:")
    if stats["runs_per_repo"]:
        for repo_name, count in stats["runs_per_repo"]:
            print(f"  {repo_name}: {count}")
    else:
        print("  (none)")
    return 0


def _cmd_discover(args, settings: Settings) -> int:
    gh = GitHubClient(settings.github_tokens, settings.data_dir / "cache")
    results = discover_repos(
        gh,
        mode=args.mode,
        language=args.language,
        stars_range=args.stars_range,
        min_stars=args.min_stars,
        limit=args.limit,
        runs_per_repo=args.runs_per_repo,
        artifact_pattern=args.artifact_pattern,
        event=args.event,
    )
    write_discover_csv(results, settings.data_dir / "discover.csv")
    print(format_discover_table(results))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="testsel")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-db", help="apply db/schema.sql")
    p.add_argument("--schema", default="db/schema.sql")
    p.set_defaults(func=_cmd_init_db)

    p = sub.add_parser("stats", help="print database collection statistics")
    p.set_defaults(func=_cmd_stats)

    p = sub.add_parser("collect", help="collect one repository")
    p.add_argument("--repo", required=True, help="owner/name")
    p.add_argument("--since", required=True, help="YYYY-MM-DD")
    p.add_argument("--max-runs", type=int, default=200, help="stop after saving this many runs")
    p.add_argument("--max-scan", type=int, default=300, help="max total workflow runs to inspect")
    p.add_argument("--artifact-pattern", default=DEFAULT_ARTIFACT_PATTERN)
    p.set_defaults(func=_cmd_collect)

    p = sub.add_parser("collect-all", help="collect every repo in a YAML config")
    p.add_argument("--config", default="configs/repos.yaml")
    p.set_defaults(func=_cmd_collect_all)

    p = sub.add_parser("discover", help="find repositories with test report artifacts")
    p.add_argument(
        "--mode",
        choices=["code-search", "repo-search"],
        default="code-search",
        help="discovery strategy (default: code-search)",
    )
    p.add_argument("--language", default="python")
    p.add_argument("--stars-range", default=DEFAULT_STARS_RANGE, help="MIN..MAX star count filter")
    p.add_argument("--min-stars", type=int, default=None, help="override minimum stars")
    p.add_argument("--limit", type=int, default=40)
    p.add_argument("--runs-per-repo", type=int, default=30)
    p.add_argument(
        "--event", default="pull_request", help="workflow event filter (e.g. pull_request, push)"
    )
    p.add_argument("--artifact-pattern", default=DEFAULT_ARTIFACT_PATTERN)
    p.set_defaults(func=_cmd_discover)

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    return args.func(args, Settings.from_env())


if __name__ == "__main__":
    sys.exit(main())
