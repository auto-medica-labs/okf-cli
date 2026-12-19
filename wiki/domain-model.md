# Domain model

## What repo models

This repository models an **OKF knowledge bundle pipeline**:

- input domain: plain markdown knowledge notes;
- canonical output domain: OKF concept documents with YAML frontmatter + directory `index.md` files;
- reader domain: concept ID listing and retrieval from conformant bundles.

Spec anchor: `SPEC/OKF_SPEC_V0_3.md`.

## Key entities

### Concept document

Markdown file with YAML frontmatter at top:

- concept definition: `.md`, not reserved, and frontmatter has a non-empty
  string `type`; files without it are skipped and only warn
- optional but common: `title`, `description`, `generated`, plus arbitrary producer-defined keys

The bundler can also start from plain markdown that already contains a YAML
frontmatter block. In that case it parses the existing frontmatter and merges
it into the output concept rather than overwriting it.

Implementation: `parse_frontmatter`, `parse_md_with_frontmatter`,
`check_conformance` in `src/okf/core.py`. API returns parsed data via
`ConceptContent` dataclass.

### Concept ID

Bundle-relative path without `.md` suffix.

- Example: `tables/orders.md` -> `tables/orders`.

Implementation: `api.list_concepts()`, `api.show_concept()` in `src/okf/api.py`.

### Result types (API)

`src/okf/api.py` defines typed return values:

- `BundleResult` — `files_written`, `output_dir`, `warnings`, `errors`
- `ValidateResult` — `total_files`, `errors`, `warnings`, `ok` (property)
- `ConceptContent` — `frontmatter` (dict), `body`, `raw`, `id` (normalized),
  `links` (bundle-local edges), and computed `trust`, `fresh`, `status`, and
  `superseded_by` signals; Attested Computation concepts also expose
  `attestable`
- `Computation` — an Attested Computation contract with `runtime`, normalized
  `parameters`, located `text`/`path`, `executor`, `attester`, `attestable`,
  and non-blocking `warnings`; computation code is never executed

### Reserved filenames

- Reserved at every level: `index.md`, `log.md` (`RESERVED` and
  `SPEC_RESERVED`).
- `README.md`, `AGENTS.md`, `CONTRIBUTING.md`, and `SKILL.md` are ordinary
  files. They are non-concepts unless they declare a non-empty `type`.
- A non-concept `.md` file produces a warning; it never makes the bundle
  non-conformant. The bundler turns ordinary plain-markdown inputs into
  concepts by adding a `type`, including a source `README.md` or `AGENTS.md`.

Implementation: `src/okf/core.py` + command logic.

## Parsing rules (bundle input)

`parse_md` tries strict parse then lenient fallback.

Strict (`_parse_strict`):

1. first line must be `# Title`
1. then a `>` description block
1. remaining content is body

Lenient (`_parse_lenient`):

- title from line 1 only if present;
- description synthesized from first 80 chars of collapsed body;
- never raises errors.

Why it exists: tolerate real-world docs that are not perfectly formatted while still producing usable bundles.

Source: `src/okf/core.py`.

## Frontmatter merging (bundle input)

`parse_md_with_frontmatter(text, strict=False)` detects an exact `---` opening
line and exact closing line before parsing YAML and extracting the body.
Frontmatter uses YAML 1.2 core scalar rules, preserves native timestamps, and
reports duplicate keys distinctly. Normal mode falls back on malformed input;
strict mode raises.

Conflict resolution when writing the output concept:

| Field                   | Source of truth                        | Rationale                                                                               |
| ----------------------- | -------------------------------------- | --------------------------------------------------------------------------------------- |
| `type`                  | CLI `--default-type` or directory name | Bundler categorizes the concept.                                                        |
| `generated`             | Bundler                                | Records that `okf-cli` produced this wrapper; upstream provenance belongs in `sources`. |
| `title` / `description` | Input frontmatter > parsed body        | Author-set value wins.                                                                  |
| `okf_version`           | Dropped                                | Only allowed in bundle-root `index.md`.                                                 |
| Everything else         | Input frontmatter                      | Bundler cannot infer producer-defined fields.                                           |

All other keys are preserved dynamically — there is no hardcoded allow-list.
This matches §4.1 of the spec: “Producers MAY include any additional keys.
Consumers SHOULD preserve unknown keys when round-tripping.”

Malformed frontmatter:

- Normal mode: falls back to treating the whole file as plain markdown.
- `--strict` mode: raises an error and stops the bundle.

Source: `src/okf/core.py::parse_md_with_frontmatter`,
`src/okf/api.py::_merge_input_frontmatter`.

## Link and path-field resolution (§6)

`core.resolve_uri_ref(current_rel, value)` is the one resolver for a link
target or a path field. It percent-decodes the value, treats a leading `/` as
bundle-root-relative and anything else as file-relative, keeps comparisons
case-sensitive, and returns `None` for values that escape the bundle root or
are external (URI scheme, protocol-relative, fragment-only, empty).

`core.resolve_path_field(current_rel, value)` adds the §6.2 rule: a value with
whitespace is a scope descriptor (for example `all queries in project X`), not
a path, and resolves to `None` without being an error.

`core.iter_path_fields(frontmatter)` yields every §6.2 field: `resource`,
`sources[].resource`, `computation`, `executor.resource`,
`attester.resource`, and `superseded_by`. A bare mapping where a list is
expected counts as a one-item list.

`bundle` scans markdown body links for local `.md` targets before writing
output:

