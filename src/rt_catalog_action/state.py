"""Persistent version store retrieval and strictly immutable version merging."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tarfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from .discovery import MEDIA_TYPE_TO_CANONICAL_EXT, TRANSCODE_EXT_TO_FORMAT
from .models import (
    BuildConfig,
    CatalogState,
    CollectionConfig,
    DiscoveredResource,
    ResourceState,
    VersionRecord,
)

logger = logging.getLogger(__name__)

STATE_FILENAME = "rt-state.json"
RELEASE_ARCHIVE_NAME = "rt-catalog-bundle.tar.gz"


class ImmutabilityError(ValueError):
    """Raised when an existing published version's content differs and allow_overwrite is False."""


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format with Z suffix."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def load_state_file(state_path: Path) -> CatalogState | None:
    """Parse `rt-state.json` if present."""
    if not state_path.is_file():
        return None
    data = json.loads(state_path.read_text(encoding="utf-8"))
    return CatalogState.from_dict(data)


def save_state(state: CatalogState, output_dir: Path) -> Path:
    """Write `rt-state.json` deterministically to `output_dir`."""
    output_dir.mkdir(parents=True, exist_ok=True)
    state_path = output_dir / STATE_FILENAME
    state_path.write_text(
        json.dumps(state.to_dict(), indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return state_path


def _safe_extract_tar(tar_path: Path, dest_dir: Path) -> None:
    """Safely extract a gzipped tar archive preventing path traversal."""
    dest_resolved = dest_dir.resolve()
    with tarfile.open(tar_path, "r:gz") as tf:
        for member in tf.getmembers():
            member_path = (dest_dir / member.name).resolve()
            if not str(member_path).startswith(str(dest_resolved)):
                raise ValueError(f"Unsafe path in release archive: {member.name}")
        tf.extractall(dest_dir)


def _load_from_gh_pages(config: BuildConfig, prev_dir: Path) -> tuple[CatalogState | None, Path | None]:
    """Fetch previous build tree from the remote `gh-pages` branch."""
    remote_proc = subprocess.run(
        ["git", "-C", str(config.source_root), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
    )
    if remote_proc.returncode != 0 or not remote_proc.stdout.strip():
        logger.info("No git origin remote found; starting with empty version store.")
        return None, None

    remote_url = remote_proc.stdout.strip()
    clone_proc = subprocess.run(
        [
            "git",
            "clone",
            "--depth",
            "1",
            "--single-branch",
            "--branch",
            config.gh_pages_branch,
            remote_url,
            str(prev_dir),
        ],
        capture_output=True,
        text=True,
    )
    if clone_proc.returncode != 0:
        logger.info(
            "Branch '%s' not found on origin (first publish); starting fresh.",
            config.gh_pages_branch,
        )
        return None, None

    state = load_state_file(prev_dir / STATE_FILENAME)
    if state is None:
        logger.info("Branch '%s' has no %s; starting fresh.", config.gh_pages_branch, STATE_FILENAME)
        return None, None
    return state, prev_dir


def _load_from_github_release(config: BuildConfig, prev_dir: Path) -> tuple[CatalogState | None, Path | None]:
    """Download and extract previous bundle from a GitHub Release asset."""
    repo_slug = os.environ.get("GITHUB_REPOSITORY", "")
    if not repo_slug or "/" not in repo_slug:
        logger.info("GITHUB_REPOSITORY not set; cannot fetch previous GitHub Release.")
        return None, None

    api_base = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    if config.release_tag == "latest":
        url = f"{api_base}/repos/{repo_slug}/releases/latest"
    else:
        url = f"{api_base}/repos/{repo_slug}/releases/tags/{config.release_tag}"

    headers = {"Accept": "application/vnd.github+json", "User-Agent": "rt-catalog-action"}
    if config.github_token:
        headers["Authorization"] = f"Bearer {config.github_token}"

    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            release_data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            logger.info("No existing GitHub Release found at %s; starting fresh.", url)
            return None, None
        raise

    asset_url = None
    for asset in release_data.get("assets", []):
        if asset.get("name") == RELEASE_ARCHIVE_NAME:
            asset_url = asset.get("url") or asset.get("browser_download_url")
            break
    if not asset_url:
        logger.info("Release has no '%s' asset; starting fresh.", RELEASE_ARCHIVE_NAME)
        return None, None

    tar_path = prev_dir.parent / RELEASE_ARCHIVE_NAME
    dl_headers = {"Accept": "application/octet-stream", "User-Agent": "rt-catalog-action"}
    if config.github_token:
        dl_headers["Authorization"] = f"Bearer {config.github_token}"
    dl_req = urllib.request.Request(asset_url, headers=dl_headers)
    with urllib.request.urlopen(dl_req, timeout=60) as resp:
        tar_path.write_bytes(resp.read())

    prev_dir.mkdir(parents=True, exist_ok=True)
    _safe_extract_tar(tar_path, prev_dir)
    state = load_state_file(prev_dir / STATE_FILENAME)
    if state is None:
        return None, None
    return state, prev_dir


def _load_from_url(config: BuildConfig, prev_dir: Path) -> tuple[CatalogState | None, Path | None]:
    """Fetch previous `rt-state.json` and historical version files from `artifact_base_url`."""
    base_url = config.artifact_base_url.rstrip("/")
    state_url = f"{base_url}/{STATE_FILENAME}"
    req = urllib.request.Request(state_url, headers={"User-Agent": "rt-catalog-action"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            state_bytes = resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            logger.info("No previous %s at %s; starting fresh.", STATE_FILENAME, state_url)
            return None, None
        raise

    prev_dir.mkdir(parents=True, exist_ok=True)
    (prev_dir / STATE_FILENAME).write_bytes(state_bytes)
    state = CatalogState.from_dict(json.loads(state_bytes.decode("utf-8")))

    for res_id, res_state in state.resources.items():
        for ver_rec in res_state.versions:
            for rel_file in ver_rec.files:
                file_url = f"{base_url}/{res_id}/{ver_rec.version}/{rel_file}"
                target_path = prev_dir / res_id / ver_rec.version / rel_file
                target_path.parent.mkdir(parents=True, exist_ok=True)
                file_req = urllib.request.Request(file_url, headers={"User-Agent": "rt-catalog-action"})
                with urllib.request.urlopen(file_req, timeout=30) as f_resp:
                    target_path.write_bytes(f_resp.read())

    return state, prev_dir


def load_previous_store(
    config: BuildConfig,
    temp_dir: Path,
) -> tuple[CatalogState | None, Path | None]:
    """Load previous published state and historical version files according to `previous_version_source`."""
    source = (config.previous_version_source or "none").lower().strip()
    prev_dir = temp_dir / "prev"

    if source == "none":
        return None, None
    if source == "local":
        local_dir = config.previous_version_local_dir
        if local_dir is None or not local_dir.exists():
            return None, None
        state = load_state_file(local_dir / STATE_FILENAME)
        if state is None:
            return None, None
        return state, local_dir
    if source == "gh-pages":
        return _load_from_gh_pages(config, prev_dir)
    if source == "github-release":
        return _load_from_github_release(config, prev_dir)
    if source == "url":
        return _load_from_url(config, prev_dir)

    raise ValueError(
        f"Unsupported previous_version_source '{config.previous_version_source}'. "
        "Expected one of: gh-pages, github-release, url, local, none."
    )


def _resource_formats_map(res: DiscoveredResource) -> dict[str, str]:
    """Build media_type -> canonical filename map for a discovered resource."""
    formats: dict[str, str] = {}
    for mt in res.primary_files:
        ext = MEDIA_TYPE_TO_CANONICAL_EXT[mt]
        formats[mt] = f"{res.id}{ext}"
    for rel_name in res.generated_files:
        ext_no_dot = Path(rel_name).suffix.lower().lstrip(".")
        if ext_no_dot in TRANSCODE_EXT_TO_FORMAT:
            mt, _ = TRANSCODE_EXT_TO_FORMAT[ext_no_dot]
            formats[mt] = rel_name
    return formats


def _write_version_files(res: DiscoveredResource, ver_dir: Path) -> list[str]:
    """Write all staged and transcoded files for a resource version into `ver_dir`."""
    if ver_dir.exists():
        shutil.rmtree(ver_dir)
    ver_dir.mkdir(parents=True, exist_ok=True)

    written: list[str] = []
    for rel_path, src_path in sorted(res.staged_files.items()):
        dest = ver_dir / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_path, dest)
        written.append(rel_path)

    for rel_path, content in sorted(res.generated_files.items()):
        dest = ver_dir / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        if rel_path not in written:
            written.append(rel_path)

    return sorted(written)


def merge_versions(
    config: BuildConfig,
    prev_state: CatalogState | None,
    prev_dir: Path | None,
    collection_cfg: CollectionConfig,
    discovered_resources: list[DiscoveredResource],
    output_dir: Path,
) -> tuple[CatalogState, set[tuple[str, str]]]:
    """Merge historical versions (verbatim) with newly discovered resource versions."""
    output_dir.mkdir(parents=True, exist_ok=True)

    # Copy all historical <res_id>/<ver>/ directories verbatim before merging.
    if prev_state is not None and prev_dir is not None:
        prev_resolved = prev_dir.resolve()
        out_resolved = output_dir.resolve()
        if prev_resolved != out_resolved:
            for res_id, res_state in prev_state.resources.items():
                for ver_rec in res_state.versions:
                    src_ver_dir = prev_dir / res_id / ver_rec.version
                    dst_ver_dir = output_dir / res_id / ver_rec.version
                    if src_ver_dir.is_dir():
                        if dst_ver_dir.exists():
                            shutil.rmtree(dst_ver_dir)
                        dst_ver_dir.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copytree(src_ver_dir, dst_ver_dir)

    now_iso = utc_now_iso()
    merged_resources: dict[str, ResourceState] = {}

    if prev_state is not None:
        for res_id, res_state in prev_state.resources.items():
            merged_resources[res_id] = ResourceState.from_dict(res_state.to_dict())

    newly_written: set[tuple[str, str]] = set()

    for res in discovered_resources:
        formats = _resource_formats_map(res)
        existing_res = merged_resources.get(res.id)

        if existing_res is None:
            ver_dir = output_dir / res.id / res.version
            written_files = _write_version_files(res, ver_dir)
            ver_rec = VersionRecord(
                version=res.version,
                issued=now_iso,
                predecessor=None,
                content_hash=res.content_hash,
                formats=formats,
                files=written_files,
                profiles=list(res.profiles),
                describedby=res.describedby,
                release_doi=res.release_doi,
                title=res.title,
                description=res.description,
                license=res.license,
                creators=list(res.creators),
                publishers=list(res.publishers),
                resource_type=res.resource_type,
                status=res.status,
            )
            merged_resources[res.id] = ResourceState(
                id=res.id,
                latest_version=res.version,
                status=res.status,
                default_format=res.default_format,
                versions=[ver_rec],
            )
            newly_written.add((res.id, res.version))
            continue

        existing_ver = existing_res.get_version(res.version)
        if existing_ver is not None:
            if existing_ver.content_hash == res.content_hash:
                logger.info(
                    "Resource '%s' version '%s' unchanged (hash %s); preserving immutable release.",
                    res.id,
                    res.version,
                    res.content_hash[:12],
                )
                # Keep historical files & timestamps completely untouched,
                # though series-level status/default_format may reflect current config.
                existing_res.status = res.status
                existing_res.default_format = res.default_format
                continue

            if not config.allow_overwrite:
                raise ImmutabilityError(
                    f"Resource '{res.id}' version '{res.version}' already exists with a different "
                    f"content hash ({existing_ver.content_hash[:12]} != {res.content_hash[:12]}). "
                    "Bump the version or set allow_overwrite=true to replace it."
                )

            ver_dir = output_dir / res.id / res.version
            written_files = _write_version_files(res, ver_dir)
            existing_ver.issued = now_iso
            existing_ver.content_hash = res.content_hash
            existing_ver.formats = formats
            existing_ver.files = written_files
            existing_ver.profiles = list(res.profiles)
            existing_ver.describedby = res.describedby
            existing_ver.release_doi = res.release_doi
            existing_ver.title = res.title
            existing_ver.description = res.description
            existing_ver.license = res.license
            existing_ver.creators = list(res.creators)
            existing_ver.publishers = list(res.publishers)
            existing_ver.resource_type = res.resource_type
            existing_ver.status = res.status
            existing_res.status = res.status
            existing_res.default_format = res.default_format
            newly_written.add((res.id, res.version))
            continue

        # Brand new version for an existing resource
        ver_dir = output_dir / res.id / res.version
        written_files = _write_version_files(res, ver_dir)
        predecessor = existing_res.latest_version if existing_res.latest_version else None
        ver_rec = VersionRecord(
            version=res.version,
            issued=now_iso,
            predecessor=predecessor,
            content_hash=res.content_hash,
            formats=formats,
            files=written_files,
            profiles=list(res.profiles),
            describedby=res.describedby,
            release_doi=res.release_doi,
            title=res.title,
            description=res.description,
            license=res.license,
            creators=list(res.creators),
            publishers=list(res.publishers),
            resource_type=res.resource_type,
            status=res.status,
        )
        existing_res.versions.append(ver_rec)
        existing_res.latest_version = res.version
        existing_res.status = res.status
        existing_res.default_format = res.default_format
        newly_written.add((res.id, res.version))

    state = CatalogState(
        w3id_prefix=config.w3id_prefix.strip("/"),
        pid_base_url=config.pid_base_url.rstrip("/"),
        artifact_base_url=config.artifact_base_url.rstrip("/"),
        title=collection_cfg.title,
        description=collection_cfg.description,
        updated_at=now_iso,
        resources=merged_resources,
    )
    return state, newly_written
