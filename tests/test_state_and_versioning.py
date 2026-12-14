"""Tests for persistent version store loading and strictly immutable version merging."""

from __future__ import annotations

import functools
import http.server
import shutil
import threading
from pathlib import Path

import pytest

from rt_catalog_action.discovery import discover_resources
from rt_catalog_action.linksets import generate_all_linksets
from rt_catalog_action.models import BuildConfig
from rt_catalog_action.state import (
    ImmutabilityError,
    load_previous_store,
    merge_versions,
    save_state,
)

FIXTURE_REPO = Path(__file__).parent / "fixtures" / "valid_repo"


def _build_once(repo: Path, out_dir: Path, prev_local: Path | None = None, allow_overwrite: bool = False):
    cfg = BuildConfig(
        w3id_prefix="my-org/marine",
        artifact_base_url="https://my-org.github.io/vocab-repo",
        source_root=repo,
        manifest_path=repo / ".rt-manifest.yaml",
        previous_version_source="local" if prev_local else "none",
        previous_version_local_dir=prev_local,
        allow_overwrite=allow_overwrite,
        output_dir=out_dir,
    )
    col, resources = discover_resources(cfg)
    prev_state, prev_dir = load_previous_store(cfg, out_dir.parent / "temp")
    state, newly_written = merge_versions(cfg, prev_state, prev_dir, col, resources, out_dir)
    generate_all_linksets(state, out_dir, newly_written, "json", True)
    save_state(state, out_dir)
    return state, newly_written


def test_immutable_version_accumulation_and_skip_unchanged(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE_REPO, repo)

    dist_v1 = tmp_path / "dist_v1"
    state1, written1 = _build_once(repo, dist_v1)
    assert ("marine-onto", "1.0.0") in written1
    assert ("sensor-vocab", "0.4.0") in written1

    v1_ttl_bytes = (dist_v1 / "marine-onto" / "1.0.0" / "marine-onto.ttl").read_bytes()
    v1_linkset_bytes = (dist_v1 / "marine-onto" / "1.0.0" / "linkset.json").read_bytes()
    v1_issued = state1.resources["marine-onto"].get_version("1.0.0").issued

    # Rebuild with identical content -> skipped, issued timestamp preserved
    dist_v1_repeat = tmp_path / "dist_v1_repeat"
    state_repeat, written_repeat = _build_once(repo, dist_v1_repeat, prev_local=dist_v1)
    assert written_repeat == set()
    assert state_repeat.resources["marine-onto"].get_version("1.0.0").issued == v1_issued

    # Bump marine-onto to 1.1.0 -> 1.0.0 remains byte-identical and predecessor is 1.0.0
    ttl_path = repo / "ontologies" / "marine" / "marine-onto.ttl"
    ttl_path.write_text(
        ttl_path.read_text(encoding="utf-8").replace('owl:versionInfo "1.0.0"', 'owl:versionInfo "1.1.0"'),
        encoding="utf-8",
    )
    dist_v2 = tmp_path / "dist_v2"
    state2, written2 = _build_once(repo, dist_v2, prev_local=dist_v1)
    assert written2 == {("marine-onto", "1.1.0")}

    marine = state2.resources["marine-onto"]
    assert marine.latest_version == "1.1.0"
    assert [v.version for v in marine.versions] == ["1.0.0", "1.1.0"]
    assert marine.get_version("1.1.0").predecessor == "1.0.0"
    assert (dist_v2 / "marine-onto" / "1.0.0" / "marine-onto.ttl").read_bytes() == v1_ttl_bytes
    assert (dist_v2 / "marine-onto" / "1.0.0" / "linkset.json").read_bytes() == v1_linkset_bytes


def test_immutability_error_on_modified_existing_version(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE_REPO, repo)

    dist_v1 = tmp_path / "dist_v1"
    _build_once(repo, dist_v1)

    # Modify RDF content without bumping version
    ttl_path = repo / "ontologies" / "marine" / "marine-onto.ttl"
    ttl_path.write_text(
        ttl_path.read_text(encoding="utf-8") + '\n<https://w3id.org/my-org/marine/marine-onto#Depth> a owl:Class .\n',
        encoding="utf-8",
    )

    with pytest.raises(ImmutabilityError, match="already exists with a different content hash"):
        _build_once(repo, tmp_path / "dist_fail", prev_local=dist_v1, allow_overwrite=False)

    # With allow_overwrite=True it succeeds
    state_overwritten, written = _build_once(
        repo, tmp_path / "dist_ok", prev_local=dist_v1, allow_overwrite=True
    )
    assert ("marine-onto", "1.0.0") in written
    assert state_overwritten.resources["marine-onto"].latest_version == "1.0.0"


def test_load_previous_store_from_url(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE_REPO, repo)
    dist_v1 = tmp_path / "dist_v1"
    _build_once(repo, dist_v1)

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(dist_v1))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cfg = BuildConfig(
            w3id_prefix="my-org/marine",
            artifact_base_url=f"http://127.0.0.1:{port}",
            previous_version_source="url",
        )
        prev_state, prev_dir = load_previous_store(cfg, tmp_path / "dl_tmp")
        assert prev_state is not None
        assert prev_dir is not None
        assert "marine-onto" in prev_state.resources
        assert (prev_dir / "marine-onto" / "1.0.0" / "marine-onto.ttl").is_file()
        assert (prev_dir / "marine-onto" / "1.0.0" / "linkset.json").is_file()
    finally:
        server.shutdown()
        server.server_close()
