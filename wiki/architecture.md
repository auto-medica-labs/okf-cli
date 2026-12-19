# Architecture

## Runtime shape

`okf-cli` has a three-layer architecture:

- **CLI layer** (`src/okf/cli.py`) — Typer app creation, command registration, `--version` callback.
- **API layer** (`src/okf/api.py`) — programmatic Python functions, all business logic lives here.
- **Core layer** (`src/okf/core.py`) — shared parsing, formatting, conformance helpers.
- **Command wrappers** (`src/okf/commands/`) — thin IO/error bridges from CLI args to API calls. `serve_mcp.py` is the optional FastMCP adapter for read-only MCP access over Streamable HTTP.

Why this split: the API layer is the canonical home for all logic. Commands handle only Typer argument parsing, error display, and exit codes. `core.py` holds pure parsing / formatting / conformance logic, but also instantiates shared rich `Console` singletons at import for output (used by `cli.py` and `commands/*`).

## Key modules

### `src/okf/api.py` — programmatic API

Public functions and return types:

| Function                                                                 | Returns          | Key behavior                                                                                                                                   |
| ------------------------------------------------------------------------ | ---------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `bundle(input_dir, output_dir, *, default_type, force, strict, dry_run)` | `BundleResult`   | Full bundle pipeline with link checking, `.okfignore`, `AGENTS.md` generation; `dry_run` validates and reports without writing                 |
| `convert_file(input_file, output_file, type_)`                           | `BundleResult`   | Convert single markdown file to OKF concept (`generated` from mtime)                                                                           |
| `convert_content(content, output_file, type_)`                           | `BundleResult`   | Convert raw markdown string to OKF concept (no `generated` block)                                                                              |
| `list_concepts(bundle_dir)`                                              | `list[str]`      | Conformance-gated concept ID listing                                                                                                           |
| `list_entries(bundle_dir)`                                               | `list[dict]`     | Conformance-gated concept metadata (id, type, title, description)                                                                              |
| `list_details(bundle_dir, *, current_only, status, include_frontmatter)` | `list[dict]`     | Concept listing with computed trust, freshness, and lifecycle metadata                                                                         |
| `show_concept(bundle_dir, concept_id, *, section, now)`                  | `ConceptContent` | Conformance-gated concept read with graph links, computed §5 signals, and attestability for computations                                       |
| `search(bundle_dir, query, *, type_, filters, limit, current_only, status, now)` | `list[dict]` | One-shot `Bundle.search`; best match first, with computed signals                                                                       |
| `computation(bundle_dir, concept_id)`                                    | `Computation`    | Locate inline or file-backed computation code; never executes it                                                                              |
| `write_concept(bundle_dir, concept_id, frontmatter, body)`               | `Path`           | Atomic write of one concept exactly as given (keeps `type`/`generated`); validates first; does not touch `index.md`                            |
| `validate_concept(frontmatter, body)`                                    | `ValidateResult` | §11 check of one concept, including a YAML round trip of the frontmatter                                                                       |
| `reindex(bundle_dir)`                                                    | `BundleResult`   | Rebuild `index.md` from disk; stale indexes are emptied, never deleted; `files_written` counts files written, `warnings` names emptied indexes |
| `validate(bundle_dir)`                                                   | `ValidateResult` | Conformance check with `.ok` property                                                                                                          |

`Bundle` is the loaded form for callers that read a bundle repeatedly (programs, the MCP server):

| Member                                    | Behavior                                                                                                                                                                                                                                                                                                     |
| ----------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `Bundle.open(bundle_dir)`                 | One conformance pass; indexes every concept's frontmatter in memory. Raises `ValueError` if non-conformant.                                                                                                                                                                                                  |
| `refresh()`                               | Re-reads only files added/removed/changed (stamp = mtime, size, inode); failure leaves the previous state untouched; returns whether anything changed                                                                                                                                                        |
| `ids()`, `entries()`                      | Same results and order as `list_concepts` / `list_entries`, served from memory                                                                                                                                                                                                                               |
| `details(*, now, current_only, status, include_frontmatter)` | Computed §5 metadata for every concept; optional lifecycle filters and complete frontmatter |
| `search(query, *, type_, filters, limit, current_only, status, now)` | Word-substring match over ID and frontmatter strings; returns computed §5 signals and can filter unknown statuses as non-current |
| `read(concept_id, *, section, now)`       | Reads the file from disk; returns normalized `id`, graph `links`, and computed §5 signals                                                                                                               |
| `computation(concept_id)`                 | Returns runtime, normalized parameters, inline/file text and path, executor, attester, warnings, and `attestable`; never executes code |
| `listdir(directory)`                      | `{path, concepts, directories}` from memory, bundle-relative; dot segments normalized; escapes rejected                                                                                                                                                                                                      |
| `browse(directory)`                       | The directory's `index.md` when present, else the same listing generated from memory                                                                                                                                                                                                                         |
| `write(concept_id, frontmatter, body)`    | `write_concept` then `refresh()`                                                                                                                                                                                                                                                                             |

