"""Tests for static DCAT v3 catalog serialization, HTML index, and ResourceSync sitemaps."""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

from rdflib import Graph, Namespace, URIRef
from rdflib.namespace import DCTERMS, RDF

from rt_catalog_action.dcat import generate_dcat_catalog
from rt_catalog_action.models import CatalogState, ResourceState, VersionRecord
from rt_catalog_action.sitemaps import RS_NS, SITEMAP_NS, generate_sitemap

DCAT = Namespace("http://www.w3.org/ns/dcat#")


def _state() -> CatalogState:
    v1 = VersionRecord(
        version="1.0.0",
        issued="2026-01-01T00:00:00Z",
        predecessor=None,
        content_hash="aaa",
        formats={"text/turtle": "marine-onto.ttl", "text/html": "marine-onto.html"},
        files=["marine-onto.ttl", "marine-onto.html", "linkset.json"],
        profiles=["https://w3id.org/mod/profile/owl-ontology"],
        title="Marine Ontology v1",
    )
    v2 = VersionRecord(
        version="1.1.0",
        issued="2026-02-01T00:00:00Z",
        predecessor="1.0.0",
        content_hash="bbb",
        formats={"text/turtle": "marine-onto.ttl", "text/html": "marine-onto.html"},
        files=["marine-onto.ttl", "marine-onto.html", "linkset.json"],
        profiles=["https://w3id.org/mod/profile/owl-ontology"],
        title="Marine Ontology v1.1",
    )
    return CatalogState(
        w3id_prefix="my-org/marine",
        pid_base_url="https://w3id.org",
        artifact_base_url="https://my-org.github.io/vocab-repo",
        title="Marine Semantic Artefacts",
        description="Catalog description",
        updated_at="2026-02-01T00:00:00Z",
        resources={
            "marine-onto": ResourceState(
                id="marine-onto",
                latest_version="1.1.0",
                versions=[v1, v2],
            )
        },
    )


def test_dcat_catalog_formats_and_html(tmp_path: Path) -> None:
    state = _state()
    outputs = generate_dcat_catalog(state, tmp_path, publish_api_catalog=True)
    assert len(outputs) == 5

    for fname, fmt in (
        ("catalog.ttl", "turtle"),
        ("catalog.jsonld", "json-ld"),
        ("catalog.rdf", "xml"),
    ):
        g = Graph()
        g.parse((tmp_path / fname).as_posix(), format=fmt)
        cat_uri = URIRef("https://w3id.org/my-org/marine/catalog")
        series_uri = URIRef("https://w3id.org/my-org/marine/marine-onto")
        v2_uri = URIRef("https://w3id.org/my-org/marine/marine-onto/1.1.0")
        v1_uri = URIRef("https://w3id.org/my-org/marine/marine-onto/1.0.0")

        assert (cat_uri, RDF.type, DCAT.Catalog) in g
        assert (series_uri, RDF.type, DCAT.DatasetSeries) in g
        assert (series_uri, DCAT.last, v2_uri) in g
        assert (v2_uri, RDF.type, DCAT.Dataset) in g
        assert (v2_uri, DCAT.previousVersion, v1_uri) in g
        assert (v2_uri, DCTERMS.isVersionOf, series_uri) in g
        assert len(list(g.objects(v2_uri, DCAT.distribution))) >= 2

    html = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "Marine Semantic Artefacts" in html
    assert "1.1.0" in html
    assert "1.0.0" in html


def test_resourcesync_sitemap(tmp_path: Path) -> None:
    state = _state()
    sitemap_path = generate_sitemap(state, tmp_path, publish_api_catalog=True)
    tree = ET.parse(sitemap_path)
    root = tree.getroot()
    assert root.tag == f"{{{SITEMAP_NS}}}urlset"

    locs = [el.text for el in root.findall(f".//{{{SITEMAP_NS}}}loc")]
    assert "https://w3id.org/my-org/marine/" in locs
    assert "https://w3id.org/my-org/marine/catalog" in locs
    assert "https://w3id.org/my-org/marine/marine-onto" in locs
    assert "https://w3id.org/my-org/marine/marine-onto/1.0.0" in locs
    assert "https://w3id.org/my-org/marine/marine-onto/1.1.0" in locs

    rels = {ln.attrib["rel"] for ln in root.findall(f".//{{{RS_NS}}}ln")}
    assert {"linkset", "api-catalog", "profile", "alternate"}.issubset(rels)
