"""Command-line interface and orchestrator for the RT Catalog GitHub Action."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Sequence

from .dcat import generate_dcat_catalog
from .discovery import discover_resources
from .linksets import generate_all_linksets
from .models import BuildConfig, CatalogState
from .nginx_gen import render_nginx_conf, validate_nginx_conf, write_nginx_conf
from .publisher import publish_release_archive, publish_to_gh_pages
from .sitemaps import generate_sitemap
from .state import load_previous_store, merge_versions, save_state
from .w3id_publish import derive_repo_slug, publish_w3id_nginx_conf

logger = logging.getLogger("rt_catalog_action")


def _parse_bool(value: str | bool | None, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def parse_args(argv: Sequence[str] | None = None) -> BuildConfig:
    """Parse CLI arguments with environment fallbacks matching `action.yml` inputs."""
    parser = argparse.ArgumentParser(
        prog="rt-catalog-action",
        description="Build Radical Transparency linksets, DCAT v3 catalog, sitemaps, and w3id.org nginx config.",
    )
    parser.add_argument("--w3id-prefix", default=_env_str("INPUT_W3ID_PREFIX"))
    parser.add_argument("--artifact-base-url", default=_env_str("INPUT_ARTIFACT_BASE_URL"))
    parser.add_argument("--pid-base-url", default=_env_str("INPUT_PID_BASE_URL", "https://w3id.org"))
    parser.add_argument("--manifest-path", default=_env_str("INPUT_MANIFEST_PATH", ".rt-manifest.yaml"))
    parser.add_argument("--source-root", default=_env_str("INPUT_SOURCE_ROOT", "."))
    parser.add_argument(
        "--auto-transcode",
        default=_env_str("INPUT_AUTO_TRANSCODE", "false"),
        help="Auto-generate missing RDF serializations (true/false).",
    )
    parser.add_argument(
        "--transcode-formats",
        default=_env_str("INPUT_TRANSCODE_FORMATS", "ttl,jsonld,rdf"),
        help="Comma-separated extensions to generate when auto-transcode is true.",
    )
    parser.add_argument("--linkset-formats", default=_env_str("INPUT_LINKSET_FORMATS", "json"))
    parser.add_argument(
        "--publish-api-catalog",
        default=_env_str("INPUT_PUBLISH_API_CATALOG", "true"),
    )
    parser.add_argument(
        "--previous-version-source",
        default=_env_str("INPUT_PREVIOUS_VERSION_SOURCE", "gh-pages"),
    )
    parser.add_argument(
        "--previous-version-local-dir",
        default=_env_str("INPUT_PREVIOUS_VERSION_LOCAL_DIR", ""),
    )
    parser.add_argument("--allow-overwrite", default=_env_str("INPUT_ALLOW_OVERWRITE", "false"))
    parser.add_argument("--output-dir", default=_env_str("INPUT_OUTPUT_DIR", "dist"))
    parser.add_argument("--nginx-conf-dir", default=_env_str("INPUT_NGINX_CONF_DIR", "conf.d/repos"))
    parser.add_argument(
        "--nginx-resolver",
        default=_env_str("INPUT_NGINX_RESOLVER", "1.1.1.1 8.8.8.8 valid=300s"),
    )
    parser.add_argument("--validate-nginx", default=_env_str("INPUT_VALIDATE_NGINX", "true"))
    parser.add_argument("--w3id-repo-owner", default=_env_str("INPUT_W3ID_REPO_OWNER", ""))
    parser.add_argument("--w3id-repo-name", default=_env_str("INPUT_W3ID_REPO_NAME", "w3id.org"))
    parser.add_argument("--w3id-repo-token", default=_env_str("INPUT_W3ID_REPO_TOKEN", ""))
    parser.add_argument("--w3id-update-mode", default=_env_str("INPUT_W3ID_UPDATE_MODE", "pr"))
    parser.add_argument("--repo-name", default=_env_str("GITHUB_REPOSITORY", ""))
    parser.add_argument("--publish-gh-pages", default=_env_str("INPUT_PUBLISH_GH_PAGES", "false"))
    parser.add_argument("--gh-pages-branch", default=_env_str("INPUT_GH_PAGES_BRANCH", "gh-pages"))
    parser.add_argument(
        "--publish-release-archive",
        default=_env_str("INPUT_PUBLISH_RELEASE_ARCHIVE", "false"),
    )
    parser.add_argument("--release-tag", default=_env_str("INPUT_RELEASE_TAG", "rt-catalog-latest"))
    parser.add_argument(
        "--github-token",
        default=_env_str("INPUT_GITHUB_TOKEN") or _env_str("GITHUB_TOKEN", ""),
    )
    parser.add_argument("--git-tag", default=_env_str("INPUT_GIT_TAG") or _env_str("GITHUB_REF_NAME", ""))

    ns = parser.parse_args(argv)
    if not ns.w3id_prefix:
        parser.error("--w3id-prefix (or INPUT_W3ID_PREFIX) is required.")
    if not ns.artifact_base_url:
        parser.error("--artifact-base-url (or INPUT_ARTIFACT_BASE_URL) is required.")

    transcode_formats = [f.strip().lstrip(".") for f in ns.transcode_formats.split(",") if f.strip()]
    manifest_path = Path(ns.manifest_path) if ns.manifest_path else None
    prev_local = Path(ns.previous_version_local_dir) if ns.previous_version_local_dir else None

    return BuildConfig(
        w3id_prefix=ns.w3id_prefix,
        artifact_base_url=ns.artifact_base_url,
        pid_base_url=ns.pid_base_url,
        manifest_path=manifest_path,
        source_root=Path(ns.source_root),
        auto_transcode=_parse_bool(ns.auto_transcode, False),
        transcode_formats=transcode_formats,
        linkset_formats=ns.linkset_formats,
        publish_api_catalog=_parse_bool(ns.publish_api_catalog, True),
        previous_version_source=ns.previous_version_source,
        previous_version_local_dir=prev_local,
        allow_overwrite=_parse_bool(ns.allow_overwrite, False),
        output_dir=Path(ns.output_dir),
        nginx_conf_dir=ns.nginx_conf_dir,
        nginx_resolver=ns.nginx_resolver,
        validate_nginx=_parse_bool(ns.validate_nginx, True),
        w3id_repo_owner=ns.w3id_repo_owner,
        w3id_repo_name=ns.w3id_repo_name,
        w3id_repo_token=ns.w3id_repo_token,
        w3id_update_mode=ns.w3id_update_mode,
        repo_name=ns.repo_name,
        publish_gh_pages=_parse_bool(ns.publish_gh_pages, False),
        gh_pages_branch=ns.gh_pages_branch,
        publish_release_archive=_parse_bool(ns.publish_release_archive, False),
        release_tag=ns.release_tag,
        github_token=ns.github_token,
        git_tag=ns.git_tag,
    )


def _write_github_output(outputs: dict[str, str]) -> None:
    out_file = os.environ.get("GITHUB_OUTPUT")
    if not out_file:
        return
    with Path(out_file).open("a", encoding="utf-8") as fh:
        for key, value in outputs.items():
            fh.write(f"{key}={value}\n")


def _write_step_summary(
    state: CatalogState,
    nginx_conf_path: Path,
    nginx_validation_msg: str,
    w3id_result: dict[str, str],
) -> None:
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_file:
        return
    lines = [
        "## Radical Transparency Catalog Build Summary",
        "",
        f"- **PID Namespace:** `{state.pid_root}/`",
        f"- **Artifact Base URL:** `{state.artifact_root}/`",
        f"- **Generated Nginx Config:** `{nginx_conf_path}`",
        f"- **Nginx Validation:** {nginx_validation_msg}",
        f"- **w3id.org Update Status:** `{w3id_result['status']}`"
        + (f" ({w3id_result['pr_url']})" if w3id_result.get("pr_url") else ""),
        "",
        "| Resource | Latest Version | Total Versions | Formats |",
        "| --- | --- | --- | --- |",
    ]
    for res_id in sorted(state.resources.keys()):
        res = state.resources[res_id]
        latest = res.latest_record()
        fmts = ", ".join(sorted(latest.formats.values())) if latest else "-"
        lines.append(
            f"| `{res.id}` | `{res.latest_version}` | {len(res.versions)} | {fmts} |"
        )
    with Path(summary_file).open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def run_pipeline(config: BuildConfig) -> dict[str, str]:
    """Execute the full RT catalog build, validation, and publishing pipeline."""
    collection_cfg, discovered = discover_resources(config)
    publish_api_catalog = collection_cfg.publish_api_catalog and config.publish_api_catalog
    config.publish_api_catalog = publish_api_catalog

    output_dir = config.output_dir
    with tempfile.TemporaryDirectory(prefix="rt-catalog-prev-") as tmp:
        prev_state, prev_dir = load_previous_store(config, Path(tmp))
        state, newly_written = merge_versions(
            config=config,
            prev_state=prev_state,
            prev_dir=prev_dir,
            collection_cfg=collection_cfg,
            discovered_resources=discovered,
            output_dir=output_dir,
        )

    generate_all_linksets(
        state=state,
        output_dir=output_dir,
        newly_written=newly_written,
        linkset_formats=config.linkset_formats,
        publish_api_catalog=publish_api_catalog,
    )
    generate_dcat_catalog(
        state=state,
        output_dir=output_dir,
        publish_api_catalog=publish_api_catalog,
    )
    generate_sitemap(
        state=state,
        output_dir=output_dir,
        publish_api_catalog=publish_api_catalog,
    )
    # Ensure GitHub Pages serves `.well-known/api-catalog` without Jekyll filtering dotfiles
    (output_dir / ".nojekyll").write_text("", encoding="utf-8")

    save_state(state, output_dir)

    nginx_conf_text = render_nginx_conf(state, config)
    repo_slug = derive_repo_slug(config)
    nginx_conf_path = write_nginx_conf(nginx_conf_text, output_dir, f"{repo_slug}.conf")

    nginx_validation_msg = "disabled"
    if config.validate_nginx:
        validated, msg = validate_nginx_conf(nginx_conf_text)
        nginx_validation_msg = "passed" if validated else msg

    w3id_result = publish_w3id_nginx_conf(config, nginx_conf_text, state)

    if config.publish_gh_pages:
        publish_to_gh_pages(
            output_dir=output_dir,
            branch=config.gh_pages_branch,
            source_root=config.source_root,
            token=config.github_token,
        )

    if config.publish_release_archive:
        publish_release_archive(
            output_dir=output_dir,
            release_tag=config.release_tag,
            repo_slug=config.repo_name,
            token=config.github_token,
        )

    resources_summary = {
        res_id: {
            "latest_version": res.latest_version,
            "versions": [v.version for v in res.versions],
        }
        for res_id, res in sorted(state.resources.items())
    }
    outputs = {
        "dist_dir": str(output_dir),
        "nginx_conf_path": str(nginx_conf_path),
        "w3id_status": w3id_result["status"],
        "w3id_pr_url": w3id_result.get("pr_url", ""),
        "resources_json": json.dumps(resources_summary),
    }
    _write_github_output(outputs)
    _write_step_summary(state, nginx_conf_path, nginx_validation_msg, w3id_result)
    return outputs


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s [%(name)s] %(message)s",
    )
    try:
        config = parse_args(argv)
        outputs = run_pipeline(config)
        logger.info("RT Catalog build succeeded: %s", json.dumps(outputs))
        return 0
    except Exception as exc:
        logger.error("RT Catalog build failed: %s", exc)
        return 1
