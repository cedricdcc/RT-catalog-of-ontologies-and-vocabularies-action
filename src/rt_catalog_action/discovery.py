"""Resource discovery, strict RDF/HTML validation, metadata extraction, and optional transcoding."""

from __future__ import annotations

import hashlib
import logging
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable

import yaml
from rdflib import Graph, Namespace, URIRef
from rdflib.namespace import DC, DCTERMS, OWL, RDF, RDFS, SKOS

from .models import (
    BuildConfig,
    CollectionConfig,
    DiscoveredResource,
    Manifest,
    ResourceManifestEntry,
)

logger = logging.getLogger(__name__)

PROF = Namespace("http://www.w3.org/ns/dx/prof/")

RDF_EXTENSIONS: dict[str, tuple[str, str]] = {
    ".ttl": ("text/turtle", "turtle"),
    ".jsonld": ("application/ld+json", "json-ld"),
    ".rdf": ("application/rdf+xml", "xml"),
    ".owl": ("application/rdf+xml", "xml"),
    ".nt": ("application/n-triples", "nt"),
}

MEDIA_TYPE_TO_CANONICAL_EXT: dict[str, str] = {
    "text/turtle": ".ttl",
    "application/ld+json": ".jsonld",
    "application/rdf+xml": ".rdf",
    "application/n-triples": ".nt",
    "text/html": ".html",
}

TRANSCODE_EXT_TO_FORMAT: dict[str, tuple[str, str]] = {
    "ttl": ("text/turtle", "turtle"),
    "jsonld": ("application/ld+json", "json-ld"),
    "rdf": ("application/rdf+xml", "xml"),
    "nt": ("application/n-triples", "nt"),
}

HTML_EXTENSIONS: set[str] = {".html", ".htm"}

SKIP_DIRS: set[str] = {
    ".git",
    ".github",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
    "_site",
    "tests",
    "__pycache__",
    "examples",
}

VALID_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

RECOGNIZED_HTML_TAGS: set[str] = {
    "html",
    "head",
    "body",
    "main",
    "article",
    "section",
    "div",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "p",
    "table",
    "ul",
    "ol",
    "dl",
    "a",
    "span",
    "header",
    "footer",
}


class ValidationError(ValueError):
    """Raised when a resource fails strict RDF, HTML, manifest, or identifier validation."""


class _HtmlStructureChecker(HTMLParser):
    """Lightweight HTML parser that verifies at least one structural HTML tag is present."""

    def __init__(self) -> None:
        super().__init__()
        self.found_tags: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.found_tags.add(tag.lower())

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.found_tags.add(tag.lower())


def validate_html_file(path: Path, resource_id: str) -> None:
    """Validate that an HTML file exists, is non-empty, and contains real HTML markup."""
    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raw = path.read_text(encoding="utf-8", errors="replace")

    if not raw.strip():
        raise ValidationError(
            f"Resource '{resource_id}' HTML file '{path}' is empty and does not contain a valid HTML view."
        )

    checker = _HtmlStructureChecker()
    try:
        checker.feed(raw)
        checker.close()
    except Exception as exc:  # pragma: no cover - HTMLParser rarely raises
        raise ValidationError(
            f"Resource '{resource_id}' HTML file '{path}' failed HTML parsing: {exc}"
        ) from exc

    if not (checker.found_tags & RECOGNIZED_HTML_TAGS):
        raise ValidationError(
            f"Resource '{resource_id}' HTML file '{path}' does not contain a valid HTML view "
            f"(no recognized HTML structural tags found)."
        )


def parse_and_validate_rdf(path: Path, resource_id: str) -> Graph:
    """Parse an RDF file with rdflib and ensure it contains at least one triple."""
    ext = path.suffix.lower()
    if ext not in RDF_EXTENSIONS:
        raise ValidationError(f"Unsupported RDF extension '{ext}' for '{path}'.")
    _, rdflib_format = RDF_EXTENSIONS[ext]

    if path.stat().st_size == 0:
        raise ValidationError(
            f"Resource '{resource_id}' RDF file '{path}' is empty and contains no valid RDF triples."
        )

    graph = Graph()
    try:
        graph.parse(path.as_posix(), format=rdflib_format)
    except Exception as exc:
        raise ValidationError(
            f"Resource '{resource_id}' RDF file '{path}' failed RDF parsing ({rdflib_format}): {exc}"
        ) from exc

    if len(graph) == 0:
        raise ValidationError(
            f"Resource '{resource_id}' RDF file '{path}' contains no valid RDF triples."
        )
    return graph


