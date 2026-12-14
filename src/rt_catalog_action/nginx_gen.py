"""Hybrid nginx configuration generator and `nginx -t` syntax validator."""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from jinja2 import Environment, PackageLoader

from .models import BuildConfig, CatalogState

logger = logging.getLogger(__name__)

VERSION_TYPED_EXTENSIONS: list[dict[str, str]] = [
    {"ext_regex": "ttl", "content_type": "text/turtle; charset=utf-8"},
    {"ext_regex": "jsonld", "content_type": "application/ld+json; charset=utf-8"},
    {"ext_regex": "(?:rdf|owl)", "content_type": "application/rdf+xml; charset=utf-8"},
    {"ext_regex": "nt", "content_type": "application/n-triples; charset=utf-8"},
    {"ext_regex": "html?", "content_type": "text/html; charset=utf-8"},
]


def _root_static_files(pid_root: str, publish_api_catalog: bool) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = [
        {"path": "collection.linkset.json", "content_type": "application/linkset+json", "self_uri": f"{pid_root}/"},
        {"path": "collection.linkset", "content_type": "application/linkset", "self_uri": f"{pid_root}/"},
        {"path": "catalog.linkset.json", "content_type": "application/linkset+json", "self_uri": f"{pid_root}/catalog"},
        {"path": "catalog.linkset", "content_type": "application/linkset", "self_uri": f"{pid_root}/catalog"},
        {"path": "catalog.ttl", "content_type": "text/turtle; charset=utf-8", "self_uri": f"{pid_root}/catalog"},
        {"path": "catalog.jsonld", "content_type": "application/ld+json; charset=utf-8", "self_uri": f"{pid_root}/catalog"},
        {"path": "catalog.rdf", "content_type": "application/rdf+xml; charset=utf-8", "self_uri": f"{pid_root}/catalog"},
        {"path": "catalog.html", "content_type": "text/html; charset=utf-8", "self_uri": f"{pid_root}/catalog"},
        {"path": "index.html", "content_type": "text/html; charset=utf-8", "self_uri": f"{pid_root}/"},
        {"path": "sitemap.xml", "content_type": "application/xml; charset=utf-8", "self_uri": f"{pid_root}/"},
        {"path": "rt-state.json", "content_type": "application/json; charset=utf-8", "self_uri": f"{pid_root}/"},
    ]
    if publish_api_catalog:
        files.append(
            {
                "path": ".well-known/api-catalog",
                "content_type": "application/linkset+json",
                "self_uri": f"{pid_root}/.well-known/api-catalog",
            }
        )
    return files


def render_nginx_conf(state: CatalogState, config: BuildConfig) -> str:
    """Render the isolated per-repo nginx configuration snippet."""
    env = Environment(
        loader=PackageLoader("rt_catalog_action", "templates"),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    template = env.get_template("repo_nginx.conf.j2")

    prefix = state.w3id_prefix.strip("/")
    pid_root = state.pid_root
    artifact_root = state.artifact_root

    resources_ctx: list[dict[str, Any]] = []
    for res_id in sorted(state.resources.keys()):
        res = state.resources[res_id]
        versions = [v.version for v in res.versions]
        ver_regex = "|".join(re.escape(v) for v in versions)
        latest = res.latest_record()
        profiles = list(latest.profiles) if latest else []
        resources_ctx.append(
            {
                "id": res.id,
                "id_regex": re.escape(res.id),
                "latest_version": res.latest_version,
                "versions": versions,
                "ver_regex": ver_regex,
                "profiles": profiles,
            }
        )

    return template.render(
        prefix=prefix,
        pid_root=pid_root,
        artifact_root=artifact_root,
        publish_api_catalog=config.publish_api_catalog,
        nginx_resolver=config.nginx_resolver.strip(),
        root_static_files=_root_static_files(pid_root, config.publish_api_catalog),
        resources=resources_ctx,
        version_typed_extensions=VERSION_TYPED_EXTENSIONS,
    )


def write_nginx_conf(conf_text: str, output_dir: Path, filename: str) -> Path:
    """Write rendered nginx config into `output_dir`."""
    output_dir.mkdir(parents=True, exist_ok=True)
    dest = output_dir / filename
    dest.write_text(conf_text.rstrip() + "\n", encoding="utf-8")
    return dest


def validate_nginx_conf(conf_text: str) -> tuple[bool, str]:
    """Validate rendered nginx snippet syntax using local `nginx -t` or `docker run nginx:alpine`.

    Returns `(validated, message)`. Raises `RuntimeError` if `nginx -t` explicitly reports a syntax error.
    """
    env = Environment(loader=PackageLoader("rt_catalog_action", "templates"))
    wrapper_tmpl = env.get_template("nginx_test_wrapper.conf.j2")

    with tempfile.TemporaryDirectory(prefix="rt-nginx-test-") as tmp:
        tmp_path = Path(tmp)
        repo_conf = tmp_path / "repo.conf"
        repo_conf.write_text(conf_text, encoding="utf-8")
        wrapper_conf = tmp_path / "nginx.conf"

        nginx_bin = shutil.which("nginx")
        if nginx_bin:
            wrapper_conf.write_text(
                wrapper_tmpl.render(
                    included_conf_path=repo_conf.as_posix(),
                    pid_path=(tmp_path / "nginx.pid").as_posix(),
                    temp_dir=tmp_path.as_posix(),
                ),
                encoding="utf-8",
            )
            proc = subprocess.run(
                [nginx_bin, "-t", "-p", tmp_path.as_posix(), "-c", str(wrapper_conf)],
                capture_output=True,
                text=True,
            )
            output = (proc.stdout + "\n" + proc.stderr).strip()
            if proc.returncode != 0:
                raise RuntimeError(f"nginx -t validation failed:\n{output}")
            return True, output

        docker_bin = shutil.which("docker")
        if docker_bin:
            # Verify docker daemon is reachable before running nginx:alpine
            info_proc = subprocess.run(
                [docker_bin, "info"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if info_proc.returncode == 0:
                wrapper_conf.write_text(
                    wrapper_tmpl.render(
                        included_conf_path="/etc/nginx/conf.d/repo.conf",
                        pid_path="/tmp/nginx.pid",
                        temp_dir="/tmp",
                    ),
                    encoding="utf-8",
                )
                mount_spec = f"{tmp_path.resolve()}:/etc/nginx/conf.d:ro"
                proc = subprocess.run(
                    [
                        docker_bin,
                        "run",
                        "--rm",
                        "-v",
                        mount_spec,
                        "nginx:alpine",
                        "nginx",
                        "-t",
                        "-c",
                        "/etc/nginx/conf.d/nginx.conf",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                output = (proc.stdout + "\n" + proc.stderr).strip()
                if proc.returncode != 0:
                    raise RuntimeError(f"docker nginx -t validation failed:\n{output}")
                return True, output

    msg = "skipped: neither local nginx binary nor running Docker daemon is available"
    logger.warning("Skipping nginx -t validation (%s).", msg)
    return False, msg