`list_concepts`, `list_entries`, `show_concept` and `search` are thin wrappers that open a `Bundle` per call.

Internal helpers (not public API): `_iter_links`, `_is_md_target`, `_load_okfignore`, `_is_ignored`, `_generate_indexes`, `_index_texts`, `_merge_input_frontmatter`, `_write_concept`, `_concept_file`, `_section_lines`, `_search_document`.

### `src/okf/core.py` — shared utilities

- `RESERVED` — filenames `bundle` skips: `index.md`, `log.md`.
- `SPEC_RESERVED` — spec-level reserved names: `index.md`, `log.md`.
- `OKF_VERSION` — the OKF version the producer declares (`"0.3"`).
- `check_file(rel, text)` — returns a `FileCheck` (`errors`, `warnings`,
  `frontmatter`, `is_concept`); non-concept `.md` files only warn.
- `iter_concept_candidates(root)` — the one bundle scan: every `.md` file
  under the root, excluding dot-paths and symlinks that resolve outside it.
- `iter_markdown_links(text)` — CommonMark inline and reference-style links;
  links inside code and autolinks are ignored.
- `build_frontmatter(type_, title, description, generated, extras)` — YAML
  frontmatter rendered with `yaml.safe_dump`; `extras` are producer-defined
  keys preserved from input frontmatter.
- `parse_md(text)` — extracts title/description/body; strict first, lenient fallback.
- `parse_md_with_frontmatter(text, strict=False)` — parses exact YAML delimiters
  with YAML 1.2 core scalar handling, native timestamp parsing, and duplicate-key
  detection, then extracts title/description/body; malformed frontmatter falls
  back (normal) or raises (`strict`).
- `parse_frontmatter(text)` — parses exact YAML frontmatter; duplicate keys
  raise a dedicated error.
- `dump_frontmatter(data)` — renders a frontmatter mapping as a `---` block,
  `type`/`title`/`description` first, other keys in the mapping's order.
- `check_file(rel, text)` — §3.2/§8/§9 rules for one file; returns a
  `FileCheck` (errors and warnings without a path prefix, parsed frontmatter,
  `is_concept`). Shared by `check_conformance`, `Bundle`, and
  `validate_concept` (which keeps the writer-only `type` requirement).
- `check_conformance(directory)` — validates OKF v0.3 §11, returns
  `(errors, warnings)`.
- `resolve_uri_ref(current_rel, value)` — the §6 resolver shared by links and
  path fields; percent-decodes, resolves root- or file-relative, rejects
  escapes, returns `None` for external values.
- `resolve_path_field(current_rel, value)` — §6.2 resolver; scope descriptors
  (values with whitespace) are not paths.
- `iter_path_fields(frontmatter)` — every §6.2 path field, as
  `(field name, value)`.
- `parse_okf_version(value)` / `allows_root_fallback(version)` — parse the
  root `index.md` version and gate the §12.1 fallback to `0.2` or earlier (or
  no declared version).
- `parse_timestamp`, `trust_tier`, `freshness`, and `lifecycle` — shared §5
  provenance, trust, freshness, and lifecycle calculations.

### Command wrappers (`src/okf/commands/`)

Each file imports from `okf.api` and calls the corresponding function, translating exceptions to Typer exit codes. No business logic.

## Command execution flow

### `okf bundle` (via `api.bundle()`)

1. Read source directory + optional `.okfignore` (`_load_okfignore`).
1. Walk `*.md`, skipping reserved names and ignored paths.
1. Parse each markdown file via `parse_md_with_frontmatter` (strict first on the
   frontmatter block, then `parse_md` on the stripped body).
1. Scan markdown body links via `_iter_links` / `resolve_uri_ref` — warns on missing or out-of-bundle targets; `--strict` makes these fatal (even during `--dry-run`). A source declares no version, so the §12.1 root fallback may apply.
1. If `dry_run=True`, skip all writes: no concept files, no `index.md` files, and no `AGENTS.md`. The result still reports planned `files_written` and any warnings/errors.
1. Merge input frontmatter with bundler-derived fields via `_merge_input_frontmatter`.
1. Build YAML frontmatter via `build_frontmatter`.
1. Write transformed files and generate `index.md` per directory.
1. Write `AGENTS.md` at output root with navigation guidance for the knowledge base (skipped when `--strict` is used).

### `okf validate` (via `api.validate()`)

1. Ensure target directory exists and has markdown files.
1. Call `check_conformance` once.
1. Return `ValidateResult` with file count, errors, and warnings.

### `okf reindex` (via `api.reindex()`)

