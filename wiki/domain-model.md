# Domain model

## What repo models

This repository models an **OKF knowledge bundle pipeline**:

- input domain: plain markdown knowledge notes;
- canonical output domain: OKF concept documents with YAML frontmatter + directory `index.md` files;
- reader domain: concept ID listing and retrieval from conformant bundles.

Spec anchor: `SPEC/OKF_SPEC_V0_2.md`.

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
- `ConceptContent` — `frontmatter` (dict), `body`, `raw`, `id` (normalized), `links` (`{target, id, exists}` per bundle-local concept link in `body`)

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

`parse_md_with_frontmatter(text, strict=False)` detects a leading `---`/`---`
block and parses it as YAML before extracting the body via `parse_md()`.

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

## Link checking (bundle-only)

`bundle` scans markdown body links for local `.md` targets before writing output.

- `_iter_links(text)` extracts `[text](target)` via regex.
- `_resolve_md_target(current_rel, raw_target)` resolves to a bundle-relative POSIX path.
- Ignored: external URLs (`https:`, `mailto:`), fragment-only links (`#section`), directory links, non-`.md` targets.
- Default mode: warnings for missing targets or targets resolving outside bundle.
- `--strict`: turns warnings into fatal exit and skips `AGENTS.md` generation.
- Generated `index.md` files count as valid link targets.

Source: `src/okf/api.py` (`_iter_links`, `_resolve_md_target`).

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
its `okf_version` frontmatter across a reindex. Emptied files are reported in
`result.warnings`.

Implementation: `api.Bundle` (shared loader/conformance state), `api.reindex`.

Source: `src/okf/api.py` (`_write_concept`, `_generate_indexes`, `bundle`, `reindex`).

## Conformance rules enforced

`check_conformance` enforces bundle constraints:

1. each frontmatter block must parse as a YAML mapping (unparseable is an error);
1. non-reserved markdown without frontmatter or without a non-empty string
   `type` is not a concept: it warns and is skipped;
1. `index.md` and `log.md` structure rules:
   - non-root `index.md` must not have frontmatter;
   - root `index.md` may have `okf_version`, `title`, `description`, `license`,
     and extension keys (invalid value shapes are errors);
   - `log.md` must not have frontmatter;
1. markdown files must be UTF-8;
1. dot-paths and symlinks that resolve outside the bundle root are ignored.

Source: `src/okf/core.py`; behavior validated by `tests/test_api.py` (`TestValidate`) and `tests/test_cli.py`.
