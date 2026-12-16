# Testing OKF v0.3 behavior

## Test suite map

- API unit/integration tests: `tests/test_api.py`
  - `TestBundle` — bundling via `api.bundle()`, input frontmatter merging, link checking, `.okfignore`, lenient parsing, `AGENTS.md` generation
  - `TestListConcepts` — listing via `api.list_concepts()`, reserved file handling
  - `TestListEntries` — listing metadata via `api.list_entries()` (ID, type, title, description)
  - `TestShowConcept` — reading via `api.show_concept()`, path traversal guard
  - `TestValidate` — conformance checks via `api.validate()`, all §11 rule variants
  - `TestReindex` — index rebuild via `api.reindex()`: stale root/subdir indexes emptied and reported, new subdirs, idempotence, `okf_version` retention, non-conformant rejection
  - `TestBundleOpen` — `Bundle.open`, ordering parity with `list_*`, conformance gating, empty bundles; `refresh()` detects added/changed/removed files, a failed refresh keeps the previous state
  - `TestSearch` — word matching and ranking, Thai and symbol text, date/number scalar match, provenance plus `stale_after`/`superseded_by` excluded (`status` remains searchable), case-insensitive `type_` and `filters`, limit
  - `TestShowConcept` — concept lookup, conformance gating, path traversal protection, and rejection of non-concepts/dot-path files
  - `TestReadSection` — section extraction (nested headings kept, headings in code fences ignored, missing-section error), link-style IDs, unsafe/reserved IDs
  - `TestReadLinks` — resolved body links and §6.2 path-field edges, percent-decoding, dedup, `exists`, reserved/outside targets omitted, links scoped to the returned section, and §12.1 root fallback only for path fields in unversioned/older bundles
  - `TestTrustFreshnessLifecycle` — current verification tiers, freshness, unknown lifecycle status, and resolved replacements
  - `TestComputation` — inline/file locators, parameters, non-blocking contract warnings, and outside-root refusal
  - `TestListdir` / `TestBrowse` — concepts and subdirectories with full paths, dot-segment normalization, synthesized/preferred existing `index.md`, error cases
  - `TestValidateConcept` / `TestWriteConcept` — single-concept §11 checks, YAML round-trip validation, atomic write, unsafe/reserved IDs, `Bundle.write` refresh
  - `TestReindexStaleIndexes` — stale subdir/root indexes emptied and reported via `warnings`, `okf_version` retained
  - `TestWorkflow` — cross-command pipeline (bundle → validate/list/read)
  - `TestConvertFile` — single-file conversion via `api.convert_file()`, mtime `generated` block, input frontmatter preservation
  - `TestConvertContent` — raw markdown conversion via `api.convert_content()`, no `generated` block, input frontmatter preservation
- Core unit tests: `tests/test_core.py`
  - parsing helpers (`parse_md`, `parse_md_with_frontmatter`, `parse_frontmatter`)
  - exact delimiters, duplicate-key errors, YAML 1.2 core scalar resolution
    with timestamps, reserved index/log warnings, and newer-version warnings
  - frontmatter generation (`build_frontmatter`)
  - conformance engine (`check_conformance`)
  - §6 resolution (`resolve_uri_ref`, `resolve_path_field`, `iter_path_fields`) and §12.1 version gating
- CLI integration tests: `tests/test_cli.py`
  - exit codes and error message formatting for all commands
- MCP integration tests: `tests/test_mcp.py`
  - in-process MCP tool calls (`search`, date scalar matching, structured `browse`, `read_concept` with `section` and optional `include_frontmatter`, normalized `id` and resolved `links`, read-only annotations, files written after start), server instructions with/without `AGENTS.md` (and its index.md note), and `serve-mcp` Streamable HTTP launch configuration
  - Typer-specific behavior (argument parsing, `--force`, `--strict`, `--dry-run`)

## Run tests

```bash
uv run pytest -q
```

## Change-oriented guidance

### If editing `src/okf/api.py`

Run at minimum:

```bash
uv run pytest -q tests/test_api.py tests/test_cli.py
```

Reason: API functions are the business logic; CLI tests verify the wrapper layer.

### If editing `src/okf/core.py`

Run at minimum:

```bash
uv run pytest -q tests/test_core.py tests/test_api.py
```

Reason: core helpers are used by the API layer.

### If editing command wrappers (`src/okf/commands/*.py`)

Run at minimum:

```bash
uv run pytest -q tests/test_cli.py
```

Reason: commands are thin wrappers — CLI tests verify exit codes and error output.

### If editing CLI registration (`src/okf/cli.py`)

Run full suite:

```bash
uv run pytest -q
```

## Behaviors with dedicated regression coverage

- `.okfignore` parsing and skip semantics, including non-UTF-8 failure.
- `reindex` index regeneration: stale indexes emptied (never deleted) and reported in `result.warnings`, subdirs added to parent, idempotent re-runs, non-conformant bundles rejected.
- Lenient parsing fallback when strict markdown format is missing.
- Input frontmatter merging precedence: `type`/`generated` overwritten, `okf_version` dropped, input `title`/`description` override parsed body, malformed frontmatter fallback (normal) vs fatal (`--strict`).
- Reserved filename differences between bundling and spec conformance.
- Root `index.md` supports the optional bundle metadata keys plus extensions.
- Root `index.md` bundle metadata, newer-version best-effort warnings, index
  body structure warnings, and errors for malformed `log.md` date headings.
- The Appendix A worked example validates and reports the expected trust,
  freshness, and computation attestability signals.
- Trust tiers use only verification events current relative to `generated.at`;
  malformed freshness is never reported as fresh.
- Property-based core invariants run in `tests/test_core_properties.py`:
  supported frontmatter round-trips, URI resolution stays within the bundle,
  and very large version components do not crash validation.
- Attested Computation contracts warn rather than reject for malformed
  parameters and never execute located code.
- `list`/`read` hard failure on non-conformant bundles.
- `read` path traversal guard and rejection of non-concept/dot-path files.
- Link checking: `resolve_uri_ref` path resolution, `--strict` fatal mode, missing/out-of-bundle targets.
- Bundle-graph edges: body links (`kind: "link"`) and path fields (`kind: "path_field"` with `field`, including non-markdown assets), percent-decoded targets, missing targets as `exists: false`, and the §12.1 root fallback for path fields only in unversioned/older bundles.
- `--dry-run`: no files written, warnings still reported, `--force` does not alter existing output. A failed forced rebuild preserves the existing output.

Primary evidence: `tests/test_api.py`, `tests/test_core.py`, `tests/test_cli.py`.
