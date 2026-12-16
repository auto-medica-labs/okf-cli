# PLAN — Bring okf-cli to OKF v0.3

Status: P0–P4 complete
Spec anchor: `SPEC/OKF_SPEC_V0_3.md`
Supersedes the v0.2 anchor in `README.md`, `wiki/domain-model.md`, and command help text.

## 1. Goal

Make the tools correct in both directions under OKF v0.3:

1. **Consume** any bundle that conforms to v0.3 — do not reject valid input.
2. **Produce** bundles that declare and satisfy v0.3.
3. Add the v0.3 trust/freshness/lifecycle/attestation families as first-class data rather than opaque keys.

Before P0, a fully conformant v0.3 bundle (root `index.md` with `title`/`description`/`license`, a `README.md`, a `Metric` with `verified`/`sources`/`stale_after`, an `Attested Computation`) failed:

```
Error: README.md: missing or unparseable YAML frontmatter
Error: index.md: index.md frontmatter may only contain 'okf_version' (§11)
```

and `okf bundle` emits `okf_version: "0.2"`.

## 2. Principles

- **Separate bundle-invalidating errors from validator warnings.** v0.3 §11.1 only invalidates a bundle when a frontmatter block does not parse as a YAML mapping, or a reserved file violates §8/§9. Everything else is a warning or a skippable file.
- **A concept is defined by `type`, not by filename.** §3.2(1): `.md`, not reserved, frontmatter mapping with a non-empty string `type`.
- **One resolver for links and path fields.** §6 applies the same rules to both; percent-decoding and outside-root detection belong in one helper.
- **Never read outside the bundle root, never include dot-paths.** §3.2(4)(5), §11.2.
- **Keep the CLI thin.** All logic stays in `src/okf/core.py` / `src/okf/api.py`; commands only format results.
- **Do not weaken the write path.** `write_concept`/`validate_concept` may still require `type`; that is a producer contract, not bundle conformance.

## 3. Work phases

Each phase is independently shippable and gated by the full test suite.

### P0 — Conformance blockers (consume + produce valid bundles)

**Status: complete.** Appendix A validates with zero errors; `okf bundle` declares
`okf_version: "0.3"`; `reindex` preserves root metadata; dot-paths and escaping
symlinks are ignored. Full suite: 254 passed; `ruff check` and
`ruff format --check` clean.

Fix the reasons valid bundles are rejected and the version the producer writes.

- [x] Add `OKF_VERSION = "0.3"` in `core.py`; use it everywhere `"0.2"` is hard-coded (`api.py:227`, `api.py:259`).
- [x] **Non-concept `.md` files:** in `core.check_file` return them as *not a concept* with a warning, not an error:
  - no frontmatter → warn "not a concept (no frontmatter)";
  - frontmatter present but `type` missing/empty/non-string → warn "not a concept (no non-empty `type`)".
  - `check_conformance` puts these in `warnings`; `Bundle.refresh` skips them instead of raising.
- [x] **Bundle-root `index.md` metadata (§8.1):** allow `okf_version`, `title`, `description`, `license`, and extension keys (`x-*` / unknown). Reject only on invalid shape. Keep "non-root `index.md` has no frontmatter" and "`log.md` has no frontmatter".
- [x] **Remove the special-cased non-concept names.** `agents.md` becomes an ordinary non-concept `.md`; `readme.md` leaves `RESERVED` (keep `index.md`, `log.md`). A `README.md`/`AGENTS.md` that *does* declare a `type` is then a valid concept.
- [x] **Preserve root index frontmatter on regeneration (§8.1 MUST):** `_generate_indexes`/`reindex` merge the generated body with the existing root `index.md` frontmatter (drop only keys the generator owns). Never delete `title`/`description`/`license`. Update `_empty_index_text` to keep the existing frontmatter and `OKF_VERSION`.
- [x] **Bundle scan hygiene:** exclude dot-paths and symlinks that escape the bundle root in both `check_conformance` (`core.py:288`) and `Bundle.refresh` (`api.py:904`). Share one iterator, e.g. `core.iter_concept_candidates(root)`.
- [x] Update `check_file`/`check_conformance` docstrings and § references from v0.2 to v0.3.