def load_manifest(
    manifest_path: Path | None,
    default_publish_api_catalog: bool = True,
) -> Manifest | None:
    """Load and validate `.rt-manifest.yaml` if it exists."""
    if manifest_path is None or not manifest_path.exists():
        return None

    raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    if raw is None:
        return Manifest(collection=CollectionConfig(publish_api_catalog=default_publish_api_catalog))
    if not isinstance(raw, dict):
        raise ValidationError(f"Manifest '{manifest_path}' must be a YAML mapping.")

    col_raw = raw.get("collection") or {}
    if not isinstance(col_raw, dict):
        raise ValidationError("Manifest 'collection' section must be a mapping.")

    publish_api_catalog = (
        bool(col_raw["publish_api_catalog"])
        if "publish_api_catalog" in col_raw
        else default_publish_api_catalog
    )
    collection = CollectionConfig(
        title=str(col_raw.get("title") or CollectionConfig.title),
        description=str(col_raw.get("description") or CollectionConfig.description),
        publish_api_catalog=publish_api_catalog,
        profiles=[str(p) for p in (col_raw.get("profiles") or [])],
    )

    entries: list[ResourceManifestEntry] = []
    resources_raw = raw.get("resources") or []
    if not isinstance(resources_raw, list):
        raise ValidationError("Manifest 'resources' must be a list.")

    for item in resources_raw:
        if not isinstance(item, dict):
            raise ValidationError("Each entry in manifest 'resources' must be a mapping.")
        res_id = str(item.get("id") or "").strip()
        source_dir = str(item.get("source_dir") or "").strip()
        if not res_id or not source_dir:
            raise ValidationError("Each manifest resource must define 'id' and 'source_dir'.")
        entries.append(
            ResourceManifestEntry(
                id=res_id,
                source_dir=source_dir,
                version_source=str(item["version_source"]) if item.get("version_source") is not None else None,
                default_format=str(item["default_format"]) if item.get("default_format") is not None else None,
                profiles=[str(p) for p in (item.get("profiles") or [])],
                describedby=str(item["describedby"]) if item.get("describedby") is not None else None,
                release_doi=str(item["release_doi"]) if item.get("release_doi") is not None else None,
                status=str(item.get("status") or "active"),
                title=str(item["title"]) if item.get("title") is not None else None,
                description=str(item["description"]) if item.get("description") is not None else None,
                license=str(item["license"]) if item.get("license") is not None else None,
                auto_transcode=bool(item["auto_transcode"]) if "auto_transcode" in item and item["auto_transcode"] is not None else None,
            )
        )

    return Manifest(collection=collection, resources=entries)


