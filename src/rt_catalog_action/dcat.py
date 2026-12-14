"""Static DCAT v3 catalog and HTML landing page generation."""

from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, PackageLoader, select_autoescape
from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS, RDF, XSD

from .models import CatalogState

DCAT = Namespace("http://www.w3.org/ns/dcat#")
PROF = Namespace("http://www.w3.org/ns/dx/prof/")
IANA_MEDIA = "https://www.iana.org/assignments/media-types/"


def _as_ref_or_literal(value: str) -> URIRef | Literal:
    if value.startswith("http://") or value.startswith("https://") or value.startswith("urn:"):
        return URIRef(value)
    return Literal(value)


def build_dcat_graph(state: CatalogState) -> Graph:
    """Construct an RDF graph representing the DCAT v3 catalog, series, datasets, and distributions."""
    g = Graph()
    g.bind("dcat", DCAT)
    g.bind("dct", DCTERMS)
    g.bind("prof", PROF)
    g.bind("xsd", XSD)

    pid_root = state.pid_root
    catalog_uri = URIRef(f"{pid_root}/catalog")

    g.add((catalog_uri, RDF.type, DCAT.Catalog))
    g.add((catalog_uri, DCTERMS.title, Literal(state.title)))
    if state.description:
        g.add((catalog_uri, DCTERMS.description, Literal(state.description)))
    if state.updated_at:
        g.add((catalog_uri, DCTERMS.modified, Literal(state.updated_at, datatype=XSD.dateTime)))
    g.add((catalog_uri, DCTERMS.conformsTo, URIRef("https://www.w3.org/TR/vocab-dcat-3/")))

    for res_id in sorted(state.resources.keys()):
        res = state.resources[res_id]
        series_uri = URIRef(f"{pid_root}/{res_id}")
        latest_ver = res.latest_record()

        g.add((catalog_uri, DCAT.dataset, series_uri))
        g.add((series_uri, RDF.type, DCAT.DatasetSeries))
        if latest_ver is not None:
            g.add((series_uri, DCTERMS.title, Literal(latest_ver.title or res_id)))
            if latest_ver.description:
                g.add((series_uri, DCTERMS.description, Literal(latest_ver.description)))
            g.add((series_uri, DCAT.last, URIRef(f"{pid_root}/{res_id}/{res.latest_version}")))

        for ver in res.versions:
            ver_uri = URIRef(f"{pid_root}/{res_id}/{ver.version}")
            g.add((catalog_uri, DCAT.dataset, ver_uri))
            g.add((ver_uri, RDF.type, DCAT.Dataset))
            if ver.resource_type and (
                ver.resource_type.startswith("http://") or ver.resource_type.startswith("https://")
            ):
                g.add((ver_uri, RDF.type, URIRef(ver.resource_type)))

            g.add((ver_uri, DCAT.inSeries, series_uri))
            g.add((ver_uri, DCTERMS.isVersionOf, series_uri))
            g.add((ver_uri, DCAT.version, Literal(ver.version)))
            if ver.issued:
                g.add((ver_uri, DCTERMS.issued, Literal(ver.issued, datatype=XSD.dateTime)))
            if ver.predecessor:
                g.add(
                    (
                        ver_uri,
                        DCAT.previousVersion,
                        URIRef(f"{pid_root}/{res_id}/{ver.predecessor}"),
                    )
                )
            if ver.title:
                g.add((ver_uri, DCTERMS.title, Literal(ver.title)))
            if ver.description:
                g.add((ver_uri, DCTERMS.description, Literal(ver.description)))
            if ver.license:
                g.add((ver_uri, DCTERMS.license, _as_ref_or_literal(ver.license)))
            for creator in ver.creators:
                g.add((ver_uri, DCTERMS.creator, _as_ref_or_literal(creator)))
            for publisher in ver.publishers:
                g.add((ver_uri, DCTERMS.publisher, _as_ref_or_literal(publisher)))
            for profile in ver.profiles:
                g.add((ver_uri, DCTERMS.conformsTo, URIRef(profile)))
            if ver.release_doi:
                g.add((ver_uri, DCTERMS.identifier, _as_ref_or_literal(ver.release_doi)))

            # Distributions for each format + linkset
            dist_items: list[tuple[str, str]] = sorted(ver.formats.items())
            if "linkset.json" in ver.files:
                dist_items.append(("application/linkset+json", "linkset.json"))
            elif "linkset" in ver.files:
                dist_items.append(("application/linkset", "linkset"))

            for idx, (media_type, filename) in enumerate(dist_items, start=1):
                dist_uri = URIRef(f"{pid_root}/{res_id}/{ver.version}#dist-{idx}")
                file_uri = URIRef(f"{pid_root}/{res_id}/{ver.version}/{filename}")
                g.add((ver_uri, DCAT.distribution, dist_uri))
                g.add((dist_uri, RDF.type, DCAT.Distribution))
                g.add((dist_uri, DCAT.accessURL, file_uri))
                g.add((dist_uri, DCAT.downloadURL, file_uri))
                g.add((dist_uri, DCAT.mediaType, URIRef(f"{IANA_MEDIA}{media_type}")))
                g.add((dist_uri, DCTERMS["format"], Literal(media_type)))

    return g


def generate_dcat_catalog(
    state: CatalogState,
    output_dir: Path,
    publish_api_catalog: bool = True,
) -> list[Path]:
    """Serialize DCAT v3 catalog (`ttl`, `jsonld`, `rdf`) and HTML catalog pages."""
    output_dir.mkdir(parents=True, exist_ok=True)
    graph = build_dcat_graph(state)

    outputs: list[Path] = []
    for filename, rdflib_fmt in (
        ("catalog.ttl", "turtle"),
        ("catalog.jsonld", "json-ld"),
        ("catalog.rdf", "xml"),
    ):
        dest = output_dir / filename
        serialized = graph.serialize(format=rdflib_fmt)
        if isinstance(serialized, bytes):
            dest.write_bytes(serialized)
        else:
            dest.write_text(serialized, encoding="utf-8")
        outputs.append(dest)

    env = Environment(
        loader=PackageLoader("rt_catalog_action", "templates"),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template("catalog.html.j2")
    resources = [state.resources[k] for k in sorted(state.resources.keys())]
    html_text = template.render(
        state=state,
        pid_root=state.pid_root,
        resources=resources,
        publish_api_catalog=publish_api_catalog,
    )
    for html_name in ("index.html", "catalog.html"):
        html_path = output_dir / html_name
        html_path.write_text(html_text, encoding="utf-8")
        outputs.append(html_path)

    return outputs
