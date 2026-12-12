import json

import pytest

from testsel.collector.github_client import GitHubClient, GitHubError, NotFound


class FakeResp:
    def __init__(self, status=200, body=None, headers=None, links=None, text=""):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self.links = links or {}
        self.text = text or json.dumps(body)

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def get(self, url, params=None, headers=None, stream=False, timeout=None):
        self.requests.append({"url": url, "params": params, "headers": headers})
        return self.responses.pop(0)


def client(tmp_path, responses, tokens=("tok1",)):
    sleeps = []
    c = GitHubClient(list(tokens), tmp_path, FakeSession(responses), sleep=sleeps.append)
    return c, sleeps


def test_etag_cache_revalidates_with_304(tmp_path):
    c, _ = client(
        tmp_path,
        [
            FakeResp(200, {"a": 1}, {"ETag": 'W/"x"', "X-RateLimit-Remaining": "50"}),
            FakeResp(304, None, {"X-RateLimit-Remaining": "50"}),
        ],
    )
    assert c.get_json("/repos/o/r/pulls/1")[0] == {"a": 1}
    assert c.get_json("/repos/o/r/pulls/1")[0] == {"a": 1}  # served from cache
    assert c._session.requests[1]["headers"]["If-None-Match"] == 'W/"x"'


def test_pagination_follows_next_link(tmp_path):
    c, _ = client(
        tmp_path,
        [
            FakeResp(
                200,
                {"workflow_runs": [{"id": 1}]},
                links={"next": {"url": "https://api.github.com/page2"}},
            ),
            FakeResp(200, {"workflow_runs": [{"id": 2}]}),
        ],
    )
    runs = list(c.paginate("/repos/o/r/actions/runs", key="workflow_runs"))
    assert [r["id"] for r in runs] == [1, 2]


def test_rate_limit_rotates_to_second_token(tmp_path):
    c, sleeps = client(
        tmp_path,
        [
            FakeResp(403, {"message": "API rate limit exceeded"}, {"X-RateLimit-Remaining": "0"}),
            FakeResp(200, {"ok": True}, {"X-RateLimit-Remaining": "4999"}),
        ],
        tokens=("tok1", "tok2"),
    )
    assert c.get_json("/x")[0] == {"ok": True}
    auth = [r["headers"]["Authorization"] for r in c._session.requests]
    assert auth[0] != auth[1]  # switched token, no sleeping needed
    assert sleeps == []


def test_5xx_retries_with_backoff(tmp_path):
    c, sleeps = client(tmp_path, [FakeResp(502, text="bad gateway"), FakeResp(200, {"ok": 1})])
    assert c.get_json("/x")[0] == {"ok": 1}
    assert sleeps == [2.0]


def test_404_raises_not_found(tmp_path):
    c, _ = client(tmp_path, [FakeResp(404, {"message": "Not Found"})])
    with pytest.raises(NotFound):
        c.get_json("/x")


def test_other_errors_raise(tmp_path):
    c, _ = client(tmp_path, [FakeResp(422, {"message": "bad"})])
    with pytest.raises(GitHubError):
        c.get_json("/x")


def test_requires_a_token(tmp_path):
    with pytest.raises(ValueError):
        GitHubClient([], tmp_path)


def test_search_repositories_paginates_respects_limit_and_paces(tmp_path):
    sleeps = []
    c = GitHubClient(
        ["tok1"],
        tmp_path,
        FakeSession(
            [
                FakeResp(
                    200,
                    {"items": [{"full_name": "a/1"}, {"full_name": "a/2"}]},
                    headers={"X-RateLimit-Resource": "search", "X-RateLimit-Remaining": "29"},
                    links={"next": {"url": "https://api.github.com/search/repositories?page=2"}},
                ),
                FakeResp(
                    200,
                    {"items": [{"full_name": "a/3"}, {"full_name": "a/4"}]},
                    headers={"X-RateLimit-Resource": "search", "X-RateLimit-Remaining": "28"},
                ),
            ]
        ),
        sleep=sleeps.append,
        search_interval=2.0,
    )

    items = list(c.search_repositories("language:python stars:>=500", limit=3))
    assert [i["full_name"] for i in items] == ["a/1", "a/2", "a/3"]
    assert len(sleeps) == 1  # paced before page 2


