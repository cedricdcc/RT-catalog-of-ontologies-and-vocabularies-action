"""Cross-repository GitHub publisher for `w3id.org` nginx configuration snippets."""

from __future__ import annotations

import base64
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .models import BuildConfig, CatalogState

logger = logging.getLogger(__name__)


class GitHubApiError(RuntimeError):
    """Raised when a GitHub REST API request fails unexpectedly."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"GitHub API HTTP {status}: {message}")
        self.status = status
        self.message = message


class GitHubApiClient:
    """Minimal GitHub REST API v3 client using stdlib urllib."""

    def __init__(self, token: str, api_base: str | None = None) -> None:
        self.token = token
        self.api_base = (api_base or os.environ.get("GITHUB_API_URL") or "https://api.github.com").rstrip("/")

    def request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        url = path if path.startswith("http") else f"{self.api_base}{path}"
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "rt-catalog-action",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code == 404:
                return 404, {"message": body}
            raise GitHubApiError(exc.code, body) from exc


def derive_repo_slug(config: BuildConfig) -> str:
    """Compute `<org>-<repo>` filename slug for the nginx include file."""
    if config.repo_name and "/" in config.repo_name:
        return config.repo_name.strip("/").replace("/", "-")
    if config.repo_name:
        return config.repo_name.strip("/")
    return config.w3id_prefix.strip("/").replace("/", "-")


def _resolve_w3id_owner(config: BuildConfig) -> str:
    if config.w3id_repo_owner:
        return config.w3id_repo_owner.strip()
    if config.repo_name and "/" in config.repo_name:
        return config.repo_name.split("/", 1)[0].strip()
    return ""


def _build_pr_body(state: CatalogState, target_path: str) -> str:
    lines = [
        "Automated update of Radical Transparency nginx configuration.",
        "",
        f"- **PID Namespace:** `{state.pid_root}/`",
        f"- **Artifact Upstream:** `{state.artifact_root}/`",
        f"- **Nginx Config Path:** `{target_path}`",
        "",
        "| Resource | Latest Version | Versions | Profiles |",
        "| --- | --- | --- | --- |",
    ]
    for res_id in sorted(state.resources.keys()):
        res = state.resources[res_id]
        latest = res.latest_record()
        versions_str = ", ".join(v.version for v in res.versions)
        profiles_str = ", ".join(latest.profiles) if latest and latest.profiles else "-"
        lines.append(f"| `{res.id}` | `{res.latest_version}` | {versions_str} | {profiles_str} |")
    return "\n".join(lines) + "\n"


def _decode_github_content(file_obj: dict[str, Any]) -> str:
    encoded = str(file_obj.get("content", "")).replace("\n", "")
    return base64.b64decode(encoded).decode("utf-8")


def publish_w3id_nginx_conf(
    config: BuildConfig,
    conf_text: str,
    state: CatalogState,
    client: GitHubApiClient | None = None,
) -> dict[str, str]:
    """Publish generated nginx config to the org's `w3id.org` repository or fall back to artifact-only."""
    slug = derive_repo_slug(config)
    conf_dir = config.nginx_conf_dir.strip("/")
    target_path = f"{conf_dir}/{slug}.conf" if conf_dir else f"{slug}.conf"

    mode = (config.w3id_update_mode or "pr").lower().strip()
    if mode not in {"pr", "push", "artifact-only"}:
        raise ValueError(f"Unsupported w3id_update_mode '{config.w3id_update_mode}'.")

    if mode == "artifact-only" or not config.w3id_repo_token:
        if mode != "artifact-only" and not config.w3id_repo_token:
            logger.info("No w3id_repo_token provided; falling back to artifact-only mode.")
        return {"status": "artifact-only", "pr_url": "", "conf_path": target_path}

    owner = _resolve_w3id_owner(config)
    if not owner:
        logger.warning("Could not determine w3id_repo_owner; falling back to artifact-only mode.")
        return {"status": "artifact-only", "pr_url": "", "conf_path": target_path}

    api = client or GitHubApiClient(token=config.w3id_repo_token)
    repo_path = f"/repos/{owner}/{config.w3id_repo_name}"

    status, repo_info = api.request_json("GET", repo_path)
    if status == 404:
        logger.warning(
            "Target repository %s/%s not found; falling back to artifact-only mode.",
            owner,
            config.w3id_repo_name,
        )
        return {"status": "artifact-only", "pr_url": "", "conf_path": target_path}

    default_branch = repo_info.get("default_branch", "main")
    normalized_conf = conf_text.rstrip() + "\n"
    encoded_b64 = base64.b64encode(normalized_conf.encode("utf-8")).decode("ascii")

    # Compare against existing file on default branch
    existing_status, existing_file = api.request_json(
        "GET",
        f"{repo_path}/contents/{target_path}?ref={urllib.parse.quote(default_branch)}",
    )
    existing_sha: str | None = None
    if existing_status == 200:
        existing_sha = existing_file.get("sha")
        if _decode_github_content(existing_file) == normalized_conf:
            logger.info("Nginx config '%s' is already up to date on '%s'.", target_path, default_branch)
            return {"status": "unchanged", "pr_url": "", "conf_path": target_path}

    commit_msg = f"chore(rt-catalog): update nginx config for {config.w3id_prefix}"

    if mode == "push":
        put_payload: dict[str, Any] = {
            "message": commit_msg,
            "content": encoded_b64,
            "branch": default_branch,
        }
        if existing_sha:
            put_payload["sha"] = existing_sha
        api.request_json("PUT", f"{repo_path}/contents/{target_path}", put_payload)
        return {"status": "pushed", "pr_url": "", "conf_path": target_path}

    # PR mode: create or update branch `rt-catalog/<slug>`
    pr_branch = f"rt-catalog/{slug}"
    _, base_ref = api.request_json(
        "GET", f"{repo_path}/git/ref/heads/{urllib.parse.quote(default_branch)}"
    )
    base_sha = base_ref["object"]["sha"]

    branch_status, _ = api.request_json(
        "GET", f"{repo_path}/git/ref/heads/{urllib.parse.quote(pr_branch)}"
    )
    if branch_status == 404:
        api.request_json(
            "POST",
            f"{repo_path}/git/refs",
            {"ref": f"refs/heads/{pr_branch}", "sha": base_sha},
        )

    branch_file_status, branch_file = api.request_json(
        "GET",
        f"{repo_path}/contents/{target_path}?ref={urllib.parse.quote(pr_branch)}",
    )
    branch_file_sha = branch_file.get("sha") if branch_file_status == 200 else None
    needs_commit = True
    if branch_file_status == 200 and _decode_github_content(branch_file) == normalized_conf:
        needs_commit = False

    if needs_commit:
        put_payload = {
            "message": commit_msg,
            "content": encoded_b64,
            "branch": pr_branch,
        }
        if branch_file_sha:
            put_payload["sha"] = branch_file_sha
        api.request_json("PUT", f"{repo_path}/contents/{target_path}", put_payload)

    # Check if an open PR already exists for this branch
    head_query = urllib.parse.quote(f"{owner}:{pr_branch}")
    base_query = urllib.parse.quote(default_branch)
    _, open_prs = api.request_json(
        "GET", f"{repo_path}/pulls?state=open&head={head_query}&base={base_query}"
    )

    pr_title = f"Update RT nginx config for {config.w3id_prefix}"
    pr_body = _build_pr_body(state, target_path)

    if isinstance(open_prs, list) and open_prs:
        pr = open_prs[0]
        pr_number = pr["number"]
        _, updated_pr = api.request_json(
            "PATCH",
            f"{repo_path}/pulls/{pr_number}",
            {"title": pr_title, "body": pr_body},
        )
        return {
            "status": "pr-updated",
            "pr_url": updated_pr.get("html_url", pr.get("html_url", "")),
            "conf_path": target_path,
        }

    _, created_pr = api.request_json(
        "POST",
        f"{repo_path}/pulls",
        {
            "title": pr_title,
            "head": pr_branch,
            "base": default_branch,
            "body": pr_body,
        },
    )
    return {
        "status": "pr-created",
        "pr_url": created_pr.get("html_url", ""),
        "conf_path": target_path,
    }