1. Call `list_entries()` — which runs the conformance gate and raises `ValueError` on a non-conformant bundle.
1. Rebuild `(concept_id, metadata)` pairs from the parsed frontmatter.
1. Call `_generate_indexes(..., overwrite=True)` to rewrite every `index.md` from scratch.

`_generate_indexes` keeps any existing index file unless `overwrite=True`; `reindex()` is the only caller that opts in. Rewriting the listings is what makes `reindex()` safe to run after concepts or directories were deleted: indexes that no concept feeds anymore are **emptied** in place (the root keeps any existing frontmatter; subdirectory indexes become empty files), the emptied paths are named in `result.warnings`, and `files_written` counts them. Reindexing never changes or adds a version declaration, and it ignores indexes that are symlinks outside the bundle. Files are never deleted. `bundle()` uses the non-overwriting path against a fresh staging directory. The run is idempotent: a second `reindex()` against a clean bundle reports no emptied files.

### `okf list` and `okf read` (via `api.list_details()` / `api.show_concept()`)

`okf list` renders metadata returned by `api.list_details()` as a Rich table
(ID, type, title, description, status). `--current` filters to stable concepts;
`--json` emits full frontmatter and computed metadata. `okf read` looks up a
single concept by ID and prints trust, freshness, lifecycle status, and a
resolved replacement path when present. Attested Computation concepts also
show whether their runtime, attester resource, and computation are all present.

Both reading paths open a `Bundle`, which runs conformance first. If the directory is non-conformant, they raise `ValueError`.

Reason: reading APIs should not return misleading data from broken bundles.

### `okf serve-mcp`

The command opens a `Bundle` once (refusing non-conformant bundles) and hands it to `_create_server`. Every tool (`list_concepts`, `search`, `browse`, `read_concept`) calls `refresh()` first, so files another process added, changed or removed are served on the next call. Tools are annotated `readOnlyHint`. `browse` returns `Bundle.listdir()` — bundle-relative concept IDs and directory paths agents can feed straight back to the tools. `read_concept` accepts `section` and the optional `include_frontmatter` flag (false by default); it returns the normalized `id`, body, graph `links`, computed trust/freshness/lifecycle signals, and computation attestability when relevant. It includes JSON-safe frontmatter only when requested. Server instructions are a fixed tool guide plus, when present, the bundle's `AGENTS.md` behind a note that maps its "read index.md" advice to `browse`. A bundle that breaks while served makes tool calls fail with a `ToolError` carrying the conformance message rather than serving stale data.

## Shared invariants

- Reserved filename handling:
  - `index.md` and `log.md` are reserved at every level (`RESERVED` and
    `SPEC_RESERVED`).
  - `README.md` and `AGENTS.md` are ordinary files. A `.md` file is a concept
    only when its frontmatter has a non-empty string `type`; otherwise it is a
    non-concept that produces a warning, never a conformance error.
- `.okfignore` matching is exact-path or folder-prefix (`_is_ignored`); folder
  entries may be written as `dir/`, `dir/*`, or `dir/**` and all normalize to
  `dir/`.
- Non-UTF-8 markdown is a conformance error.
- The only bundle-invalidating errors are an unparseable YAML frontmatter block
  and a reserved file that violates §8/§9.
- Bundling preserves arbitrary producer-defined frontmatter keys; only `type`,
  `generated`, and `okf_version` are overwritten or dropped.
- The bundle scan (`iter_concept_candidates`) excludes dot-paths and symlinks
  that resolve outside the bundle root, for both validation and `Bundle`.

Source: `src/okf/core.py` (constants), `src/okf/api.py` (enforcement).

## Evolution notes (from git history)

Major behavior shifts:

- project started bundling-focused, then added `validate`/`list`/`read` workflow;
- frontmatter parsing/conformance matured to real YAML parsing and shared conformance gating;
- markdown parsing in bundling became lenient to tolerate imperfect source docs;
- `.okfignore` added to allow selective exclusions without moving/deleting source files;
- single-file conversion (`convert_file`, `convert_content`) added for programmatic use without full directory bundling;
- `bundle()` internal logic refactored to use shared `_write_concept` helper.
- Bundler learned to detect and merge pre-existing YAML frontmatter in source
  markdown, preserving producer-defined fields while still setting `type` and
  `generated` itself.

Evidence: `git log -- src/okf/core.py`, `git log -- src/okf/commands/bundle.py`, top-level `git log --oneline`.

## Extension points

- New API function: add to `src/okf/api.py` with typed return, add tests in `tests/test_api.py`.
- New command: add thin wrapper in `src/okf/commands/`, register in `src/okf/cli.py`, add CLI tests in `tests/test_cli.py`.
- New conformance rule: implement in `check_file` (`src/okf/core.py`) so `check_conformance`, `Bundle` and `validate_concept` all enforce it; update API/validate expectations.
- New metadata field support: no schema migration required; parser already tolerates extra YAML keys.
