"""Thin GitHub REST client built for bulk collection.

Features: token pool with rotation, primary rate-limit waiting, retry with
exponential backoff on 5xx / secondary limits, and an on-disk ETag cache so
re-running the collector costs almost no rate limit (304 responses are free).
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import requests

log = logging.getLogger(__name__)

API = "https://api.github.com"
MAX_ARTIFACT_BYTES = 100 * 1024 * 1024


class GitHubError(RuntimeError):
    pass


class NotFound(GitHubError):
    pass


class Gone(GitHubError):
    """Resource expired (artifacts and logs are deleted after the retention window)."""


class _Bucket:
    def __init__(self) -> None:
        self.remaining: int | None = None
        self.reset_at: float = 0.0


class _Token:
    def __init__(self, value: str):
        self.value = value
        self.buckets: dict[str, _Bucket] = {}

    def bucket(self, resource: str) -> _Bucket:
        if resource not in self.buckets:
            self.buckets[resource] = _Bucket()
        return self.buckets[resource]


class GitHubClient:
    def __init__(
        self,
        tokens: list[str] | tuple[str, ...],
        cache_dir: Path,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_retries: int = 5,
        search_interval: float = 2.0,
        code_search_interval: float = 6.0,
    ):
        if not tokens:
            raise ValueError("at least one GitHub token is required (set GITHUB_TOKENS)")
        self._tokens = [_Token(t) for t in tokens]
        self._cache_dir = Path(cache_dir)
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._session = session or requests.Session()
        self._sleep = sleep
        self._max_retries = max_retries
        self._search_interval = search_interval
        self._code_search_interval = code_search_interval
        self._last_search_at: dict[str, float] = {}

    @property
    def cache_dir(self) -> Path:
        """Root directory for on-disk GitHub response and parsed artifact caches."""
        return self._cache_dir

    # ---- token pool -------------------------------------------------------
    def _pick_token(self, resource: str = "core") -> _Token:
        now = time.time()
        usable = [
            t
            for t in self._tokens
            if (b := t.bucket(resource)).remaining is None or b.remaining > 0 or b.reset_at <= now
        ]
        if usable:
            return max(
                usable,
                key=lambda t: r if (r := t.bucket(resource).remaining) is not None else 10**9,
            )
        soonest = min(self._tokens, key=lambda t: t.bucket(resource).reset_at)
        b = soonest.bucket(resource)
        wait = max(b.reset_at - now, 0) + 1
        log.warning("all tokens rate limited for %s; sleeping %.0fs", resource, wait)
        self._sleep(wait)
        b.remaining = None
        return soonest

    @staticmethod
    def _update_limits(tok: _Token, resp: requests.Response, default_resource: str = "core") -> str:
        resource = resp.headers.get("X-RateLimit-Resource") or default_resource
        b = tok.bucket(resource)
        rem = resp.headers.get("X-RateLimit-Remaining")
        reset = resp.headers.get("X-RateLimit-Reset")
        if rem is not None:
            b.remaining = int(rem)
        if reset is not None:
            b.reset_at = float(reset)
        return resource

    # ---- core request -----------------------------------------------------
    def _request(
        self,
        url: str,
        params: dict | None = None,
        headers: dict | None = None,
        stream: bool = False,
    ) -> requests.Response:
        if "/search/code" in url:
            default_resource = "code_search"
        elif "/search/" in url:
            default_resource = "search"
        else:
            default_resource = "core"
        backoff = 2.0
        for attempt in range(self._max_retries + 1):
            tok = self._pick_token(default_resource)
            h = {
                "Authorization": f"Bearer {tok.value}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                **(headers or {}),
            }
            try:
                resp = self._session.get(url, params=params, headers=h, stream=stream, timeout=60)
            except requests.RequestException as exc:
                if attempt == self._max_retries:
                    raise GitHubError(f"network error for {url}: {exc}") from exc
                self._sleep(backoff)
                backoff *= 2
                continue
            res_name = self._update_limits(tok, resp, default_resource)
            b = tok.bucket(res_name)

            if resp.status_code in (200, 304):
                return resp
            if resp.status_code == 404:
                raise NotFound(url)
            if resp.status_code == 410:
                raise Gone(url)
            limited = resp.status_code in (403, 429) and (
                b.remaining == 0
                or "retry-after" in resp.headers
                or "rate limit" in resp.text.lower()
            )
            if limited:
                retry_after = resp.headers.get("Retry-After")
                if retry_after:
                    self._sleep(float(retry_after) + 1)
                else:
                    b.remaining = 0
                    if b.reset_at <= time.time():
                        b.reset_at = time.time() + backoff
                        backoff *= 2
                continue
            if resp.status_code >= 500 and attempt < self._max_retries:
                self._sleep(backoff)
                backoff *= 2
                continue
            raise GitHubError(f"{resp.status_code} for {url}: {resp.text[:200]}")
        raise GitHubError(f"retries exhausted for {url}")

    # ---- cached JSON GET --------------------------------------------------
    def _cache_path(self, url: str, params: dict | None) -> Path:
        key = hashlib.sha256((url + json.dumps(params or {}, sort_keys=True)).encode()).hexdigest()
        return self._cache_dir / key[:2] / f"{key}.json"

    def get_json(self, path: str, params: dict | None = None) -> tuple[object, str | None]:
        """Return (decoded body, next-page URL or None). Uses ETag revalidation."""
        url = path if path.startswith("http") else f"{API}{path}"
        cache_file = self._cache_path(url, params)
        headers = {}
        cached = None
        if cache_file.exists():
            cached = json.loads(cache_file.read_text())
            if cached.get("etag"):
                headers["If-None-Match"] = cached["etag"]
        resp = self._request(url, params, headers)
        if resp.status_code == 304 and cached is not None:
            return cached["body"], cached.get("next")
        body = resp.json()
        nxt = resp.links.get("next", {}).get("url")
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(
            json.dumps({"etag": resp.headers.get("ETag"), "body": body, "next": nxt})
        )
        return body, nxt

    def paginate(self, path: str, params: dict | None = None, key: str | None = None) -> Iterator:
        params = {"per_page": 100, **(params or {})}
        url: str | None = path
        first = True
        while url:
            body, nxt = self.get_json(url, params if first else None)
            first = False
            items = body[key] if key else body
            yield from items
            url = nxt

    # ---- domain methods used by the collector -----------------------------
    def _paginate_search(
        self,
        path: str,
        params: dict,
        resource: str,
        interval: float,
        limit: int | None = None,
    ) -> Iterator[dict]:
        if limit is not None and limit <= 0:
            return
        per_page = min(limit, 100) if limit is not None else 100
        query_params = {**params, "per_page": per_page}
        url: str | None = path
        first = True
        yielded = 0
        while url:
            last_at = self._last_search_at.get(resource)
            if last_at is not None and interval > 0:
                elapsed = time.monotonic() - last_at
                if elapsed < interval:
                    self._sleep(interval - elapsed)
            self._last_search_at[resource] = time.monotonic()
            body, nxt = self.get_json(url, query_params if first else None)
            first = False
            items = body.get("items", [])  # type: ignore[union-attr]
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            url = nxt

    def search_repositories(
        self,
        query: str,
        sort: str = "updated",
        order: str = "desc",
        limit: int | None = None,
    ) -> Iterator[dict]:
        """Search repositories via GitHub Search API, pacing for its 30 req/min limit."""
        yield from self._paginate_search(
            "/search/repositories",
            {"q": query, "sort": sort, "order": order},
            resource="search",
            interval=self._search_interval,
            limit=limit,
        )

    def search_code(self, query: str, limit: int | None = None) -> Iterator[dict]:
        """Search code via GitHub Code Search API, pacing for its 10 req/min limit."""
        yield from self._paginate_search(
            "/search/code",
            {"q": query},
            resource="code_search",
            interval=self._code_search_interval,
            limit=limit,
        )

    def get_repo(self, owner: str, repo: str) -> dict | None:
        """Fetch full repository metadata, or None if not found."""
        try:
            body, _ = self.get_json(f"/repos/{owner}/{repo}")
        except NotFound:
            return None
        return body  # type: ignore[return-value]

    def iter_workflow_runs(
        self, owner: str, repo: str, since: str, event: str = "pull_request"
    ) -> Iterator[dict]:
        """Iterate completed workflow runs created on or after ``since``."""
        params: dict[str, object] = {"status": "completed", "created": f">={since}"}
        if event and event.lower() != "all":
            params["event"] = event
        yield from self.paginate(f"/repos/{owner}/{repo}/actions/runs", params, key="workflow_runs")

    def list_artifacts(self, owner: str, repo: str, run_id: int) -> list[dict]:
        body, _ = self.get_json(
            f"/repos/{owner}/{repo}/actions/runs/{run_id}/artifacts", {"per_page": 100}
        )
        return body["artifacts"]

    def download_artifact(self, owner: str, repo: str, artifact_id: int) -> bytes | None:
        """Download an artifact zip; returns None if it expired or is too large."""
        url = f"{API}/repos/{owner}/{repo}/actions/artifacts/{artifact_id}/zip"
        try:
            resp = self._request(url, stream=True)
        except (Gone, NotFound):
            return None
        size = int(resp.headers.get("Content-Length") or 0)
        if size > MAX_ARTIFACT_BYTES:
            resp.close()
            return None
        buf = bytearray()
        for chunk in resp.iter_content(1 << 16):
            buf.extend(chunk)
            if len(buf) > MAX_ARTIFACT_BYTES:
                resp.close()
                return None
        return bytes(buf)

    def get_pull(self, owner: str, repo: str, number: int) -> dict | None:
        try:
            body, _ = self.get_json(f"/repos/{owner}/{repo}/pulls/{number}")
        except NotFound:
            return None
        return body  # type: ignore[return-value]

    def list_commit_pulls(self, owner: str, repo: str, sha: str) -> list[dict]:
        """List pull requests associated with a commit SHA (for fork PR fallback)."""
        try:
            body, _ = self.get_json(f"/repos/{owner}/{repo}/commits/{sha}/pulls", {"per_page": 100})
        except NotFound:
            return []
        return body if isinstance(body, list) else []

    def list_branch_pulls(
        self, owner: str, repo: str, head_owner: str, head_branch: str
    ) -> list[dict]:
        """List pull requests for a fork/branch head ref (second fork-PR fallback)."""
        try:
            body, _ = self.get_json(
                f"/repos/{owner}/{repo}/pulls",
                {"state": "all", "head": f"{head_owner}:{head_branch}", "per_page": 100},
            )
        except NotFound:
            return []
        return body if isinstance(body, list) else []

    def iter_compare_files(self, owner: str, repo: str, base: str, head: str) -> Iterator[dict]:
        """Files changed between base and head, i.e. what a model sees for this commit."""
        page = 1
        while True:
            try:
                body, _ = self.get_json(
                    f"/repos/{owner}/{repo}/compare/{base}...{head}",
                    {"per_page": 100, "page": page},
                )
            except NotFound:  # force-pushed away or garbage collected
                return
            files = body.get("files", [])  # type: ignore[union-attr]
            yield from files
            if len(files) < 100:
                return
            page += 1
