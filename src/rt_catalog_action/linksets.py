"""RFC 9264 linkset and RFC 9727 api-catalog generation for RT-P01, P03, P04, P09."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import CatalogState, ResourceState, VersionRecord

DCAT_V3_PROFILE = "https://www.w3.org/TR/vocab-dcat-3/"
RFC9727_PROFILE = "https://www.rfc-editor.org/info/rfc9727"


def _escape_param_value(val: str) -> str:
    return val.replace("\\", "\\\\").replace('"', '\\"')


def serialize_rfc9264_text(linkset_doc: dict[str, Any]) -> str:
    """Convert an RFC 9264 JSON linkset document to `application/linkset` (RFC 8288 syntax)."""
    lines: list[str] = []
    for entry in linkset_doc.get("linkset", []):
        anchor = entry.get("anchor", "")
        for rel, targets in entry.items():
            if rel == "anchor" or not isinstance(targets, list):
                continue
            for target in targets:
                href = target.get("href", "")
                if not href:
                    continue
                parts = [f"<{href}>", f'rel="{_escape_param_value(rel)}"']
                if anchor:
                    parts.append(f'anchor="{_escape_param_value(anchor)}"')
                if target.get("type"):
                    parts.append(f'type="{_escape_param_value(str(target["type"]))}"')
                if target.get("title"):
                    parts.append(f'title="{_escape_param_value(str(target["title"]))}"')
                if target.get("hreflang"):
                    langs = target["hreflang"]
                    if isinstance(langs, list):
                        for lang in langs:
                            parts.append(f'hreflang="{_escape_param_value(str(lang))}"')
                    else:
                        parts.append(f'hreflang="{_escape_param_value(str(langs))}"')
                if target.get("profile"):
                    parts.append(f'profile="{_escape_param_value(str(target["profile"]))}"')
                lines.append("; ".join(parts))
    return ",\n".join(lines) + ("\n" if lines else "")


def _write_linkset_variants(
    base_dir: Path,
    stem: str,
    doc: dict[str, Any],
    linkset_formats: str,
) -> list[str]:
    """Write `.linkset.json` (or `linkset.json`) and/or `linkset` text file."""
    base_dir.mkdir(parents=True, exist_ok=True)
    fmt = (linkset_formats or "json").lower().strip()
    if fmt not in {"json", "txt", "both"}:
        raise ValueError(f"Unsupported linkset_formats '{linkset_formats}'. Use json, txt, or both.")

    written: list[str] = []
    if fmt in {"json", "both"}:
        json_name = f"{stem}.linkset.json" if stem else "linkset.json"
        (base_dir / json_name).write_text(
            json.dumps(doc, indent=2) + "\n",
            encoding="utf-8",
        )
        written.append(json_name)
    if fmt in {"txt", "both"}:
        txt_name = f"{stem}.linkset" if stem else "linkset"
        (base_dir / txt_name).write_text(
            serialize_rfc9264_text(doc),
            encoding="utf-8",
        )
        written.append(txt_name)
    return written


def build_version_linkset(
    pid_root: str,
    res_id: str,
    ver: VersionRecord,
) -> dict[str, Any]:
    """Build RFC 9264 JSON linkset for a single immutable versioned release."""
    ver_uri = f"{pid_root}/{res_id}/{ver.version}"
    series_uri = f"{pid_root}/{res_id}"
    series_linkset_uri = f"{series_uri}/linkset.json"
    ver_linkset_uri = f"{ver_uri}/linkset.json"
    cite_target = ver.release_doi or ver_uri

    alternates = [
        {"href": f"{ver_uri}/{filename}", "type": media_type}
        for media_type, filename in sorted(ver.formats.items())
    ]

    describedby: list[dict[str, Any]] = []
    if ver.describedby:
        describedby.append({"href": ver.describedby})
    describedby.append({"href": f"{pid_root}/catalog.ttl", "type": "text/turtle"})

    version_entry: dict[str, Any] = {
        "anchor": ver_uri,
        "alternate": alternates,
        "cite-as": [{"href": cite_target}],
        "describedby": describedby,
        "version-history": [{"href": series_linkset_uri, "type": "application/linkset+json"}],
        "collection": [{"href": f"{pid_root}/"}],
    }
    if ver.profiles:
        version_entry["profile"] = [{"href": p} for p in ver.profiles]
    if ver.predecessor:
        version_entry["predecessor-version"] = [
            {"href": f"{pid_root}/{res_id}/{ver.predecessor}"}
        ]

    entries: list[dict[str, Any]] = [version_entry]

    # Representation-level anchors linking back to conceptual version URI (RT-P03 & RT-P04)
    for _, filename in sorted(ver.formats.items()):
        rep_uri = f"{ver_uri}/{filename}"
        entries.append(
            {
                "anchor": rep_uri,
                "self": [{"href": ver_uri}],
                "cite-as": [{"href": cite_target}],
                "linkset": [{"href": ver_linkset_uri, "type": "application/linkset+json"}],
            }
        )

    return {"linkset": entries}


def build_series_linkset(pid_root: str, res_state: ResourceState) -> dict[str, Any]:
    """Build RFC 9264 JSON linkset for a resource's conceptual series URI."""
    series_uri = f"{pid_root}/{res_state.id}"
    latest_ver = res_state.latest_record()
    latest_uri = f"{series_uri}/{res_state.latest_version}"

    entry: dict[str, Any] = {
        "anchor": series_uri,
        "latest-version": [{"href": latest_uri}],
        "version-history": [{"href": f"{series_uri}/linkset.json", "type": "application/linkset+json"}],
        "item": [
            {
                "href": f"{series_uri}/{v.version}",
                "title": v.title or f"{res_state.id} {v.version}",
            }
            for v in res_state.versions
        ],
        "collection": [{"href": f"{pid_root}/"}],
        "describedby": [{"href": f"{pid_root}/catalog.ttl", "type": "text/turtle"}],
    }
    if latest_ver is not None:
        entry["alternate"] = [
            {"href": f"{latest_uri}/{filename}", "type": media_type}
            for media_type, filename in sorted(latest_ver.formats.items())
        ]
        if latest_ver.profiles:
            entry["profile"] = [{"href": p} for p in latest_ver.profiles]

    return {"linkset": [entry]}


