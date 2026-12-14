"""Tests for cross-repo w3id.org nginx configuration publishing."""

from __future__ import annotations

import base64
from typing import Any

from rt_catalog_action.models import BuildConfig, CatalogState, ResourceState, VersionRecord
from rt_catalog_action.w3id_publish import publish_w3id_nginx_conf


class FakeGitHubClient:
    """In-memory mock of GitHub REST API v3 endpoints."""

    def __init__(self, repo_exists: bool = True) -> None:
        self.repo_exists = repo_exists
        self.files: dict[tuple[str, str], dict[str, str]] = {}
        self.branches: dict[str, str] = {"main": "sha-main"}
        self.prs: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str]] = []

    def request_json(self, method: str, path: str, payload: dict[str, Any] | None = None):
        self.calls.append((method, path))
        if path == "/repos/my-org/w3id.org":
            if not self.repo_exists:
                return 404, {"message": "Not Found"}
            return 200, {"default_branch": "main"}

        if path.startswith("/repos/my-org/w3id.org/contents/"):
            rest, _, query = path.partition("?")
            file_path = rest.split("/contents/", 1)[1]
            ref = query.split("ref=", 1)[1] if "ref=" in query else "main"
            if method == "GET":
                entry = self.files.get((ref, file_path))
                if not entry:
                    return 404, {"message": "Not Found"}
                return 200, entry
            if method == "PUT":
                branch = payload["branch"]
                self.files[(branch, file_path)] = {
                    "content": payload["content"],
                    "sha": f"sha-{branch}-{len(self.calls)}",
                }
                return 200, {"content": {"path": file_path}}

        if path.startswith("/repos/my-org/w3id.org/git/ref/heads/"):
            branch = path.rsplit("/heads/", 1)[1]
            if branch not in self.branches:
                return 404, {"message": "Not Found"}
            return 200, {"object": {"sha": self.branches[branch]}}

        if path == "/repos/my-org/w3id.org/git/refs" and method == "POST":
            branch = payload["ref"].replace("refs/heads/", "")
            self.branches[branch] = payload["sha"]
            return 201, {"ref": payload["ref"]}

        if path.startswith("/repos/my-org/w3id.org/pulls"):
            if method == "GET":
                return 200, [p for p in self.prs if p["state"] == "open"]
            if method == "POST":
                pr = {
                    "number": len(self.prs) + 1,
                    "state": "open",
                    "html_url": f"https://github.com/my-org/w3id.org/pull/{len(self.prs) + 1}",
                    "title": payload["title"],
                    "body": payload["body"],
                }
                self.prs.append(pr)
                return 201, pr
            if method == "PATCH":
                pr_num = int(path.rsplit("/", 1)[1])
                pr = self.prs[pr_num - 1]
                pr["title"] = payload["title"]
                pr["body"] = payload["body"]
                return 200, pr

        raise AssertionError(f"Unhandled request: {method} {path}")


def _state() -> CatalogState:
    return CatalogState(
        w3id_prefix="my-org/marine",
        pid_base_url="https://w3id.org",
        artifact_base_url="https://my-org.github.io/vocab-repo",
        resources={
            "marine-onto": ResourceState(
                id="marine-onto",
                latest_version="1.0.0",
                versions=[
                    VersionRecord(
                        version="1.0.0",
                        issued="2026-01-01T00:00:00Z",
                        predecessor=None,
                        content_hash="aaa",
                        formats={"text/turtle": "marine-onto.ttl"},
                        files=["marine-onto.ttl"],
                    )
                ],
            )
        },
    )


def _cfg(**kwargs) -> BuildConfig:
    defaults = dict(
        w3id_prefix="my-org/marine",
        artifact_base_url="https://my-org.github.io/vocab-repo",
        repo_name="my-org/vocab-repo",
        w3id_repo_token="secret-token",
        w3id_update_mode="pr",
    )
    defaults.update(kwargs)
    return BuildConfig(**defaults)


def test_artifact_only_and_missing_repo_fallback() -> None:
    res = publish_w3id_nginx_conf(_cfg(w3id_update_mode="artifact-only"), "loc", _state())
    assert res["status"] == "artifact-only"

    res_no_tok = publish_w3id_nginx_conf(_cfg(w3id_repo_token=""), "loc", _state())
    assert res_no_tok["status"] == "artifact-only"

    res_404 = publish_w3id_nginx_conf(_cfg(), "loc", _state(), client=FakeGitHubClient(repo_exists=False))
    assert res_404["status"] == "artifact-only"


def test_pr_created_updated_and_unchanged() -> None:
    client = FakeGitHubClient()
    state = _state()

    res1 = publish_w3id_nginx_conf(_cfg(), "location = /x/ {}", state, client=client)
    assert res1["status"] == "pr-created"
    assert res1["pr_url"] == "https://github.com/my-org/w3id.org/pull/1"

    # Second update while PR is still open -> pr-updated
    res2 = publish_w3id_nginx_conf(_cfg(), "location = /x/ { return 303 /y; }", state, client=client)
    assert res2["status"] == "pr-updated"
    assert res2["pr_url"] == "https://github.com/my-org/w3id.org/pull/1"

    # When main already matches conf_text -> unchanged
    encoded = base64.b64encode(b"location = /x/ {}\n").decode("ascii")
    client.files[("main", "conf.d/repos/my-org-vocab-repo.conf")] = {
        "content": encoded,
        "sha": "sha-main-1",
    }
    res3 = publish_w3id_nginx_conf(_cfg(), "location = /x/ {}", state, client=client)
    assert res3["status"] == "unchanged"


def test_direct_push_mode() -> None:
    client = FakeGitHubClient()
    res = publish_w3id_nginx_conf(_cfg(w3id_update_mode="push"), "location = /x/ {}", _state(), client=client)
    assert res["status"] == "pushed"
    assert ("main", "conf.d/repos/my-org-vocab-repo.conf") in client.files