def _iter_resource_files(source_dir: Path) -> list[Path]:
    """List all non-hidden files under `source_dir` sorted deterministically."""
    files: list[Path] = []
    for path in sorted(source_dir.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(source_dir).parts
        if any(part.startswith(".") for part in rel_parts):
            continue
        files.append(path)
    return files


def _has_direct_rdf(directory: Path) -> bool:
    return any(
        p.is_file() and p.suffix.lower() in RDF_EXTENSIONS
        for p in directory.iterdir()
        if not p.name.startswith(".")
    )


def _auto_discover_entries(source_root: Path) -> list[ResourceManifestEntry]:
    """Auto-discover resource directories containing RDF files under `source_root`."""
    if not source_root.exists():
        raise ValidationError(f"Source root '{source_root}' does not exist.")

    discovered_dirs: list[Path] = []
    for root_child in sorted(source_root.iterdir()):
        if not root_child.is_dir():
            continue
        if root_child.name.startswith(".") or root_child.name in SKIP_DIRS:
            continue
        if _has_direct_rdf(root_child):
            discovered_dirs.append(root_child)
        else:
            # Check one level deeper (e.g., ontologies/marine, vocabularies/sensors)
            for nested in sorted(root_child.iterdir()):
                if not nested.is_dir() or nested.name.startswith(".") or nested.name in SKIP_DIRS:
                    continue
                if _has_direct_rdf(nested):
                    discovered_dirs.append(nested)

    return [
        ResourceManifestEntry(
            id=d.name,
            source_dir=d.relative_to(source_root).as_posix(),
        )
        for d in discovered_dirs
    ]


def _pick_primary_file(
    candidates: list[Path],
    source_dir: Path,
    resource_id: str,
    prefer_names: list[str],
) -> Path:
    """Select the primary representation file deterministically."""
    top_level = [p for p in candidates if p.parent == source_dir]
    pool = top_level if top_level else candidates
    by_name = {p.name.lower(): p for p in pool}
    for name in prefer_names:
        if name.lower() in by_name:
            return by_name[name.lower()]
    sorted_pool = sorted(pool, key=lambda p: p.relative_to(source_dir).as_posix())
    if len(sorted_pool) > 1:
        logger.warning(
            "Resource '%s' has multiple files (%s); selecting '%s' as primary.",
            resource_id,
            ", ".join(p.name for p in sorted_pool),
            sorted_pool[0].name,
        )
    return sorted_pool[0]


def _select_subject(graph: Graph) -> tuple[URIRef | None, str]:
    """Identify the primary owl:Ontology or skos:ConceptScheme subject in the graph."""
    for s in graph.subjects(RDF.type, OWL.Ontology):
        if isinstance(s, URIRef):
            return s, str(OWL.Ontology)
    for s in graph.subjects(RDF.type, SKOS.ConceptScheme):
        if isinstance(s, URIRef):
            return s, str(SKOS.ConceptScheme)
    # Fallback: check blank nodes or any typed subject
    for s in graph.subjects(RDF.type, OWL.Ontology):
        return s, str(OWL.Ontology)  # type: ignore[return-value]
    for s in graph.subjects(RDF.type, SKOS.ConceptScheme):
        return s, str(SKOS.ConceptScheme)  # type: ignore[return-value]
    return None, str(OWL.Ontology)


def _first_literal(graph: Graph, subject: object, predicates: Iterable[URIRef]) -> str | None:
    """Return the first literal/URI string matching any predicate in priority order."""
    if subject is None:
        return None
    for pred in predicates:
        values = list(graph.objects(subject, pred))
        if not values:
            continue
        # Prefer English or untagged literals
        for val in values:
            lang = getattr(val, "language", None)
            if lang in (None, "en"):
                return str(val).strip()
        return str(values[0]).strip()
    return None


def _all_values(graph: Graph, subject: object, predicates: Iterable[URIRef]) -> list[str]:
    if subject is None:
        return []
    seen: list[str] = []
    for pred in predicates:
        for val in graph.objects(subject, pred):
            s = str(val).strip()
            if s and s not in seen:
                seen.append(s)
    return seen


def _resolve_version(
    entry: ResourceManifestEntry,
    graph: Graph,
    subject: object,
    git_tag: str,
) -> str:
    """Resolve resource version according to precedence rules."""
    vs = (entry.version_source or "").strip()

    if vs and vs not in {"owl:versionInfo", "dct:hasVersion", "git-tag"}:
        version = vs
    elif vs == "git-tag":
        version = git_tag.strip()
    elif vs == "dct:hasVersion":
        version = (
            _first_literal(graph, subject, [DCTERMS.hasVersion, OWL.versionInfo])
            or git_tag.strip()
        )
    else:
        version = _first_literal(graph, subject, [OWL.versionInfo, DCTERMS.hasVersion]) or ""
        if not version and subject is not None:
            ver_iri = _first_literal(graph, subject, [OWL.versionIRI])
            if ver_iri:
                version = ver_iri.rstrip("/").rsplit("/", 1)[-1]
        if not version:
            version = git_tag.strip()

    if not version:
        raise ValidationError(
            f"Resource '{entry.id}' has no resolvable version "
            "(checked manifest version_source, owl:versionInfo, dct:hasVersion, owl:versionIRI, and git_tag)."
        )
    if not VALID_SLUG_RE.match(version):
        raise ValidationError(
            f"Resource '{entry.id}' resolved invalid version '{version}' "
            "(must match ^[A-Za-z0-9][A-Za-z0-9._-]*$)."
        )
    return version


def _compute_content_hash(staged_files: dict[str, Path], generated_files: dict[str, bytes]) -> str:
    """Compute a deterministic SHA-256 hash over all representation & extra files."""
    hasher = hashlib.sha256()
    all_keys = sorted(set(staged_files.keys()) | set(generated_files.keys()))
    for rel_path in all_keys:
        hasher.update(rel_path.encode("utf-8"))
        hasher.update(b"\0")
        if rel_path in generated_files:
            data = generated_files[rel_path]
        else:
            data = staged_files[rel_path].read_bytes()
        hasher.update(data)
        hasher.update(b"\0")
    return hasher.hexdigest()


def discover_resources(config: BuildConfig) -> tuple[CollectionConfig, list[DiscoveredResource]]:
    """Discover, strictly validate, and stage metadata for all resources in the repository."""
    manifest_path = config.manifest_path
    if manifest_path is not None and not manifest_path.is_absolute():
        manifest_path = config.source_root / manifest_path

    manifest = load_manifest(manifest_path, default_publish_api_catalog=config.publish_api_catalog)
    if manifest is not None:
        collection_cfg = manifest.collection
        entries = manifest.resources
    else:
        collection_cfg = CollectionConfig(publish_api_catalog=config.publish_api_catalog)
        entries = _auto_discover_entries(config.source_root)

    if not entries:
        raise ValidationError(
            f"No ontology or vocabulary resources found in '{config.source_root}'."
        )

    seen_ids: set[str] = set()
    discovered: list[DiscoveredResource] = []

    for entry in entries:
        res_id = entry.id.strip()
        if not VALID_SLUG_RE.match(res_id):
            raise ValidationError(
                f"Invalid resource id '{res_id}'. Must match ^[A-Za-z0-9][A-Za-z0-9._-]*$."
            )
        if res_id in seen_ids:
            raise ValidationError(f"Duplicate resource id '{res_id}' found.")
        seen_ids.add(res_id)

        source_dir = Path(entry.source_dir)
        if not source_dir.is_absolute():
            source_dir = config.source_root / source_dir
        if not source_dir.is_dir():
            raise ValidationError(
                f"Resource '{res_id}' source_dir '{source_dir}' does not exist or is not a directory."
            )

        all_files = _iter_resource_files(source_dir)
        rdf_files = [p for p in all_files if p.suffix.lower() in RDF_EXTENSIONS]
        html_files = [p for p in all_files if p.suffix.lower() in HTML_EXTENSIONS]

        if not rdf_files:
            raise ValidationError(
                f"Resource '{res_id}' has no RDF representation in '{source_dir}'."
            )
        if not html_files:
            raise ValidationError(
                f"Resource '{res_id}' has no HTML view in '{source_dir}'."
            )

        # Strictly validate EVERY RDF and HTML file in the resource directory.
        parsed_graphs: dict[Path, Graph] = {}
        for rdf_path in rdf_files:
            parsed_graphs[rdf_path] = parse_and_validate_rdf(rdf_path, res_id)
        for html_path in html_files:
            validate_html_file(html_path, res_id)

        # Group RDF files by canonical media type
        by_media_type: dict[str, list[Path]] = {}
        for rdf_path in rdf_files:
            mt, _ = RDF_EXTENSIONS[rdf_path.suffix.lower()]
            by_media_type.setdefault(mt, []).append(rdf_path)

        primary_files: dict[str, Path] = {}
        for mt, candidates in by_media_type.items():
            ext = MEDIA_TYPE_TO_CANONICAL_EXT[mt]
            prefer = [f"{res_id}{ext}"]
            if mt == "application/rdf+xml":
                prefer.append(f"{res_id}.owl")
            primary_files[mt] = _pick_primary_file(candidates, source_dir, res_id, prefer)

        # Primary HTML view
        primary_html = _pick_primary_file(
            html_files,
            source_dir,
            res_id,
            [f"{res_id}.html", f"{res_id}.htm", "index.html", "index.htm"],
        )
        primary_files["text/html"] = primary_html

        # Choose primary RDF graph for metadata extraction & optional transcoding
        # Prefer text/turtle, then application/ld+json, then application/rdf+xml, then any
        primary_rdf_path: Path | None = None
        for pref_mt in ("text/turtle", "application/ld+json", "application/rdf+xml", "application/n-triples"):
            if pref_mt in primary_files:
                primary_rdf_path = primary_files[pref_mt]
                break
        assert primary_rdf_path is not None
        primary_graph = parsed_graphs[primary_rdf_path]

        subject, resource_type = _select_subject(primary_graph)
        version = _resolve_version(entry, primary_graph, subject, config.git_tag)

        title = (
            entry.title
            or _first_literal(primary_graph, subject, [DCTERMS.title, DC.title, RDFS.label, SKOS.prefLabel])
            or res_id
        )
        description = (
            entry.description
            or _first_literal(primary_graph, subject, [DCTERMS.description, DC.description, RDFS.comment])
            or ""
        )
        license_uri = entry.license or _first_literal(primary_graph, subject, [DCTERMS.license])
        creators = _all_values(primary_graph, subject, [DCTERMS.creator, DC.creator])
        publishers = _all_values(primary_graph, subject, [DCTERMS.publisher, DC.publisher])

        # Merge profiles: manifest profiles + RDF dct:conformsTo (deduplicated, order-preserving)
        rdf_profiles = _all_values(primary_graph, subject, [DCTERMS.conformsTo, PROF.hasProfile])
        profiles: list[str] = []
        for p in [*entry.profiles, *rdf_profiles]:
            if p and p not in profiles:
                profiles.append(p)

        # Stage normalized primary files + preserve all other files in source_dir
        staged_files: dict[str, Path] = {}
        primary_source_paths: set[Path] = set()
        for mt, src_path in primary_files.items():
            canonical_name = f"{res_id}{MEDIA_TYPE_TO_CANONICAL_EXT[mt]}"
            staged_files[canonical_name] = src_path
            primary_source_paths.add(src_path)

        # Preserve every file under its original relative path if not already placed there
        for file_path in all_files:
            rel_posix = file_path.relative_to(source_dir).as_posix()
            if rel_posix not in staged_files:
                # If this file was renamed to canonical <id>.<ext>, only keep original path too
                # when it's not identical to canonical (e.g. index.html or diagrams/arch.svg).
                if file_path in primary_source_paths and rel_posix == f"{res_id}{MEDIA_TYPE_TO_CANONICAL_EXT['text/html']}":
                    continue
                staged_files[rel_posix] = file_path

        # Optional RDF transcoding
        should_transcode = (
            entry.auto_transcode if entry.auto_transcode is not None else config.auto_transcode
        )
        generated_files: dict[str, bytes] = {}
        if should_transcode:
            for fmt_ext in config.transcode_formats:
                fmt_key = fmt_ext.lower().lstrip(".")
                if fmt_key not in TRANSCODE_EXT_TO_FORMAT:
                    raise ValidationError(
                        f"Unsupported transcode format '{fmt_ext}'. Allowed: {sorted(TRANSCODE_EXT_TO_FORMAT)}"
                    )
                mt, rdflib_fmt = TRANSCODE_EXT_TO_FORMAT[fmt_key]
                target_name = f"{res_id}.{fmt_key}"
                if mt not in primary_files and target_name not in staged_files:
                    serialized = primary_graph.serialize(format=rdflib_fmt)
                    if isinstance(serialized, str):
                        generated_files[target_name] = serialized.encode("utf-8")
                    else:
                        generated_files[target_name] = serialized

        # Determine default format
        default_format = entry.default_format or (
            "text/turtle"
            if ("text/turtle" in primary_files or f"{res_id}.ttl" in generated_files)
            else next(iter(primary_files.keys()))
        )

        content_hash = _compute_content_hash(staged_files, generated_files)
        discovered.append(
            DiscoveredResource(
                id=res_id,
                source_dir=source_dir,
                version=version,
                title=title,
                description=description,
                license=license_uri,
                creators=creators,
                publishers=publishers,
                resource_type=resource_type,
                profiles=profiles,
                describedby=entry.describedby,
                release_doi=entry.release_doi,
                status=entry.status,
                default_format=default_format,
                auto_transcode=should_transcode,
                primary_files=primary_files,
                staged_files=staged_files,
                generated_files=generated_files,
                content_hash=content_hash,
            )
        )

    return collection_cfg, discovered
