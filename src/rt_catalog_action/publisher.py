"""Optional source-repository publishers for `gh-pages` branch and GitHub Release archives."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from .state import RELEASE_ARCHIVE_NAME
from .w3id_publish import GitHubApiClient

logger = logging.getLogger(__name__)


def _run_git(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed:\n{proc.stderr.strip()}")
    return proc


def publish_to_gh_pages(
    output_dir: Path,
    branch: str,
    source_root: Path,
    token: str = "",
) -> None:
    """Commit and push `output_dir` contents to the `gh-pages` branch."""
    remote_url = _run_git(["remote", "get-url", "origin"], cwd=source_root).stdout.strip()
    if token and remote_url.startswith("https://") and "@" not in remote_url:
        remote_url = remote_url.replace("https://", f"https://x-access-token:{token}@", 1)

    with tempfile.TemporaryDirectory(prefix="rt-gh-pages-") as tmp:
        work_dir = Path(tmp) / "pages"
        clone_proc = subprocess.run(
            ["git", "clone", "--depth", "1", "--single-branch", "--branch", branch, remote_url, str(work_dir)],
            capture_output=True,
            text=True,
        )
        if clone_proc.returncode != 0:
            work_dir.mkdir(parents=True, exist_ok=True)
            _run_git(["init"], cwd=work_dir)
            _run_git(["checkout", "--orphan", branch], cwd=work_dir)
            _run_git(["remote", "add", "origin", remote_url], cwd=work_dir)
        else:
            # Clear tracked content before copying the fresh merged tree
            for child in list(work_dir.iterdir()):
                if child.name == ".git":
                    continue
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()

        for item in output_dir.iterdir():
            dest = work_dir / item.name
            if item.is_dir():
                shutil.copytree(item, dest)
            else:
                shutil.copyfile(item, dest)

        _run_git(["config", "user.name", "rt-catalog-action[bot]"], cwd=work_dir)
        _run_git(["config", "user.email", "rt-catalog-action[bot]@users.noreply.github.com"], cwd=work_dir)
        _run_git(["add", "-A"], cwd=work_dir)

        diff_proc = subprocess.run(
            ["git", "diff", "--cached", "--quiet"],
            cwd=str(work_dir),
            capture_output=True,
        )
        if diff_proc.returncode == 0:
            logger.info("No changes to commit on branch '%s'.", branch)
            return

        _run_git(["commit", "-m", "chore(rt-catalog): publish versioned ontology catalog"], cwd=work_dir)
        _run_git(["push", "-u", "origin", branch], cwd=work_dir)


def publish_release_archive(
    output_dir: Path,
    release_tag: str,
    repo_slug: str,
    token: str,
    api_base: str | None = None,
) -> str:
    """Package `output_dir` as `rt-catalog-bundle.tar.gz` and upload to a GitHub Release."""
    if not repo_slug or "/" not in repo_slug:
        raise ValueError("repo_slug ('owner/repo') is required to publish a release archive.")
    if not token:
        raise ValueError("github_token is required to publish a release archive.")

    api = GitHubApiClient(token=token, api_base=api_base)
    repo_path = f"/repos/{repo_slug}"

    status, release = api.request_json("GET", f"{repo_path}/releases/tags/{release_tag}")
    if status == 404:
        _, release = api.request_json(
            "POST",
            f"{repo_path}/releases",
            {
                "tag_name": release_tag,
                "name": f"RT Catalog Snapshot ({release_tag})",
                "body": "Automated persistent archive of versioned ontologies, linksets, and DCAT catalog.",
                "draft": False,
                "prerelease": False,
            },
        )

    # Remove previous asset of the same name if present
    for asset in release.get("assets", []):
        if asset.get("name") == RELEASE_ARCHIVE_NAME:
            api.request_json("DELETE", f"{repo_path}/releases/assets/{asset['id']}")

    upload_url_tmpl = str(release["upload_url"]).split("{", 1)[0]
    upload_url = f"{upload_url_tmpl}?name={RELEASE_ARCHIVE_NAME}"

    with tempfile.TemporaryDirectory(prefix="rt-release-tar-") as tmp:
        tar_path = Path(tmp) / RELEASE_ARCHIVE_NAME
        with tarfile.open(tar_path, "w:gz") as tf:
            for item in sorted(output_dir.rglob("*")):
                arcname = item.relative_to(output_dir).as_posix()
                tf.add(item, arcname=arcname)

        tar_bytes = tar_path.read_bytes()
        req = urllib.request.Request(
            upload_url,
            data=tar_bytes,
            method="POST",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/gzip",
                "User-Agent": "rt-catalog-action",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                uploaded = json.loads(resp.read().decode("utf-8"))
                return str(uploaded.get("browser_download_url", release.get("html_url", "")))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Failed uploading release asset ({exc.code}): {body}") from exc
