"""Tests for resource discovery, strict RDF/HTML validation, normalization, and transcoding."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from rt_catalog_action.discovery import ValidationError, discover_resources
from rt_catalog_action.models import BuildConfig

FIXTURE_REPO = Path(__file__).parent / "fixtures" / "valid_repo"


def _make_config(source_root: Path, **kwargs) -> BuildConfig:
    defaults = dict(
        w3id_prefix="my-org/marine",
        artifact_base_url="https://my-org.github.io/vocab-repo",
        source_root=source_root,
        manifest_path=source_root / ".rt-manifest.yaml",
    )
    defaults.update(kwargs)
    return BuildConfig(**defaults)


def test_manifest_discovery_and_filename_normalization(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE_REPO, repo)

    col, resources = discover_resources(_make_config(repo, auto_transcode=False))
    assert col.title == "Marine Semantic Artefacts"
    assert [r.id for r in resources] == ["marine-onto", "sensor-vocab"]

    marine = resources[0]
    assert marine.version == "1.0.0"
    assert marine.title == "Marine Observation Ontology"
    assert marine.release_doi == "https://doi.org/10.5281/zenodo.1234567"
    # index.html normalized to marine-onto.html, original index.html & assets/diagram.svg preserved
    assert "marine-onto.html" in marine.staged_files
    assert "index.html" in marine.staged_files
    assert "assets/diagram.svg" in marine.staged_files
    assert "marine-onto.ttl" in marine.staged_files
    # auto_transcode=False should NOT synthesize .jsonld or .rdf
    assert marine.generated_files == {}

    sensor = resources[1]
    assert sensor.version == "0.4.0"
    assert "sensor-vocab.jsonld" in sensor.staged_files
    assert "sensor-vocab.html" in sensor.staged_files


def test_auto_transcode_generates_missing_rdf_formats(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE_REPO, repo)

    _, resources = discover_resources(_make_config(repo, auto_transcode=True))
    marine = resources[0]
    assert "marine-onto.jsonld" in marine.generated_files
    assert "marine-onto.rdf" in marine.generated_files
    assert "marine-onto.ttl" not in marine.generated_files  # already present

    sensor = resources[1]
    assert "sensor-vocab.ttl" in sensor.generated_files
    assert "sensor-vocab.rdf" in sensor.generated_files
    assert "sensor-vocab.jsonld" not in sensor.generated_files  # already present


def test_auto_discovery_without_manifest(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE_REPO, repo)
    (repo / ".rt-manifest.yaml").unlink()
    # Add owl:versionInfo to sensors.jsonld since manifest version_source is gone
    sensors_path = repo / "vocabularies" / "sensors" / "sensors.jsonld"
    sensors_path.write_text(
        sensors_path.read_text(encoding="utf-8").replace(
            '"dct:description": "Controlled vocabulary of marine sensor types."',
            '"dct:description": "Controlled vocabulary of marine sensor types.",\n  "dct:hasVersion": "0.4.0"',
        ),
        encoding="utf-8",
    )

    _, resources = discover_resources(_make_config(repo, manifest_path=None))
    assert sorted(r.id for r in resources) == ["marine", "sensors"]


def test_fails_when_html_view_is_missing(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE_REPO, repo)
    (repo / "ontologies" / "marine" / "index.html").unlink()

    with pytest.raises(ValidationError, match="no HTML view"):
        discover_resources(_make_config(repo))


def test_fails_when_rdf_representation_is_missing(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE_REPO, repo)
    (repo / "ontologies" / "marine" / "marine-onto.ttl").unlink()

    with pytest.raises(ValidationError, match="no RDF representation"):
        discover_resources(_make_config(repo))


def test_fails_when_rdf_is_invalid_or_empty(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE_REPO, repo)
    (repo / "ontologies" / "marine" / "marine-onto.ttl").write_text(
        "@prefix ex: <http://example.org/> .\n", encoding="utf-8"
    )

    with pytest.raises(ValidationError, match="no valid RDF triples"):
        discover_resources(_make_config(repo))

    (repo / "ontologies" / "marine" / "marine-onto.ttl").write_text(
        "not valid turtle :::", encoding="utf-8"
    )
    with pytest.raises(ValidationError, match="failed RDF parsing"):
        discover_resources(_make_config(repo))


def test_fails_when_html_is_empty_or_plain_text(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE_REPO, repo)
    (repo / "ontologies" / "marine" / "index.html").write_text(
        "just plain text without any html markup", encoding="utf-8"
    )

    with pytest.raises(ValidationError, match="does not contain a valid HTML view"):
        discover_resources(_make_config(repo))

    (repo / "ontologies" / "marine" / "index.html").write_text("   ", encoding="utf-8")
    with pytest.raises(ValidationError, match="is empty"):
        discover_resources(_make_config(repo))


def test_version_resolution_git_tag_fallback(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE_REPO, repo)
    ttl = repo / "ontologies" / "marine" / "marine-onto.ttl"
    ttl.write_text(
        ttl.read_text(encoding="utf-8").replace('owl:versionInfo "1.0.0" .', "."),
        encoding="utf-8",
    )

    _, resources = discover_resources(_make_config(repo, git_tag="v2.1.0"))
    assert resources[0].version == "v2.1.0"