Acceptance:

- The Appendix A bundle validates cleanly.
- `README.md`, `CONTRIBUTING.md`, `SKILL.md`, and any no-`type` `.md` produce warnings, not errors, and are not listed as concepts.
- A root `index.md` with `okf_version` + `title` + `description` + `license` validates.
- `reindex` on such a bundle preserves its metadata.
- `.hidden/*.md` and out-of-root symlinks are ignored.
- `okf bundle` output declares `okf_version: "0.3"`.

Tests: `tests/test_core.py` (`check_conformance` cases), `tests/test_api.py` (`TestValidate`, `TestReindex`, `TestBundleOpen`). Rewrite the assertions that encode v0.2 behavior: `test_core.py:260-272`, `test_api.py:1313-1320`, `test_api.py:1428-1437`, `test_api.py:2149-2159`.

### P1 — Resolution and the bundle graph

**Status: complete.** `core.resolve_uri_ref`/`resolve_path_field` share one
percent-decoding resolver; `ConceptContent.links` carries body links
(`kind: "link"`) and path-field edges (`kind: "path_field"` with `field`,
including non-markdown assets); search skips provenance/lifecycle keys; the
§12.1 root fallback is gated on the declared version. Full suite: 282 passed;
`ruff check` and `ruff format --check` clean.

- [x] Rewrite `_resolve_md_target` into `core.resolve_uri_ref(current_rel, value)`:
  - percent-decode (`urllib.parse.unquote`) before path resolution;
  - return `None` for schemes/fragments; classify root-relative (`/…`) vs file-relative;
  - reject results escaping the bundle root;
  - keep case-sensitive comparison.
- [x] Add `core.resolve_path_field(current_rel, value)` for §6.2 fields: `resource`, `sources[].resource`, `computation`, `executor.resource`, `attester.resource`, `superseded_by`. Scope descriptors (non-path strings) stay unresolvable and are not errors.
- [x] Build the §6.4 graph: `ConceptContent.links` gains path-field edges, each tagged `kind: "link" | "path_field"`, with the source field name. Keep the existing `{target, id, exists}` shape for body links (backward compatible).
- [x] Exclude provenance-shaped keys from search: extend `_PROVENANCE_KEYS` (`api.py:701`) with `sources`, `usage_window`, `stale_after`, `superseded_by`. Keep `status`/`tags` searchable.
- [x] Apply the §12.1 ≤0.2 fallback only when the bundle declares `okf_version` ≤ `0.2` or none: retry a non-`/` path from the bundle root. Detect the version from the root `index.md`.

Acceptance:

- `[x](my%20concept.md)` resolves to id `sub/my concept`, `exists: true`.
- `resource: /references/x.sql` and `superseded_by: /metrics/y.md` resolve and appear as graph edges.
- `sources[].resource` is not required to exist locally; a missing local target yields `exists: false`, never an error.
- Search no longer matches words that occur only in `sources` or `usage_window`.

Tests: new `tests/test_core.py` resolution cases; `tests/test_api.py` `TestReadLinks`, `TestSearch`.

### P2 — Provenance, trust, freshness, lifecycle (§5)

**Status: complete.** Added §5 timestamp/trust/freshness/lifecycle parsers and
exposed computed signals through API reads/search/details, `list`/`read`, and
MCP. `list --current` excludes all non-stable and unknown statuses; `list
--json` includes full frontmatter and computed metadata. Full suite: 304
passed; `ruff check` and `ruff format --check` clean.

- [x] `core.parse_timestamp(value) -> datetime | None` per §5: RFC 3339 date-time with offset, or `full-date` → start of that day UTC; accept YAML-native timestamps. Reject date-time without offset.
- [x] `core.trust_tier(fm, now) -> "unverified" | "machine-confirmed" | "human-reviewed"` per §5.3:
  - normalize a bare `verified` mapping to a one-item list;
  - ignore events missing `by` or `at`;
  - keep only *current* events (`at >= generated.at`, or `generated` absent);
  - `human:<id>` → human-reviewed; any other scheme → machine-confirmed.
