"""ResourceSync-annotated sitemap generation for RT-P06 and RT-P07."""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

from .linksets import DCAT_V3_PROFILE
from .models import CatalogState

SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
RS_NS = "http://www.openarchives.org/rs/terms/"


def _add_ln(parent: ET.Element, rel: str, href: str, media_type: str | None = None) -> None:
    attrs = {"rel": rel, "href": href}
    if media_type:
        attrs["type"] = media_type
    ET.SubElement(parent, f"{{{RS_NS}}}ln", attrs)


def generate_sitemap(
    state: CatalogState,
    output_dir: Path,
    publish_api_catalog: bool = True,
) -> Path:
    """Generate `sitemap.xml` with ResourceSync (`rs:ln`) link-relation annotations."""
    output_dir.mkdir(parents=True, exist_ok=True)
    ET.register_namespace("", SITEMAP_NS)
    ET.register_namespace("rs", RS_NS)

    urlset = ET.Element(f"{{{SITEMAP_NS}}}urlset")
    ET.SubElement(urlset, f"{{{RS_NS}}}md", {"capability": "resourcelist"})

    pid_root = state.pid_root

    # 1. Collection root
    root_url = ET.SubElement(urlset, f"{{{SITEMAP_NS}}}url")
    ET.SubElement(root_url, f"{{{SITEMAP_NS}}}loc").text = f"{pid_root}/"
    if state.updated_at:
        ET.SubElement(root_url, f"{{{SITEMAP_NS}}}lastmod").text = state.updated_at
    _add_ln(root_url, "linkset", f"{pid_root}/collection.linkset.json", "application/linkset+json")
    _add_ln(root_url, "describedby", f"{pid_root}/catalog.ttl", "text/turtle")
    if publish_api_catalog:
        _add_ln(
            root_url,
            "api-catalog",
            f"{pid_root}/.well-known/api-catalog",
            "application/linkset+json",
        )

    # 2. Catalog endpoint (RT-P07)
    cat_url = ET.SubElement(urlset, f"{{{SITEMAP_NS}}}url")
    ET.SubElement(cat_url, f"{{{SITEMAP_NS}}}loc").text = f"{pid_root}/catalog"
    if state.updated_at:
        ET.SubElement(cat_url, f"{{{SITEMAP_NS}}}lastmod").text = state.updated_at
    _add_ln(cat_url, "profile", DCAT_V3_PROFILE)
    _add_ln(cat_url, "alternate", f"{pid_root}/catalog.ttl", "text/turtle")
    _add_ln(cat_url, "alternate", f"{pid_root}/catalog.jsonld", "application/ld+json")
    _add_ln(cat_url, "alternate", f"{pid_root}/catalog.rdf", "application/rdf+xml")
    _add_ln(cat_url, "alternate", f"{pid_root}/catalog.html", "text/html")

    # 3. Conceptual series and immutable versioned releases
    for res_id in sorted(state.resources.keys()):
        res = state.resources[res_id]
        series_url = ET.SubElement(urlset, f"{{{SITEMAP_NS}}}url")
        ET.SubElement(series_url, f"{{{SITEMAP_NS}}}loc").text = f"{pid_root}/{res_id}"
        latest = res.latest_record()
        if latest and latest.issued:
            ET.SubElement(series_url, f"{{{SITEMAP_NS}}}lastmod").text = latest.issued
        _add_ln(
            series_url,
            "linkset",
            f"{pid_root}/{res_id}/linkset.json",
            "application/linkset+json",
        )
        if latest:
            for profile in latest.profiles:
                _add_ln(series_url, "profile", profile)

        for ver in res.versions:
            ver_url = ET.SubElement(urlset, f"{{{SITEMAP_NS}}}url")
            ET.SubElement(ver_url, f"{{{SITEMAP_NS}}}loc").text = f"{pid_root}/{res_id}/{ver.version}"
            if ver.issued:
                ET.SubElement(ver_url, f"{{{SITEMAP_NS}}}lastmod").text = ver.issued
            _add_ln(
                ver_url,
                "linkset",
                f"{pid_root}/{res_id}/{ver.version}/linkset.json",
                "application/linkset+json",
            )
            for profile in ver.profiles:
                _add_ln(ver_url, "profile", profile)

    tree = ET.ElementTree(urlset)
    ET.indent(tree, space="  ")
    dest = output_dir / "sitemap.xml"
    tree.write(dest, encoding="utf-8", xml_declaration=True)
    return dest