def test_search_rate_limit_does_not_block_core_requests(tmp_path):
    import time

    future_reset = str(int(time.time()) + 60)
    sleeps = []
    c = GitHubClient(
        ["tok1"],
        tmp_path,
        FakeSession(
            [
                FakeResp(
                    200,
                    {"items": [{"full_name": "a/1"}]},
                    headers={
                        "X-RateLimit-Resource": "search",
                        "X-RateLimit-Remaining": "0",
                        "X-RateLimit-Reset": future_reset,
                    },
                ),
                FakeResp(
                    200,
                    {"id": 1},
                    headers={"X-RateLimit-Resource": "core", "X-RateLimit-Remaining": "4999"},
                ),
            ]
        ),
        sleep=sleeps.append,
        search_interval=0.0,
    )

    list(c.search_repositories("language:python", limit=1))
    body, _ = c.get_json("/repos/a/1/pulls/1")
    assert body == {"id": 1}
    assert sleeps == []  # exhausted search bucket did not block core request


def test_search_code_paginates_paces_and_isolates_rate_limit(tmp_path):
    import time

    future_reset = str(int(time.time()) + 60)
    sleeps = []
    c = GitHubClient(
        ["tok1"],
        tmp_path,
        FakeSession(
            [
                FakeResp(
                    200,
                    {"items": [{"repository": {"full_name": "a/1"}}]},
                    headers={
                        "X-RateLimit-Resource": "code_search",
                        "X-RateLimit-Remaining": "9",
                    },
                    links={"next": {"url": "https://api.github.com/search/code?page=2"}},
                ),
                FakeResp(
                    200,
                    {"items": [{"repository": {"full_name": "a/2"}}]},
                    headers={
                        "X-RateLimit-Resource": "code_search",
                        "X-RateLimit-Remaining": "0",
                        "X-RateLimit-Reset": future_reset,
                    },
                ),
                FakeResp(
                    200,
                    {"full_name": "a/1"},
                    headers={"X-RateLimit-Resource": "core", "X-RateLimit-Remaining": "4999"},
                ),
            ]
        ),
        sleep=sleeps.append,
        code_search_interval=6.0,
    )

    items = list(c.search_code("upload-artifact junit path:.github/workflows", limit=2))
    assert [i["repository"]["full_name"] for i in items] == ["a/1", "a/2"]
    assert len(sleeps) == 1  # paced before page 2
    assert c.get_repo("a", "1") == {"full_name": "a/1"}
    assert len(sleeps) == 1  # exhausted code_search bucket did not block core get_repo


def test_get_repo_returns_none_on_404(tmp_path):
    c, _ = client(tmp_path, [FakeResp(404, {"message": "Not Found"})])
    assert c.get_repo("missing", "repo") is None


def test_list_commit_pulls_returns_list_and_404_empty(tmp_path):
    c, _ = client(
        tmp_path,
        [
            FakeResp(200, [{"number": 12, "base": {"sha": "abc"}}]),
            FakeResp(404, {"message": "Not Found"}),
        ],
    )
    assert c.list_commit_pulls("o", "r", "sha1") == [{"number": 12, "base": {"sha": "abc"}}]
    assert c.list_commit_pulls("o", "r", "sha2") == []


def test_iter_workflow_runs_passes_event_param(tmp_path):
    c, _ = client(tmp_path, [FakeResp(200, {"workflow_runs": [{"id": 1}]})])
    runs = list(c.iter_workflow_runs("o", "r", "2026-10-12", event="push"))
    assert runs == [{"id": 1}]
    assert c._session.requests[0]["params"]["event"] == "push"


def test_list_branch_pulls_passes_head_and_handles_404(tmp_path):
    c, _ = client(
        tmp_path,
        [
            FakeResp(200, [{"number": 55, "head": {"sha": "abc"}}]),
            FakeResp(404, {"message": "Not Found"}),
        ],
    )
    pulls = c.list_branch_pulls("o", "r", "forkuser", "feat")
    assert pulls == [{"number": 55, "head": {"sha": "abc"}}]
    assert c._session.requests[0]["params"]["state"] == "all"
    assert c._session.requests[0]["params"]["head"] == "forkuser:feat"
    assert c.list_branch_pulls("o", "r", "forkuser", "missing") == []
