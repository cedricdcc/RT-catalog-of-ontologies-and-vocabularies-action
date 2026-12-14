"""Tests for hybrid nginx configuration generation and syntax validation."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from rt_catalog_action.models import BuildConfig, CatalogState, ResourceState, VersionRecord
from rt_catalog_action.nginx_gen import render_nginx_conf, validate_nginx_conf


def _sample_state() -> CatalogState:
    return CatalogState(
        w3id_prefix="my-org/marine",
        pid_base_url="https://w3id.org",
        artifact_base_url="https://my-org.github.io/vocab-repo",
        resources={
            "marine-onto": ResourceState(
                id="marine-onto",
                latest_version="1.2.0",
                versions=[
                    VersionRecord(
                        version="1.0.0",
                        issued="2026-01-01T00:00:00Z",
                        predecessor=None,
                        content_hash="aaa",
                        formats={"text/turtle": "marine-onto.ttl", "text/html": "marine-onto.html"},
                        files=["marine-onto.ttl", "marine-onto.html", "assets/diagram.svg", "linkset.json"],
                        profiles=["https://w3id.org/mod/profile/owl-ontology"],
                    ),
                    VersionRecord(
                        version="1.2.0",
                        issued="2026-02-01T00:00:00Z",
                        predecessor="1.0.0",
                        content_hash="bbb",
                        formats={
                            "text/turtle": "marine-onto.ttl",
                            "application/ld+json": "marine-onto.jsonld",
                            "text/html": "marine-onto.html",
                        },
                        files=["marine-onto.ttl", "marine-onto.jsonld", "marine-onto.html", "linkset.json"],
                        profiles=["https://w3id.org/mod/profile/owl-ontology"],
                    ),
                ],
            )
        },
    )


def test_rendered_nginx_conf_hybrid_rules_and_headers() -> None:
    cfg = BuildConfig(
        w3id_prefix="my-org/marine",
        artifact_base_url="https://my-org.github.io/vocab-repo",
    )
    conf = render_nginx_conf(_sample_state(), cfg)

    # Pure server-level include snippet (never contains http-only directives)
    assert "map " not in conf
    assert "types {" not in conf

    # Hybrid 303 + proxy_pass for specific files across multiple versions
    assert "return 303 https://w3id.org/my-org/marine/marine-onto/1.2.0/marine-onto$negotiated_ext;" in conf
    assert "return 303 https://w3id.org/my-org/marine/marine-onto/$ver/marine-onto$negotiated_ext;" in conf
    assert "(?<ver>1\\.0\\.0|1\\.2\\.0)" in conf
    assert "proxy_pass https://my-org.github.io/vocab-repo/marine-onto/$ver/$file;" in conf
    assert "proxy_ssl_server_name on;" in conf
    assert "resolver 1.1.1.1 8.8.8.8 valid=300s;" in conf
    assert "location = /my-org/marine/.well-known/api-catalog" in conf

    # Verify every location block repeats CORS header (avoiding nginx add_header inheritance pitfall)
    location_blocks = conf.split("location ")[1:]
    assert len(location_blocks) >= 10
    for blk in location_blocks:
        assert 'Access-Control-Allow-Origin "*" always;' in blk


def test_nginx_syntax_validation_with_docker_if_running() -> None:
    cfg = BuildConfig(
        w3id_prefix="my-org/marine",
        artifact_base_url="https://my-org.github.io/vocab-repo",
    )
    conf = render_nginx_conf(_sample_state(), cfg)

    docker_bin = shutil.which("docker")
    nginx_bin = shutil.which("nginx")
    docker_running = False
    if docker_bin:
        info = subprocess.run([docker_bin, "info"], capture_output=True, text=True, timeout=10)
        docker_running = info.returncode == 0

    validated, msg = validate_nginx_conf(conf)
    if nginx_bin or docker_running:
        assert validated is True, msg
    else:
        assert validated is False
        assert "skipped" in msg


def test_validate_nginx_conf_uses_writable_temp_paths_for_local_nginx(monkeypatch) -> None:
    cfg = BuildConfig(
        w3id_prefix="my-org/marine",
        artifact_base_url="https://my-org.github.io/vocab-repo",
    )
    conf = render_nginx_conf(_sample_state(), cfg)

    captured: dict[str, object] = {}

    def fake_which(name: str) -> str | None:
        return "/usr/sbin/nginx" if name == "nginx" else None

    def fake_run(cmd: list[str], capture_output: bool, text: bool) -> subprocess.CompletedProcess[str]:
        captured["cmd"] = cmd
        wrapper_path = Path(cmd[cmd.index("-c") + 1])
        captured["wrapper_conf"] = wrapper_path.read_text(encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="syntax is ok\n")

    monkeypatch.setattr(shutil, "which", fake_which)
    monkeypatch.setattr(subprocess, "run", fake_run)

    validated, msg = validate_nginx_conf(conf)
    assert validated is True
    assert "syntax is ok" in msg

    cmd = captured["cmd"]
    assert isinstance(cmd, list)
    assert cmd[:3] == ["/usr/sbin/nginx", "-t", "-p"]
    prefix_dir = Path(cmd[3]).as_posix()
    assert cmd[4] == "-c"

    wrapper_conf = str(captured["wrapper_conf"])
    assert f'pid "{prefix_dir}/nginx.pid";' in wrapper_conf
    assert "error_log stderr;" in wrapper_conf
    assert "access_log off;" in wrapper_conf
    for temp_directive in (
        "client_body_temp_path",
        "proxy_temp_path",
        "fastcgi_temp_path",
        "uwsgi_temp_path",
        "scgi_temp_path",
    ):
        assert f'{temp_directive} "{prefix_dir}/' in wrapper_conf