def build_collection_linkset(
    state: CatalogState,
    publish_api_catalog: bool,
) -> dict[str, Any]:
    """Build RFC 9264 JSON linkset for the repository collection root (RFC 6573)."""
    pid_root = state.pid_root
    items = []
    for res_id in sorted(state.resources.keys()):
        res = state.resources[res_id]
        latest = res.latest_record()
        item_obj: dict[str, Any] = {"href": f"{pid_root}/{res_id}"}
        if latest and latest.title:
            item_obj["title"] = latest.title
        items.append(item_obj)

    entry: dict[str, Any] = {
        "anchor": f"{pid_root}/",
        "item": items,
        "describedby": [
            {"href": f"{pid_root}/catalog.ttl", "type": "text/turtle"},
            {"href": f"{pid_root}/catalog.jsonld", "type": "application/ld+json"},
            {"href": f"{pid_root}/catalog.rdf", "type": "application/rdf+xml"},
        ],
        "alternate": [
            {"href": f"{pid_root}/catalog.html", "type": "text/html"},
            {"href": f"{pid_root}/catalog.ttl", "type": "text/turtle"},
            {"href": f"{pid_root}/catalog.jsonld", "type": "application/ld+json"},
            {"href": f"{pid_root}/catalog.rdf", "type": "application/rdf+xml"},
        ],
    }
    if publish_api_catalog:
        entry["api-catalog"] = [
            {"href": f"{pid_root}/.well-known/api-catalog", "type": "application/linkset+json"}
        ]
    return {"linkset": [entry]}


def build_api_catalog(state: CatalogState) -> dict[str, Any]:
    """Build RFC 9727 `/.well-known/api-catalog` document."""
    pid_root = state.pid_root
    return {
        "linkset": [
            {
                "anchor": f"{pid_root}/.well-known/api-catalog",
                "profile": [{"href": RFC9727_PROFILE}],
                "item": [
                    {"href": f"{pid_root}/catalog", "title": state.title},
                    {"href": f"{pid_root}/", "title": f"{state.title} Collection"},
                ],
            },
            {
                "anchor": f"{pid_root}/catalog",
                "profile": [{"href": DCAT_V3_PROFILE}],
                "service-desc": [
                    {"href": f"{pid_root}/catalog.ttl", "type": "text/turtle"},
                    {"href": f"{pid_root}/catalog.jsonld", "type": "application/ld+json"},
                ],
                "service-doc": [
                    {"href": f"{pid_root}/catalog.html", "type": "text/html"},
                ],
                "status": [
                    {"href": f"{pid_root}/rt-state.json", "type": "application/json"},
                ],
            },
        ]
    }


def generate_all_linksets(
    state: CatalogState,
    output_dir: Path,
    newly_written: set[tuple[str, str]],
    linkset_formats: str = "json",
    publish_api_catalog: bool = True,
) -> None:
    """Generate version, series, collection, and optional api-catalog linkset files."""
    pid_root = state.pid_root

    for res_id in sorted(state.resources.keys()):
        res_state = state.resources[res_id]

        # 1. Per-version linksets (ONLY for newly written versions or missing files, keeping old releases immutable)
        for ver in res_state.versions:
            ver_dir = output_dir / res_id / ver.version
            expected_json = ver_dir / "linkset.json"
            expected_txt = ver_dir / "linkset"
            needs_write = (res_id, ver.version) in newly_written
            if not needs_write:
                fmt = (linkset_formats or "json").lower().strip()
                if fmt in {"json", "both"} and not expected_json.exists():
                    needs_write = True
                if fmt in {"txt", "both"} and not expected_txt.exists():
                    needs_write = True

            if needs_write:
                ver_doc = build_version_linkset(pid_root, res_id, ver)
                written = _write_linkset_variants(ver_dir, "", ver_doc, linkset_formats)
                for fname in written:
                    if fname not in ver.files:
                        ver.files.append(fname)
                ver.files = sorted(ver.files)

        # 2. Conceptual series linkset
        series_doc = build_series_linkset(pid_root, res_state)
        _write_linkset_variants(output_dir / res_id, "", series_doc, linkset_formats)

    # 3. Collection linkset (and catalog.linkset.json alias so negotiated root links work seamlessly)
    collection_doc = build_collection_linkset(state, publish_api_catalog)
    _write_linkset_variants(output_dir, "collection", collection_doc, linkset_formats)
    _write_linkset_variants(output_dir, "catalog", collection_doc, linkset_formats)

    # 4. RFC 9727 /.well-known/api-catalog
    if publish_api_catalog:
        wk_dir = output_dir / ".well-known"
        wk_dir.mkdir(parents=True, exist_ok=True)
        api_cat_doc = build_api_catalog(state)
        (wk_dir / "api-catalog").write_text(
            json.dumps(api_cat_doc, indent=2) + "\n",
            encoding="utf-8",
        )
