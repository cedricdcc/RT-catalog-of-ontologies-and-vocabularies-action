"""Tests for RFC 9264 linksets (JSON & text) and RFC 9727 api-catalog."""

from __future__ import annotations

import json
from pathlib import Path

from rt_catalog_action.linksets import generate_all_linksets
from rt_catalog_action.models import CatalogState, ResourceState, VersionRecord


def _sample_state() -> CatalogState:
    v1 = VersionRecord(
        version="1.0.0",
        issued="2026-01-01T00:00:00Z",
        predecessor=None,
        content_hash="aaa",
        formats={"text/turtle": "marine-onto.ttl", "text/html": "marine-onto.html"},
        files=["marine-onto.ttl", "marine-onto.html"],
        profiles=["https://w3id.org/mod/profile/owl-ontology"],
        describedby="https://my-org.github.io/vocab-repo/marine-onto/1.0.0/marine-onto.html",
        release_doi="https://doi.org/10.5281/zenodo.111",
        title="Marine Ontology",
    )
    v2 = VersionRecord(
        version="1.1.0",
        issued="2026-02-01T00:00:00Z",
        predecessor="1.0.0",
        content_hash="bbb",
        formats={
            "text/turtle": "marine-onto.ttl",
            "application/ld+json": "marine-onto.jsonld",
            "text/html": "marine-onto.html",
        },
        files=["marine-onto.ttl", "marine-onto.jsonld", "marine-onto.html"],
        profiles=["https://w3id.org/mod/profile/owl-ontology"],
        release_doi="https://doi.org/10.5281/zenodo.222",
        title="Marine Ontology",
    )
    return CatalogState(
        w3id_prefix="my-org/marine",
        pid_base_url="https://w3id.org",
        artifact_base_url="https://my-org.github.io/vocab-repo",
        title="Marine Semantic Artefacts",
        updated_at="2026-02-01T00:00:00Z",
        resources={
            "marine-onto": ResourceState(
                id="marine-onto",
                latest_version="1.1.0",
                versions=[v1, v2],
            )
        },
    )


def test_generate_linksets_json_txt_and_api_catalog(tmp_path: Path) -> None:
    state = _sample_state()
    generate_all_linksets(
        state=state,
        output_dir=tmp_path,
        newly_written={("marine-onto", "1.0.0"), ("marine-onto", "1.1.0")},
        linkset_formats="both",
        publish_api_catalog=True,
    )

    # Version 1.1.0 JSON linkset
    v2_ls = json.loads((tmp_path / "marine-onto" / "1.1.0" / "linkset.json").read_text(encoding="utf-8"))
    entries = {e["anchor"]: e for e in v2_ls["linkset"]}
    v2_anchor = entries["https://w3id.org/my-org/marine/marine-onto/1.1.0"]
    assert v2_anchor["predecessor-version"] == [{"href": "https://w3id.org/my-org/marine/marine-onto/1.0.0"}]
    assert v2_anchor["profile"] == [{"href": "https://w3id.org/mod/profile/owl-ontology"}]
    assert v2_anchor["cite-as"] == [{"href": "https://doi.org/10.5281/zenodo.222"}]
    assert v2_anchor["collection"] == [{"href": "https://w3id.org/my-org/marine/"}]
    assert len(v2_anchor["alternate"]) == 3

    # Representation back-links (RT-P03 & RT-P04)
    ttl_anchor = entries["https://w3id.org/my-org/marine/marine-onto/1.1.0/marine-onto.ttl"]
    assert ttl_anchor["self"] == [{"href": "https://w3id.org/my-org/marine/marine-onto/1.1.0"}]
    assert ttl_anchor["linkset"][0]["href"] == "https://w3id.org/my-org/marine/marine-onto/1.1.0/linkset.json"

    # Text linkset format (application/linkset)
    v2_txt = (tmp_path / "marine-onto" / "1.1.0" / "linkset").read_text(encoding="utf-8")
    assert 'rel="predecessor-version"' in v2_txt
    assert 'anchor="https://w3id.org/my-org/marine/marine-onto/1.1.0"' in v2_txt

    # Conceptual series linkset (RT-P09)
    series_ls = json.loads((tmp_path / "marine-onto" / "linkset.json").read_text(encoding="utf-8"))
    series_entry = series_ls["linkset"][0]
    assert series_entry["latest-version"] == [{"href": "https://w3id.org/my-org/marine/marine-onto/1.1.0"}]
    assert len(series_entry["item"]) == 2

    # Collection linkset (RFC 6573)
    col_ls = json.loads((tmp_path / "collection.linkset.json").read_text(encoding="utf-8"))
    col_entry = col_ls["linkset"][0]
    assert col_entry["item"][0]["href"] == "https://w3id.org/my-org/marine/marine-onto"
    assert col_entry["api-catalog"] == [
        {"href": "https://w3id.org/my-org/marine/.well-known/api-catalog", "type": "application/linkset+json"}
    ]

    # RFC 9727 api-catalog
    api_cat = json.loads((tmp_path / ".well-known" / "api-catalog").read_text(encoding="utf-8"))
    assert api_cat["linkset"][0]["profile"] == [{"href": "https://www.rfc-editor.org/info/rfc9727"}]