- `_iter_links(text)` extracts `[text](target)` via regex.
- `resolve_uri_ref` resolves targets; non-`.md` targets are ignored.
- Ignored: external URLs, fragment-only links, directory links.
- Default mode: warnings for missing targets or targets resolving outside bundle.
- `--strict`: turns warnings into fatal exit and skips `AGENTS.md` generation.
- A source with no declared version may resolve a relative path from the
  bundle root when it misses from its own directory (§12.1).
- Generated `index.md` files count as valid link targets.

Source: `src/okf/core.py` (`resolve_uri_ref`, `resolve_path_field`,
`iter_path_fields`) and `src/okf/api.py` (`_iter_links`).

## Bundle graph (§6.4)

`Bundle.read()` returns both kinds of edge in `ConceptContent.links`:

- a body link to a bundle concept, tagged `kind: "link"`;
- a §6.2 path field that names a markdown concept, tagged
  `kind: "path_field"` with the source key in `field`.

Both carry the target as written, an `id`, and `exists` (false for a target
that is not in the bundle; a broken edge is never an error). For a markdown
target the `id` is the concept ID to follow; a path field may name another
asset, whose resolved path is the `id` and whose `exists` reports whether the
file is in the bundle. Reserved files and out-of-root values are omitted.

## `.okfignore` model (bundle-only)

- file location: `<input-dir>/.okfignore`
- syntax: one bundle-relative markdown path or folder per line
- ignores blank lines and `#` comments
- non-UTF-8 `.okfignore` fails bundling

Two entry forms, matched by `_is_ignored`:

| Entry form             | Matches                                     |
| ---------------------- | ------------------------------------------- |
| `tables/orders.md`     | that exact bundle-relative path only        |
| `tables/partitions/`   | every `.md` under that folder, at any depth |
| `tables/partitions/*`  | same as above (`/*` normalized away)        |
| `tables/partitions/**` | same as above (`/**` normalized away)       |

Why the normalization: `_load_okfignore` rewrites a trailing `/*` or `/**` to
`/`, so all three folder spellings collapse to one prefix rule. Folder
matching is a pure string prefix test, so `tables/partitions/` matches
`tables/partitions/2026/jan/january.md` but not a sibling file named
`tables/partitions.md`.

There is still no negation (`!`) support, and a bare `*` inside a segment
(e.g. `tables/*.md`) is not a wildcard — it is only special as the final
`/*` or `/**` suffix.

Source: `_load_okfignore`, `_is_ignored` in `src/okf/api.py`; example file: `example/.okfignore`.

## Bundle output artifacts

Each bundle run produces:

- concept `.md` files with YAML frontmatter
- `index.md` per directory listing contents and subdirs
- `AGENTS.md` at output root: navigation guide for AI agents and humans (references `index.md`, explains frontmatter and cross-links); omitted in `--strict` mode

`index.md` files are derived data — they are regenerated from the concept files
present on disk, not treated as authored content. `reindex()` rebuilds them in
place — rewriting indexes whose concepts remain and emptying indexes left
behind by removed concepts or directories, so a stale index never references a
deleted concept — which is how a bundle stays navigable after concepts are
added or removed directly (e.g. via `write_concept` or `convert_content`)
rather than through a full `bundle()` run. The bundle-root `index.md` keeps
its existing frontmatter across a reindex, including the declared version or
lack of one. Emptied files are reported in `result.warnings`.

Implementation: `api.Bundle` (shared loader/conformance state), `api.reindex`.

Source: `src/okf/api.py` (`_write_concept`, `_generate_indexes`, `bundle`, `reindex`).

## Conformance rules enforced

`check_conformance` enforces bundle constraints:

1. each frontmatter block must parse as a YAML mapping (unparseable is an error);
1. non-reserved markdown without frontmatter or without a non-empty string
   `type` is not a concept: it warns and is skipped;
1. `index.md` and `log.md` structure rules:
   - non-root `index.md` must not have frontmatter (reported as an error and a
     warning);
   - root `index.md` may have `okf_version`, `title`, `description`, `license`,
     and extension keys (invalid value shapes are errors; newer versions warn);
   - index bodies warn on content other than headings/link entries;
   - `log.md` must not have frontmatter; date-like headings must use
     `YYYY-MM-DD`;
1. markdown files must be UTF-8;
1. dot-paths and symlinks that resolve outside the bundle root are ignored.

Source: `src/okf/core.py`; behavior validated by `tests/test_api.py` (`TestValidate`) and `tests/test_cli.py`.

## Trust and freshness (§5)

`core.parse_timestamp()` accepts RFC 3339 date-times with offsets and
date-only values (start of day UTC), including YAML-native timestamps.
`core.trust_tier()` counts only current verification events, and
`core.freshness()` returns `fresh`, `stale`, `malformed`, or `None` when there
is no opinion. `core.lifecycle()` defaults missing/empty status to `stable`;
unknown statuses remain visible and are not treated as stable.

`Bundle.read()` and `Bundle.search()` compute these signals at call time.
`Bundle.search(current_only=True)` includes only stable concepts. `okf list`
shows status for all concepts by default; `--current` filters, and `--json`
includes the full frontmatter and computed signals.

## Attested computations (§10)

`type: Attested Computation` activates non-blocking shape warnings for
`runtime`, `parameters`, `executor`, and `attester`. `Bundle.computation(id)`
prefers a local `computation` file path; otherwise it returns the first fenced
block in the `Computation` section. It refuses paths outside the bundle and
does not run code. `attestable` is true only when runtime, an attester
resource, and computation text are present.