- [x] `core.freshness(fm, now) -> "fresh" | "stale" | "malformed"` per §5.5; absent/null/empty = no opinion.
- [x] `core.lifecycle(fm) -> (status, superseded_by)` per §5.4: default `stable`; unknown status is **not** stable; resolve `superseded_by`.
- [x] Surface on `ConceptContent`: `trust`, `fresh`, `status`, `superseded_by` (computed at read time; `now` injectable for tests).
- [x] `okf list` gains `--current` (hide deprecated/non-stable), `--json` (full metadata), and a `Status` column; default shows everything so nothing silently disappears.
- [x] `Bundle.search` gains `current_only: bool = False` and a `status` filter that applies the unknown-status rule.
- [x] MCP `search`/`read_concept` expose the same fields; never present an unverified concept as verified.

Acceptance:

- Appendix A: `metrics/income-statement` → human-reviewed/fresh; `computations/profit` → machine-confirmed/stale; `revenue` → human-reviewed.
- A verification older than `generated.at` does not raise the tier.
- `stale_after: "not-a-date"` is reported malformed, never fresh.
- `status: weird` is excluded by `--current`.

Tests: new `tests/test_core.py` trust/timestamp cases; `tests/test_api.py`; `tests/test_mcp.py`.

### P3 — Attested computations (§10)

**Status: complete.** Attested Computation contracts now produce non-blocking
validation warnings for malformed fields. `Bundle.computation()` locates
inline or bundle-local code, refuses paths that escape the root, and reports
attestability without executing code. List/read/MCP also surface attestability
for computation concepts. Full suite: 314 passed; `ruff check` and
`ruff format --check` clean.

- [x] Recognize `type: Attested Computation`; validate the contract shape: `runtime` (required for this type), `parameters[]` entries require `name` + `type`, `required` defaults false; `executor`/`attester` shapes.
- [x] Implement the §10.3 computation locator:
  1. `computation` path present → that file (must exist and be inside the bundle);
  2. else first fenced code block under the `# Computation` section at any ATX level;
  3. else "missing".
- [x] `api.Bundle.computation(concept_id) -> Computation` exposing `runtime`, `parameters`, `text`/path, `executor`, `attester`, and `attestable: bool` (`runtime` and `attester` present, computation found).
- [x] Do **not** execute or attest. Only locate and report; never label a value "attested" without `runtime` + `attester` (§10.2).
- [x] `bundled`/`list`/`read` keep working for concepts that merely link to a computation.

Acceptance:

- Inline and `computation:`-file variants both resolve.
- Missing `runtime` or `attester` → `attestable: false`, no error.
- A computation file outside the bundle root is refused.
- Parameters with a missing `name`/`type` produce a warning, not a rejection.

Tests: new `tests/test_api.py` `TestComputation`; fixture bundle under `tests/` or `tmp_path`.

### P4 — Frontmatter precision, versioning, docs

**Status: complete.** Frontmatter parsing now enforces exact delimiters, detects
duplicate keys, and uses YAML 1.2 core scalar rules while retaining native
timestamp parsing. Newer declared versions are accepted with warnings; reserved
index/log structure is checked. The Appendix A worked example is covered by an
end-to-end fixture. User-facing docs anchor to the v0.3 spec.

