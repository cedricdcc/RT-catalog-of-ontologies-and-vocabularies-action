# RT Catalog of Ontologies & Vocabularies Action

A Composite GitHub Action and Python toolkit that turns a repository of ontologies and vocabularies into a **Radical Transparency (RT)** compliant semantic artefacts catalog:

- **Strict validation**: Fails fast if any resource lacks a valid non-empty RDF representation or a valid HTML view.
- **Immutable multi-version bundling**: Accumulates historical releases (`<id>/<version>/`) from `gh-pages`, GitHub Releases, live `rt-state.json` URLs, or local directories while preserving older versions byte-for-byte.
- **RFC 9264 Linksets (`application/linkset+json` & `application/linkset`)**: Implements RT-P01 (`profile`), RT-P03 (`alternate`, `self`, `linkset`), RT-P04 (`cite-as`), RT-P09 (`latest-version`, `version-history`, `predecessor-version`), and RFC 6573 (`item`, `collection`).
- **DCAT v3 Catalog & Human Landing Page**: Emits `catalog.ttl`, `catalog.jsonld`, `catalog.rdf`, `catalog.html`, and `index.html` modeling `dcat:Catalog`, `dcat:DatasetSeries`, `dcat:Dataset`, and `dcat:Distribution`.
- **ResourceSync Sitemaps & API Catalog**: Generates `sitemap.xml` with `rs:ln` annotations (RT-P06, RT-P07) and RFC 9727 `/.well-known/api-catalog`.
- **Hybrid `w3id.org` Nginx Config**: Generates an isolated per-repo `.conf` using `303` content-negotiation redirects and `proxy_pass` routes for versioned files (guaranteed `Content-Type` and CORS/`Link` headers), validates syntax via `nginx -t`, and opens/updates a PR (or pushes directly) to your organization's `w3id.org` repository.

---

## Architecture Overview

```text
[1. Discover & Validate] ──▶ [2. Fetch & Merge Previous Versions] ──▶ [3. Build Linksets, DCAT & Sitemap]
                                                                                     │
[5. Open PR / Push to w3id.org] ◀── [4. Render & Validate nginx .conf] ◀─────────────┘
```

---

## Quick Start

1. Add ontologies/vocabularies to your repository (optionally with [`.rt-manifest.yaml`](examples/.rt-manifest.yaml)). Each resource directory **must** contain at least one valid RDF file (`.ttl`, `.jsonld`, `.rdf`, `.owl`, `.nt`) and one valid HTML file (`.html`, `.htm`).
2. Add a workflow (see [examples/workflow-example.yml](examples/workflow-example.yml)):

```yaml
- uses: cedricdcc/RT-catalog-of-ontologies-and-vocabularies-action@v0.1.0
  with:
    w3id_prefix: my-org/marine
    artifact_base_url: https://my-org.github.io/vocab-repo
    previous_version_source: url
    auto_transcode: "true"
    linkset_formats: both
    w3id_repo_token: ${{ secrets.W3ID_APP_TOKEN }}
    w3id_update_mode: pr
```

---

## Action Inputs

| Input | Required | Default | Description |
| --- | --- | --- | --- |
| `w3id_prefix` | Yes | — | Base path segment under `pid_base_url` (e.g., `my-org/marine`). |
| `artifact_base_url` | Yes | — | Public base URL where built artifacts are hosted. |
| `pid_base_url` | No | `https://w3id.org` | Base PID host URL. |
| `manifest_path` | No | `.rt-manifest.yaml` | Manifest path (falls back to auto-discovery if absent). |
| `source_root` | No | `.` | Root directory to scan for resources. |
| `auto_transcode` | No | `false` | Auto-generate missing RDF serializations from primary RDF. |
| `transcode_formats` | No | `ttl,jsonld,rdf` | Comma-separated formats generated when `auto_transcode` is `true`. |
| `linkset_formats` | No | `json` | `json`, `txt`, or `both`. |
| `publish_api_catalog` | No | `true` | Emit RFC 9727 `/.well-known/api-catalog`. |
| `previous_version_source` | No | `gh-pages` | `gh-pages`, `github-release`, `url`, `local`, or `none`. |
| `previous_version_local_dir` | No | `""` | Directory path when `previous_version_source` is `local`. |
| `allow_overwrite` | No | `false` | Allow overwriting an existing version if its content hash changed. |
| `output_dir` | No | `dist` | Output bundle directory. |
| `nginx_conf_dir` | No | `conf.d/repos` | Target directory in `w3id.org` repo for `<org>-<repo>.conf`. |
| `nginx_resolver` | No | `1.1.1.1 8.8.8.8 valid=300s` | Nginx `resolver` directive inside `proxy_pass` locations. |
| `validate_nginx` | No | `true` | Validate generated nginx snippet with `nginx -t` (local or Docker). |
| `w3id_repo_owner` | No | `""` | Org/owner of `w3id.org` repo (defaults to current repo owner). |
| `w3id_repo_name` | No | `w3id.org` | Name of the `w3id.org` repository. |
| `w3id_repo_token` | No | `""` | Token with `contents:write` and `pull_requests:write` on `w3id.org`. |
| `w3id_update_mode` | No | `pr` | `pr`, `push`, or `artifact-only`. |
| `publish_gh_pages` | No | `false` | Commit and push `output_dir` to `gh-pages`. |
| `gh_pages_branch` | No | `gh-pages` | Branch name for GitHub Pages publishing/lookup. |
| `publish_release_archive` | No | `false` | Upload `rt-catalog-bundle.tar.gz` to a GitHub Release. |
| `release_tag` | No | `rt-catalog-latest` | GitHub Release tag for persistent snapshot archives. |
| `upload_artifact` | No | `true` | Upload `output_dir` as a workflow artifact. |

## Action Outputs

| Output | Description |
| --- | --- |
| `dist_dir` | Built distribution directory path. |
| `nginx_conf_path` | Path to generated `<org>-<repo>.conf`. |
| `w3id_status` | `pr-created`, `pr-updated`, `pushed`, `unchanged`, or `artifact-only`. |
| `w3id_pr_url` | Pull Request URL in `w3id.org` (when applicable). |
| `resources_json` | JSON summary of resources and published versions. |

---

## `w3id.org` Main `nginx.conf` Prerequisites

Generated per-repo snippets (`conf.d/repos/<org>-<repo>.conf`) contain only `location` blocks so they can be included safely inside a `server {}` block. Your main `nginx.conf` should define the media types and `$negotiated_ext` map in `http {}` and include `conf.d/repos/*.conf;` inside `server {}`:

```nginx
http {
    types {
        application/linkset+json  linkset.json;
        application/linkset       linkset;
        text/turtle               ttl;
        application/ld+json       jsonld;
        application/rdf+xml       rdf owl;
        application/n-triples     nt;
        text/html                 html htm;
    }

    map $http_accept $negotiated_ext {
        default                     ".html";
        "~*text/turtle"             ".ttl";
        "~*application/ld\+json"    ".jsonld";
        "~*application/rdf\+xml"    ".rdf";
        "~*application/n-triples"   ".nt";
        "~*application/linkset\+json" ".linkset.json";
        "~*application/linkset"     ".linkset";
    }

    server {
        listen 443 ssl;
        server_name w3id.org;
        include conf.d/repos/*.conf;
    }
}
```

---

## Local Development & Testing

```bash
python -m venv .venv
source .venv/bin/activate  # On Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pytest -v
```
