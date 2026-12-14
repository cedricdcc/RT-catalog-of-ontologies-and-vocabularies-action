"""End-to-end CLI pipeline tests across multiple ontology releases."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from rdflib import Graph

from rt_catalog_action.cli import main

FIXTURE_REPO = Path(__file__).parent / "fixtures" / "valid_repo"


def test_end_to_end_multi_version_pipeline(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE_REPO, repo)

    gh_out = tmp_path / "github_output.txt"
    gh_summary = tmp_path / "github_summary.md"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_out))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(gh_summary))
    monkeypatch.setenv("GITHUB_REPOSITORY", "my-org/vocab-repo")

    dist_v1 = tmp_path / "dist_v1"
    rc1 = main(
        [
            "--w3id-prefix",
            "my-org/marine",
            "--artifact-base-url",
            "https://my-org.github.io/vocab-repo",
            "--source-root",
            str(repo),
            "--manifest-path",
            str(repo / ".rt-manifest.yaml"),
            "--previous-version-source",
            "none",
            "--auto-transcode",
            "true",
            "--linkset-formats",
            "both",
            "--output-dir",
            str(dist_v1),
            "--w3id-update-mode",
            "artifact-only",
            "--validate-nginx",
            "false",
        ]
    )
    assert rc1 == 0
    assert (dist_v1 / ".nojekyll").is_file()
    assert (dist_v1 / "rt-state.json").is_file()
    assert (dist_v1 / "catalog.ttl").is_file()
    assert (dist_v1 / "catalog.jsonld").is_file()
    assert (dist_v1 / "catalog.rdf").is_file()
    assert (dist_v1 / "catalog.html").is_file()
    assert (dist_v1 / "index.html").is_file()
    assert (dist_v1 / "sitemap.xml").is_file()
    assert (dist_v1 / "collection.linkset.json").is_file()
    assert (dist_v1 / "collection.linkset").is_file()
    assert (dist_v1 / ".well-known" / "api-catalog").is_file()
    assert (dist_v1 / "my-org-vocab-repo.conf").is_file()
    assert (dist_v1 / "marine-onto" / "1.0.0" / "marine-onto.jsonld").is_file()
    assert (dist_v1 / "marine-onto" / "1.0.0" / "assets" / "diagram.svg").is_file()

    v1_ttl_bytes = (dist_v1 / "marine-onto" / "1.0.0" / "marine-onto.ttl").read_bytes()
    v1_ls_bytes = (dist_v1 / "marine-onto" / "1.0.0" / "linkset.json").read_bytes()

    # Release v1.1.0 of marine-onto using dist_v1 as local previous store
    ttl = repo / "ontologies" / "marine" / "marine-onto.ttl"
    ttl.write_text(
        ttl.read_text(encoding="utf-8").replace('owl:versionInfo "1.0.0"', 'owl:versionInfo "1.1.0"'),
        encoding="utf-8",
    )
    dist_v2 = tmp_path / "dist_v2"
    rc2 = main(
        [
            "--w3id-prefix",
            "my-org/marine",
            "--artifact-base-url",
            "https://my-org.github.io/vocab-repo",
            "--source-root",
            str(repo),
            "--manifest-path",
            str(repo / ".rt-manifest.yaml"),
            "--previous-version-source",
            "local",
            "--previous-version-local-dir",
            str(dist_v1),
            "--auto-transcode",
            "true",
            "--linkset-formats",
            "both",
            "--output-dir",
            str(dist_v2),
            "--w3id-update-mode",
            "artifact-only",
            "--validate-nginx",
            "false",
        ]
    )
    assert rc2 == 0
    assert (dist_v2 / "marine-onto" / "1.0.0" / "marine-onto.ttl").read_bytes() == v1_ttl_bytes
    assert (dist_v2 / "marine-onto" / "1.0.0" / "linkset.json").read_bytes() == v1_ls_bytes
    assert (dist_v2 / "marine-onto" / "1.1.0" / "marine-onto.ttl").is_file()

    # Validate DCAT graph parses cleanly and nginx conf mentions both versions
    g = Graph()
    g.parse((dist_v2 / "catalog.ttl").as_posix(), format="turtle")
    assert len(g) > 10

    nginx_conf = (dist_v2 / "my-org-vocab-repo.conf").read_text(encoding="utf-8")
    assert "1\\.0\\.0|1\\.1\\.0" in nginx_conf

    # Verify GITHUB_OUTPUT and GITHUB_STEP_SUMMARY populated (check latest run's outputs)
    out_text = gh_out.read_text(encoding="utf-8")
    assert "w3id_status=artifact-only" in out_text
    assert "resources_json=" in out_text
    res_lines = [line for line in out_text.splitlines() if line.startswith("resources_json=")]
    assert len(res_lines) == 2
    summary = json.loads(res_lines[-1].split("=", 1)[1])
    assert summary["marine-onto"]["latest_version"] == "1.1.0"
    assert summary["marine-onto"]["versions"] == ["1.0.0", "1.1.0"]
    assert "Marine Semantic Artefacts" in gh_summary.read_text(encoding="utf-8") or "marine-onto" in gh_summary.read_text(encoding="utf-8")