- [x] Delimiter rules per §4: opening line must be exactly `---` (reject `----`/`---foo`); closing line exactly `---` (stop using `.strip()`), in `parse_frontmatter` and `parse_md_with_frontmatter`.
- [x] Duplicate keys: detect and reject in `parse_frontmatter` (consumers MAY reject); add a dedicated error message.
- [x] Prefer YAML 1.2 core semantics: guard against `safe_load` turning `yes`/`no`/`on`/`off` into booleans where the spec wants quoted scalars; document the `safe_load` limitation or add a 1.2-core loader. Do not regress timestamp parsing.
- [x] Validate `okf_version` shape (quoted string / `x.y`), and warn on versions newer than 0.3 without refusing (§12).
- [x] Validate reserved file structure: `log.md` date headings are `YYYY-MM-DD` (§9); `index.md` sections contain only entries/links (warn on unexpected frontmatter in non-root indexes).
- [x] Update all version references: `commands/validate.py:11-14`, `api.py:1311/1392`, `README.md:56/131`, `wiki/domain-model.md:11`, `wiki/testing.md`, `AGENTS.md` if needed.
- [x] Add `SPEC/OKF_SPEC_V0_3.md` as the canonical link in `README.md`.

Acceptance:

- `----\ntype: x\n----` is not accepted as frontmatter.
- Duplicate keys are reported.
- `log.md` with `## 2026/05/22` warns.
- No `v0.2` strings remain in source/help/docs except the historical spec file.

Tests: `tests/test_core.py` parsing cases; `tests/test_cli.py` help/exit codes.

## 4. Test strategy

- Add table-driven conformance cases in `tests/test_core.py`: concept vs non-concept, root index keys, dot-paths, symlinks, delimiters, duplicate keys.
- Add an Appendix A-style fixture bundle; validate it and check its computed trust, freshness, and attestability signals.
- Keep CLI tests focused on exit codes and formatting; keep logic tests in `test_core.py`/`test_api.py`.
- Gate each phase with:

```bash
uv run pytest -q
uvx ruff check .
uvx ruff format --check .
```

- Expected churn: tests asserting v0.2 behavior must be rewritten, not deleted — they document the old contract:
  - `tests/test_core.py:260-272` (no frontmatter / no type are errors)
  - `tests/test_core.py:275-294` (root index only `okf_version`; `"0.2"`)
  - `tests/test_api.py:1313-1320` (README without frontmatter fails)
  - `tests/test_api.py:1428-1437`, `2149-2159` (`okf_version: "0.2"` retained)

## 5. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Downgrading "missing frontmatter" from error to warning hides genuinely broken concepts | Warnings are printed by `validate`; `--strict` (or a new `--warnings-as-errors`) can promote them |
| Relaxing root `index.md` lets typos through | Allow only the §8.1 keys plus extension keys; warn on unknown non-`x-` keys |
| Percent-decoding changes existing link IDs | Decide once, document in the wiki; update tests and the `links` contract |
| PyYAML defaults to YAML 1.1 scalar rules | Use an explicit YAML 1.2 core loader while retaining native timestamp parsing; cover booleans, integers, floats, and nulls |
| `list` now shows more concepts (README etc.) | Only `type`-bearing `.md` become concepts; never list non-concepts |
| Version fallback mis-resolves paths in v0.3 bundles | Apply the root fallback only when declared version is absent or ≤ 0.2 |

## 6. Non-goals

- Executing computations, producing receipts, or running attesters (§10.5 is informative; OKF does not run anything).
- Typed relationships, validity windows, source-drift signals (§12.2).
- A schema registry or type taxonomy.
- Changing the plain-markdown parsing heuristics in `parse_md` (strict/lenient) beyond frontmatter handling.

## 7. Definition of done

- `SPEC/OKF_SPEC_V0_3.md` Appendix A validates with zero errors.
- `okf bundle` output declares `okf_version: "0.3"` and survives `reindex` without losing bundle metadata.
- `okf validate` separates errors from warnings per §11.1; non-concept `.md` files only warn.
- Links and path fields resolve percent-encoded, root-relative, and file-relative forms; nothing outside the root is read.
- `list`/`read`/MCP report trust tier, freshness, status, and computation attestability.
- Full suite green: `uv run pytest -q`, `uvx ruff check .`, `uvx ruff format --check .`.
- Wiki pages updated: `domain-model.md`, `testing.md`, `architecture.md`, `quickstart.md` version references.
