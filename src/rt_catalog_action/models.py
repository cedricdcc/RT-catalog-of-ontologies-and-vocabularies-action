"""Typed data models for the RT Catalog GitHub Action."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class BuildConfig:
    """Configuration options for building and publishing the RT catalog."""

    w3id_prefix: str
    artifact_base_url: str
    pid_base_url: str = "https://w3id.org"
    manifest_path: Path | None = Path(".rt-manifest.yaml")
    source_root: Path = Path(".")
    auto_transcode: bool = False
    transcode_formats: list[str] = field(default_factory=lambda: ["ttl", "jsonld", "rdf"])
    linkset_formats: str = "json"  # json | txt | both
    publish_api_catalog: bool = True
    previous_version_source: str = "gh-pages"  # gh-pages | github-release | url | local | none
    previous_version_local_dir: Path | None = None
    allow_overwrite: bool = False
    output_dir: Path = Path("dist")
    nginx_conf_dir: str = "conf.d/repos"
    nginx_resolver: str = "1.1.1.1 8.8.8.8 valid=300s"
    validate_nginx: bool = True
    w3id_repo_owner: str = ""
    w3id_repo_name: str = "w3id.org"
    w3id_repo_token: str = ""
    w3id_update_mode: str = "pr"  # pr | push | artifact-only
    repo_name: str = ""
    publish_gh_pages: bool = False
    gh_pages_branch: str = "gh-pages"
    publish_release_archive: bool = False
    release_tag: str = "rt-catalog-latest"
    github_token: str = ""
    git_tag: str = ""


@dataclass
class ResourceManifestEntry:
    """A single ontology or vocabulary entry declared in .rt-manifest.yaml."""

    id: str
    source_dir: str
    version_source: str | None = None
    default_format: str | None = None
    profiles: list[str] = field(default_factory=list)
    describedby: str | None = None
    release_doi: str | None = None
    status: str = "active"
    title: str | None = None
    description: str | None = None
    license: str | None = None
    auto_transcode: bool | None = None


@dataclass
class CollectionConfig:
    """Collection-level metadata for the catalog."""

    title: str = "Semantic Artefacts Catalog"
    description: str = "Versioned ontologies and vocabularies published with Radical Transparency linksets and DCAT metadata."
    publish_api_catalog: bool = True
    profiles: list[str] = field(default_factory=list)


@dataclass
class Manifest:
    """Parsed .rt-manifest.yaml structure."""

    collection: CollectionConfig = field(default_factory=CollectionConfig)
    resources: list[ResourceManifestEntry] = field(default_factory=list)


@dataclass
class DiscoveredResource:
    """Validated ontology or vocabulary ready for version merging."""

    id: str
    source_dir: Path
    version: str
    title: str
    description: str
    license: str | None
    creators: list[str]
    publishers: list[str]
    resource_type: str  # owl:Ontology | skos:ConceptScheme | dcat:Dataset
    profiles: list[str]
    describedby: str | None
    release_doi: str | None
    status: str
    default_format: str
    auto_transcode: bool
    # Maps canonical media_type -> staged filename (e.g., "text/turtle" -> "marine-onto.ttl")
    primary_files: dict[str, Path]
    # Relative staged path -> source Path (includes normalized primary files + extra files)
    staged_files: dict[str, Path]
    # Generated transcoded content (relative staged path -> utf-8 bytes)
    generated_files: dict[str, bytes]
    content_hash: str


@dataclass
class VersionRecord:
    """Immutable metadata record for a published version of a resource."""

    version: str
    issued: str
    predecessor: str | None
    content_hash: str
    formats: dict[str, str]  # media_type -> filename (relative to <id>/<version>/)
    files: list[str]  # all relative filenames inside <id>/<version>/
    profiles: list[str] = field(default_factory=list)
    describedby: str | None = None
    release_doi: str | None = None
    title: str = ""
    description: str = ""
    license: str | None = None
    creators: list[str] = field(default_factory=list)
    publishers: list[str] = field(default_factory=list)
    resource_type: str = "http://www.w3.org/2002/07/owl#Ontology"
    status: str = "active"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VersionRecord:
        return cls(
            version=data["version"],
            issued=data["issued"],
            predecessor=data.get("predecessor"),
            content_hash=data["content_hash"],
            formats=dict(data.get("formats", {})),
            files=list(data.get("files", [])),
            profiles=list(data.get("profiles", [])),
            describedby=data.get("describedby"),
            release_doi=data.get("release_doi"),
            title=data.get("title", ""),
            description=data.get("description", ""),
            license=data.get("license"),
            creators=list(data.get("creators", [])),
            publishers=list(data.get("publishers", [])),
            resource_type=data.get("resource_type", "http://www.w3.org/2002/07/owl#Ontology"),
            status=data.get("status", "active"),
        )


@dataclass
class ResourceState:
    """State for a single ontology or vocabulary across all published versions."""

    id: str
    latest_version: str
    status: str = "active"
    default_format: str = "text/turtle"
    versions: list[VersionRecord] = field(default_factory=list)

    def get_version(self, version: str) -> VersionRecord | None:
        for v in self.versions:
            if v.version == version:
                return v
        return None

    def latest_record(self) -> VersionRecord | None:
        return self.get_version(self.latest_version)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "latest_version": self.latest_version,
            "status": self.status,
            "default_format": self.default_format,
            "versions": [v.to_dict() for v in self.versions],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ResourceState:
        return cls(
            id=data["id"],
            latest_version=data["latest_version"],
            status=data.get("status", "active"),
            default_format=data.get("default_format", "text/turtle"),
            versions=[VersionRecord.from_dict(v) for v in data.get("versions", [])],
        )


@dataclass
class CatalogState:
    """Persisted state file (`rt-state.json`) capturing all resources and immutable versions."""

    w3id_prefix: str
    pid_base_url: str
    artifact_base_url: str
    title: str = "Semantic Artefacts Catalog"
    description: str = ""
    updated_at: str = ""
    schema_version: str = "1"
    resources: dict[str, ResourceState] = field(default_factory=dict)

    @property
    def pid_root(self) -> str:
        return f"{self.pid_base_url.rstrip('/')}/{self.w3id_prefix.strip('/')}"

    @property
    def artifact_root(self) -> str:
        return self.artifact_base_url.rstrip("/")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "w3id_prefix": self.w3id_prefix,
            "pid_base_url": self.pid_base_url,
            "artifact_base_url": self.artifact_base_url,
            "title": self.title,
            "description": self.description,
            "updated_at": self.updated_at,
            "resources": {
                k: self.resources[k].to_dict() for k in sorted(self.resources.keys())
            },
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CatalogState:
        resources = {
            k: ResourceState.from_dict(v)
            for k, v in data.get("resources", {}).items()
        }
        return cls(
            schema_version=str(data.get("schema_version", "1")),
            w3id_prefix=data["w3id_prefix"],
            pid_base_url=data.get("pid_base_url", "https://w3id.org"),
            artifact_base_url=data["artifact_base_url"],
            title=data.get("title", "Semantic Artefacts Catalog"),
            description=data.get("description", ""),
            updated_at=data.get("updated_at", ""),
            resources=resources,
        )
