"""Python API for okf-cli — programmatic access without typer."""

from __future__ import annotations

import os
import posixpath
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from importlib.metadata import version as _package_version
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from okf.core import (
    OKF_VERSION,
    RESERVED,
    SPEC_RESERVED,
    DuplicateFrontmatterKeyError,
    allows_root_fallback,
    build_frontmatter,
    check_conformance,
    check_file,
    dump_frontmatter,
    freshness,
    is_current_status,
    is_outside_bundle,
    iter_concept_candidates,
    iter_markdown_links,
    iter_path_fields,
    lifecycle,
    parse_frontmatter,
    parse_md_with_frontmatter,
    parse_okf_version,
    resolve_path_field,
    resolve_uri_ref,
    trust_tier,
    yaml_val,
)

# ---------------------------------------------------------------------------
# Package version for provenance
# ---------------------------------------------------------------------------


def _okfcli_actor() -> str:
    """Return the actor identifier used in generated frontmatter."""
    try:
        return f"okf-cli/{_package_version('okf-cli')}"
    except Exception:  # pragma: no cover
        return "okf-cli/unknown"


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass
class BundleResult:
    files_written: int
    output_dir: Path
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class ValidateResult:
    total_files: int
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0


@dataclass
class ConceptContent:
    frontmatter: dict[str, Any]
    body: str
    raw: str
    id: str = ""
    links: list[dict[str, Any]] = field(default_factory=list)
    trust: str = "unverified"
    fresh: str | None = None
    status: str = "stable"
    superseded_by: str | None = None
    attestable: bool | None = None


@dataclass
class Computation:
    """A located Attested Computation contract; never executed or attested."""

    concept_id: str
    runtime: str | None
    parameters: list[dict[str, Any]]
    text: str | None
    path: str | None
    executor: dict[str, Any] | None
    attester: dict[str, Any] | None
    attestable: bool
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _iter_links(text: str):
    """Yield CommonMark inline and reference-style link targets."""
    yield from iter_markdown_links(text)


def _is_md_target(resolved: str) -> bool:
    """Whether a resolved path names a markdown concept candidate."""
    return resolved.lower().endswith(".md")


def _declared_version(root: Path) -> tuple[int, int] | None:
    """The ``okf_version`` declared by the bundle-root ``index.md``, if any."""
    index_path = root / "index.md"
    if not index_path.is_file():
        return None
    try:
        frontmatter = parse_frontmatter(index_path.read_text(encoding="utf-8"))
    except (DuplicateFrontmatterKeyError, OSError, UnicodeDecodeError):
        return None
    if frontmatter is None:
        return None
    return parse_okf_version(frontmatter.get("okf_version"))


def _load_okfignore(src: Path) -> set[str]:
    """Load .okfignore entries as bundle-relative POSIX paths."""
    ignore_file = src / ".okfignore"
    if not ignore_file.is_file():
        return set()

    try:
        lines = ignore_file.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError:
        raise ValueError(".okfignore is not valid UTF-8") from None

    entries: set[str] = set()
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        entry = line.lstrip("./")
        # Normalize folder globs: tables/foo/*, tables/foo/** -> tables/foo/
        if entry.endswith("/**"):
            entry = entry[:-3] + "/"
        elif entry.endswith("/*"):
            entry = entry[:-2] + "/"
        entries.add(entry)
    return entries


def _is_ignored(rel_posix: str, ignored: set[str]) -> bool:
    """Check exact match or folder-prefix match (entries ending with /)."""
    if rel_posix in ignored:
        return True
    return any(pat.endswith("/") and rel_posix.startswith(pat) for pat in ignored)


def _path_exists(path: Path) -> bool:
    """Return true for paths including dangling symlinks."""
    return path.exists() or path.is_symlink()


def _remove_path(path: Path) -> None:
    """Remove a file, symlink, or directory without following symlinks."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def _commit_staged_bundle(staged: Path, dst: Path) -> bool:
    """Replace ``dst`` with a fully built staging directory.

    The previous output is moved aside only at commit time and restored if
    promoting the staged bundle fails. Returns whether an output was replaced.
    """
    backup: Path | None = None
    if _path_exists(dst):
        fd, backup_name = tempfile.mkstemp(
            prefix=f".{dst.name or 'okf'}.backup-", dir=dst.parent
        )
        os.close(fd)
        backup = Path(backup_name)
        backup.unlink()
        os.replace(dst, backup)

    try:
        os.replace(staged, dst)
    except BaseException:
        if backup is not None:
            os.replace(backup, dst)
        raise

    if backup is not None:
        _remove_path(backup)
    return backup is not None


def _root_frontmatter_block(existing: dict[str, Any] | None) -> str:
    """Render bundle-root ``index.md`` frontmatter (§8.1).

    Every existing key is kept except the keys this generator owns
    (``okf_version``), so regeneration never drops ``title``,
    ``description``, ``license``, or extension keys.
    """
    lines = ["---", f"okf_version: {yaml_val(OKF_VERSION)}"]
    for key, value in (existing or {}).items():
        if key == "okf_version":
            continue
        lines.append(
            yaml.safe_dump(
                {key: value},
                sort_keys=False,
                default_flow_style=False,
                allow_unicode=True,
            ).rstrip("\n")
        )
    lines.append("---")
    return "\n".join(lines)


def _existing_root_frontmatter(root: Path) -> dict[str, Any]:
    """Frontmatter of an existing bundle-root ``index.md``, minus owned keys."""
    index_path = root / "index.md"
    if not index_path.is_file():
        return {}
    try:
        fm = parse_frontmatter(index_path.read_text(encoding="utf-8"))
    except (DuplicateFrontmatterKeyError, OSError, UnicodeDecodeError):
        return {}
    return {key: value for key, value in (fm or {}).items() if key != "okf_version"}


def _index_texts(
    processed: list[tuple[Path, dict]],
    *,
    root_frontmatter: dict[str, Any] | None = None,
) -> dict[Path, str]:
    """Render the index.md text of every directory that should have one.

    Returns a mapping from bundle-relative directory to the index content.
    Directories whose concepts could not be represented (or with no
    concepts at all) are simply absent from the mapping.
    """
    dir_files: dict[Path, list[dict]] = {}
    dir_subdirs: dict[Path, set[str]] = {}

    for rel, meta in processed:
        parent = rel.parent
        dir_files.setdefault(parent, []).append(
            {
                "title": meta["title"],
                "description": meta["description"],
                "path": rel.name,
            }
        )
        for i in range(len(rel.parts) - 1):
            grandparent = Path(*rel.parts[:i]) if i > 0 else Path(".")
            child_dir = rel.parts[i]
            dir_subdirs.setdefault(grandparent, set()).add(child_dir)

    texts: dict[Path, str] = {}
    for dir_path in sorted(set(dir_files.keys()) | set(dir_subdirs.keys())):
        lines: list[str] = []
        if dir_path == Path("."):
            lines.append(_root_frontmatter_block(root_frontmatter))
            lines.append("")

        entries = dir_files.get(dir_path, [])
        subdirs = sorted(dir_subdirs.get(dir_path, set()))

        if entries:
            lines.append("# Contents")
            lines.append("")
            for e in entries:
                display = e["title"] if e["title"] else Path(e["path"]).stem
                desc = f" - {e['description']}" if e.get("description") else ""
                lines.append(f"* [{display}]({e['path']}){desc}")
            lines.append("")

        if subdirs:
            lines.append("# Directories")
            lines.append("")
            for d in subdirs:
                lines.append(f"* [{d}]({d}/)")
            lines.append("")

        if lines:
            texts[dir_path] = "\n".join(lines)

    return texts


def _empty_index_text(
    dir_path: Path, root_frontmatter: dict[str, Any] | None = None
) -> str:
    """Minimal index content for a directory with nothing left to list.

    A stale bundle-root index keeps its metadata (``title``,
    ``description``, ``license``, extension keys) and declares the current
    ``okf_version``; a stale subdirectory index becomes empty.
    """
    if dir_path == Path("."):
        return f"{_root_frontmatter_block(root_frontmatter)}\n\n"
    return ""


def _generate_indexes(
    processed: list[tuple[Path, dict]], dst: Path, *, overwrite: bool = False
) -> tuple[int, list[Path]]:
    """Generate index.md for every directory with concept files or subdirs.

    Returns ``(files_written, emptied)`` where ``emptied`` lists the index
    paths that were reduced to an empty listing because no concept remains
    under them; ``bundle`` never empties anything (it builds into a fresh
    directory), only ``reindex`` does. Emptying a stale index also counts
    as writing a file. Existing index files are kept unless ``overwrite`` is
    true (``reindex`` passes it) — in which case generated indexes are
    rewritten even where unchanged, and stale ones emptied. An existing
    bundle-root frontmatter is preserved (§8.1).
    """
    root_frontmatter = _existing_root_frontmatter(dst)
    texts = _index_texts(processed, root_frontmatter=root_frontmatter)
    written = 0
    emptied: list[Path] = []
    for dir_path, text in texts.items():
        index_path = dst / dir_path / "index.md"
        if index_path.exists() and not overwrite:
            continue
        index_path.parent.mkdir(parents=True, exist_ok=True)
        index_path.write_text(text, encoding="utf-8")
        written += 1

    if overwrite:
        for index_path in iter_concept_candidates(dst):
            if index_path.name != "index.md":
                continue
            rel_dir = index_path.relative_to(dst).parent
            dir_path = Path(".") if rel_dir == Path(".") else rel_dir
            if dir_path in texts:
                continue
            text = _empty_index_text(dir_path, root_frontmatter)
            if index_path.read_text(encoding="utf-8") == text:
                continue
            index_path.write_text(text, encoding="utf-8")
            emptied.append(index_path)
            written += 1

    return written, emptied


# ---------------------------------------------------------------------------
# Single-file conversion
# ---------------------------------------------------------------------------


def _merge_input_frontmatter(
    existing: dict[str, Any] | None,
    title: str,
    description: str,
) -> tuple[str, str, dict[str, Any]]:
    """Apply bundler precedence to input frontmatter values.

    Conflict resolution:
    - ``type`` and ``generated`` are dropped (caller supplies them).
    - ``okf_version`` is dropped (belongs only in the bundle-root index.md).
    - ``title``/``description`` from input frontmatter override parsed body
      values when present.
    - All other keys are returned as ``extras`` to be preserved.
    """
    if not existing:
        return title, description, {}

    extras = dict(existing)
    merged_title = extras.pop("title", title) if "title" in extras else title
    merged_description = (
        extras.pop("description", description)
        if "description" in extras
        else description
    )
    extras.pop("type", None)
    extras.pop("generated", None)
    extras.pop("okf_version", None)
    return merged_title, merged_description, extras


def _write_concept(
    title: str,
    description: str,
    body: str,
    output_file: Path,
    type_: str,
    generated: dict[str, str] | None,
    existing_frontmatter: dict[str, Any] | None = None,
) -> None:
    """Parse content, build frontmatter, write OKF concept file."""
    merged_title, merged_description, extras = _merge_input_frontmatter(
        existing_frontmatter, title, description
    )
    frontmatter = build_frontmatter(
        type_, merged_title, merged_description, generated, extras
    )
    if not (frontmatter.startswith("---\n") and frontmatter.endswith("\n---")):
        raise ValueError("generated invalid frontmatter")
    output_file.parent.mkdir(parents=True, exist_ok=True)
    output_file.write_text(f"{frontmatter}\n\n{body}", encoding="utf-8")


def convert_file(
    input_file: str | Path,
    output_file: str | Path,
    *,
    type_: str,
) -> BundleResult:
    """Convert a single markdown file to an OKF concept.

    ``generated.at`` is derived from the input file's mtime; ``generated.by``
    is the okf-cli actor.

    Args:
        input_file: Path to a plain markdown file.
        output_file: Target path for the OKF concept file.
        type_: Concept type (e.g. ``"reference"``, ``"playbook"``).

    Returns:
        BundleResult with files_written=1 on success.

    Raises:
        FileNotFoundError: If input_file does not exist.
        ValueError: If conversion fails.
    """
    src = Path(input_file)
    dst = Path(output_file)

    if not src.is_file():
        raise FileNotFoundError(f"Input file '{src}' not found")

    text = src.read_text(encoding="utf-8")
    existing, title, description, body = parse_md_with_frontmatter(text)
    ts = datetime.fromtimestamp(src.stat().st_mtime, tz=UTC).isoformat()
    generated = {"by": _okfcli_actor(), "at": ts}

    _write_concept(title, description, body, dst, type_, generated, existing)
    return BundleResult(files_written=1, output_dir=dst.parent)


def convert_content(
    content: str,
    output_file: str | Path,
    *,
    type_: str,
) -> BundleResult:
    """Convert raw markdown content to an OKF concept.

    No ``generated`` block is set (field omitted from frontmatter).

    Args:
        content: Raw markdown text.
        output_file: Target path for the OKF concept file.
        type_: Concept type (e.g. ``"reference"``, ``"playbook"``).

    Returns:
        BundleResult with files_written=1 on success.

    Raises:
        ValueError: If conversion fails.
    """
    dst = Path(output_file)
    existing, title, description, body = parse_md_with_frontmatter(content)

    _write_concept(title, description, body, dst, type_, None, existing)
    return BundleResult(files_written=1, output_dir=dst.parent)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def bundle(
    input_dir: str | Path,
    output_dir: str | Path | None = None,
    *,
    default_type: str | None = None,
    force: bool = False,
    strict: bool = False,
    dry_run: bool = False,
) -> BundleResult:
    """Convert plain markdown into an OKF-conformant knowledge bundle.

    Args:
        input_dir: Source directory of plain markdown files.
        output_dir: Target directory. Defaults to ``<input-dir>_knowledge_base``.
        default_type: Concept type for root-level files.
        force: Replace an existing output only after a complete staged build.
        strict: Enforce strict OKF spec output: fail on broken local .md
            links and skip AGENTS.md generation.
        dry_run: Validate and report what would be written without creating
            or modifying any files or directories.

    Returns:
        BundleResult with counts, warnings, and errors.
    """
    src = Path(input_dir)
    warnings: list[str] = []
    errors: list[str] = []

    if output_dir is None:
        output_dir = f"{src.name}_knowledge_base"
    dst = Path(output_dir)

    if not src.is_dir():
        raise FileNotFoundError(f"Input directory '{src}' not found")

    if src.resolve() == dst.resolve():
        raise ValueError("Input and output directories must be different")

    try:
        dst.resolve().relative_to(src.resolve())
    except ValueError:
        pass
    else:
        raise ValueError("Output directory must not be inside input directory")

    output_exists = _path_exists(dst)
    if output_exists and not dry_run and not force:
        raise FileExistsError(
            f"Output directory '{dst}' exists. Use --force to overwrite."
        )
    if output_exists and force and dry_run:
        warnings.append(f"Would replace existing '{dst}'")

    try:
        ignored = _load_okfignore(src)
    except ValueError as e:
        errors.append(str(e))
        return BundleResult(0, dst, warnings, errors)

    # Collect .md files (skip .okfignore, reserved names, dot-paths, and
    # symlinks that escape the source root)
    md_files: list[Path] = []
    for f in iter_concept_candidates(src):
        rel = f.relative_to(src)
        rel_posix = rel.as_posix()

        if _is_ignored(rel_posix, ignored):
            warnings.append(f"Skipping {rel} — matched .okfignore")
            continue
        if f.name.lower() in RESERVED:
            warnings.append(
                f"Skipping {rel} — reserved filename '{f.name}' (not a concept)"
            )
            continue
        md_files.append(f)

    if not md_files:
        errors.append("No markdown files found (excluding index.md, log.md)")
        return BundleResult(0, dst, warnings, errors)

    # Parse input files and check links
    planned_rels = [f.relative_to(src) for f in md_files]
    bundle_targets = {rel.as_posix() for rel in planned_rels}
    for rel in planned_rels:
        bundle_targets.add((rel.parent / "index.md").as_posix())
        for i in range(len(rel.parts) - 1):
            grandparent = Path(*rel.parts[:i]) if i > 0 else Path(".")
            bundle_targets.add((grandparent / "index.md").as_posix())

    parsed: list[tuple[Path, dict[str, Any], str, str, str, float]] = []
    link_issues: list[str] = []

    for f in md_files:
        rel = f.relative_to(src)
        text = f.read_text(encoding="utf-8")
        try:
            fm, title, description, body = parse_md_with_frontmatter(
                text, strict=strict
            )
        except ValueError as e:
            errors.append(f"{rel}: {e}")
            continue
        parsed.append((rel, fm, title, description, body, f.stat().st_mtime))

        seen: set[str] = set()
        rel_posix = rel.as_posix()
        for raw_target in _iter_links(body):
            resolved = resolve_uri_ref(rel_posix, raw_target)
            if resolved is not None and not _is_md_target(resolved):
                continue
            if resolved is None:
                if not is_outside_bundle(rel_posix, raw_target):
                    continue
                msg = f"{rel}: link '{raw_target}' points outside bundle"
            else:
                if resolved not in bundle_targets:
                    # §12.1: a plain-markdown source declares no okf_version,
                    # so a path that misses from its own directory may be
                    # tried from the bundle root.
                    from_root = resolve_uri_ref("", raw_target)
                    if from_root is not None and from_root in bundle_targets:
                        continue
                if resolved in bundle_targets:
                    continue
                msg = (
                    f"{rel}: link '{raw_target}' target "
                    f"'{resolved}' not found in bundle"
                )
            if msg not in seen:
                seen.add(msg)
                link_issues.append(msg)

    warnings.extend(link_issues)

    if errors:
        return BundleResult(0, dst, warnings, errors)
    if strict and link_issues:
        errors.append("strict link check failed")
        return BundleResult(0, dst, warnings, errors)

    # Build in a temporary sibling directory so failures never destroy the
    # existing output. Rename into place only after all bundle files are ready.
    processed: list[tuple[Path, dict]] = []
    staging_dir: Path | None = None
    build_dir = dst
    if not dry_run:
        dst.parent.mkdir(parents=True, exist_ok=True)
        staging_dir = Path(
            tempfile.mkdtemp(prefix=f".{dst.name or 'okf'}.staging-", dir=dst.parent)
        )
        build_dir = staging_dir

    try:
        for rel, fm, title, description, body, mtime in parsed:
            out_file = build_dir / rel

            if rel.parent == Path("."):
                type_name = default_type or src.name
            else:
                type_name = rel.parent.name

            ts = datetime.fromtimestamp(mtime, tz=UTC).isoformat()
            generated = {"by": _okfcli_actor(), "at": ts}

            merged_title, merged_description, _ = _merge_input_frontmatter(
                fm, title, description
            )

            if not dry_run:
                out_file.parent.mkdir(parents=True, exist_ok=True)
                try:
                    _write_concept(
                        title, description, body, out_file, type_name, generated, fm
                    )
                except ValueError as e:
                    errors.append(f"{rel}: {e}")
                    return BundleResult(len(processed), dst, warnings, errors)
            processed.append(
                (
                    rel,
                    {
                        "title": merged_title,
                        "description": merged_description,
                        "type": type_name,
                    },
                )
            )

        if not dry_run:
            _generate_indexes(processed, build_dir)

        # Write AGENTS.md (skipped in strict mode)
        if not dry_run and not strict:
            (build_dir / "AGENTS.md").write_text(
                f"# Knowledge Base: {dst.name}\n\n"
                f"You are in an OKF (Open Knowledge Format) knowledge base called "
                f"**{dst.name}**. OKF is a structured markdown format where each "
                f"`.md` file is a concept with YAML frontmatter and cross-links "
                f"between related concepts.\n\n"
                "## Instructions\n\n"
                "- **Answer from this knowledge base only.** Use the concepts and "
                "links here as your source of truth.\n"
                "- **If the answer is not in the knowledge base, say so directly.** "
                "Do not fabricate, guess, or pull from external knowledge.\n\n"
                "## Getting Started\n\n"
                "Read [index.md](index.md) first — it lists all concepts "
                "and subdirectories.\n\n"
                "## Navigation\n\n"
                "- Follow markdown links between concepts.\n"
                "- Each `.md` file has YAML frontmatter with `type`, `title`, "
                "`description`, and other producer-defined metadata.\n"
                "- Subdirectories group related concepts by topic.\n"
                "- Cross-links (e.g. `[Customers](/tables/customers.md)`) "
                "express relationships.\n",
                encoding="utf-8",
            )

        if staging_dir is not None:
            replaced = _commit_staged_bundle(staging_dir, dst)
            if replaced:
                warnings.append(f"Replaced existing '{dst}'")
    finally:
        if staging_dir is not None and _path_exists(staging_dir):
            _remove_path(staging_dir)

    return BundleResult(
        files_written=len(processed),
        output_dir=dst,
        warnings=warnings,
        errors=errors,
    )


def reindex(bundle_dir: str | Path) -> BundleResult:
    """Rebuild the index files of a bundle from the concepts on disk.

    Rewrites every index.md the bundle needs (creating them where they are
    missing) and *empties* index files left behind by removed concepts or
    removed directories, so the listing never references a deleted concept.
    Index files are never deleted; a bundle-root index keeps its metadata
    (``okf_version``, ``title``, ``description``, ``license``, extension
    keys) per §8.1. Hand-written listing content in index.md files is
    discarded.

    Args:
        bundle_dir: Path to an OKF bundle directory.

    Returns:
        BundleResult with ``files_written`` set to the number of index files
        written and ``warnings`` naming every index that was emptied.

    Raises:
        NotADirectoryError: If bundle_dir is not a directory.
        ValueError: If the directory is not a conformant OKF bundle.
    """
    dst = Path(bundle_dir)
    entries = list_entries(dst)
    processed = [
        (
            Path(e["id"] + ".md"),
            {
                "title": e["title"],
                "description": e["description"],
                "type": e["type"],
            },
        )
        for e in entries
    ]
    count, emptied = _generate_indexes(processed, dst, overwrite=True)
    warnings = [
        f"Emptied stale index: {index.relative_to(dst)}"
        for index in sorted(emptied, key=str)
    ]
    return BundleResult(files_written=count, output_dir=dst, warnings=warnings)


# ---------------------------------------------------------------------------
# Loaded bundle: one conformance pass, then repeated reads and searches
# ---------------------------------------------------------------------------

# Field relevance for search; unlisted frontmatter keys weigh 1.
_SEARCH_KEY_WEIGHTS = {"title": 3, "tags": 2, "description": 2}
# Keys treated as provenance or lifecycle, not content; never matched by
# search. ``status`` and ``tags`` intentionally stay searchable.
_PROVENANCE_KEYS = frozenset(
    {
        "generated",
        "verified",
        "sources",
        "usage_window",
        "stale_after",
        "superseded_by",
    }
)
_CONCEPT_ID_WEIGHT = 3
_WHOLE_VALUE_BONUS = 5
_ATX_PREFIX_RE = re.compile(r"^(#{1,6})[ \t]+(.*)$")
_TRAILING_HASHES_RE = re.compile(r"[ \t]+#+[ \t]*$")
_FENCE_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})")


def _scalar_text(value: Any) -> str | None:
    """Render a YAML scalar as search/filter text; None when not a scalar."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, str):
        return value
    return None


def _frontmatter_strings(value: Any) -> list[str]:
    """Every searchable string inside a frontmatter value (nested included)."""
    scalar = _scalar_text(value)
    if scalar is not None:
        return [scalar]
    if isinstance(value, dict):
        out: list[str] = []
        for item in value.values():
            out.extend(_frontmatter_strings(item))
        return out
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            out.extend(_frontmatter_strings(item))
        return out
    return []


def _search_document(
    concept_id: str, frontmatter: dict[str, Any]
) -> list[tuple[int, str]]:
    """(weight, casefolded text) pairs that search matches against."""
    document = [(_CONCEPT_ID_WEIGHT, concept_id.casefold())]
    for key, value in frontmatter.items():
        if key in _PROVENANCE_KEYS:
            continue
        weight = _SEARCH_KEY_WEIGHTS.get(key, 1)
        document.extend(
            (weight, text.casefold()) for text in _frontmatter_strings(value)
        )
    return document


def _filter_equal(actual: Any, expected: Any) -> bool:
    """Case-insensitive scalar equality; membership for list-valued keys."""
    wanted = _scalar_text(expected)
    if wanted is None:
        wanted = str(expected)
    wanted = wanted.casefold()
    values = actual if isinstance(actual, (list, tuple)) else [actual]
    for item in values:
        candidate = _scalar_text(item)
        if candidate is not None and candidate.casefold() == wanted:
            return True
    return False


def _entry(concept_id: str, frontmatter: dict[str, Any]) -> dict[str, str]:
    return {
        "id": concept_id,
        "type": str(frontmatter.get("type", "")),
        "title": str(frontmatter.get("title", "")),
        "description": str(frontmatter.get("description", "")),
    }


def _split_frontmatter(raw: str) -> str:
    """Return the markdown after the frontmatter block, or all of it."""
    lines = raw.splitlines(keepends=True)
    if not lines:
        return raw

    def delimiter(line: str) -> str:
        if line.endswith("\r\n"):
            return line[:-2]
        if line.endswith(("\r", "\n")):
            return line[:-1]
        return line

    if delimiter(lines[0]) == "---":
        for index in range(1, len(lines)):
            if delimiter(lines[index]) == "---":
                return "".join(lines[index + 1 :]).lstrip("\r\n")
    return raw


def _scan_headings(lines: list[str]) -> list[tuple[int, int, str]]:
    """(line index, level, text) of every ATX heading outside fenced code."""
    headings: list[tuple[int, int, str]] = []
    fence: str | None = None
    for index, line in enumerate(lines):
        match = _FENCE_RE.match(line.rstrip("\n"))
        if match:
            marker = match.group(1)[0]
            if fence is None:
                fence = marker
            elif fence == marker:
                fence = None
            continue
        if fence is not None:
            continue
        match = _ATX_PREFIX_RE.match(line.rstrip("\n"))
        if match:
            text = _TRAILING_HASHES_RE.sub("", match.group(2)).strip()
            headings.append((index, len(match.group(1)), text))
    return headings


def _section_lines(body: str, section: str) -> str | None:
    """Return one section: its heading through the next same-or-higher heading."""
    lines = body.splitlines(keepends=True)
    headings = _scan_headings(lines)
    wanted = section.strip().strip("#").strip().casefold()
    for index, (start, level, text) in enumerate(headings):
        if text.casefold() != wanted:
            continue
        end = len(lines)
        for candidate, candidate_level, _ in headings[index + 1 :]:
            if candidate_level <= level:
                end = candidate
                break
        return "".join(lines[start:end]).rstrip("\n") + "\n"
    return None


def _first_fenced_block(section: str) -> str | None:
    """Return the first fenced code block's contents, or ``None``."""
    lines = section.splitlines()
    for start, line in enumerate(lines):
        opening = _FENCE_RE.match(line)
        if opening is None:
            continue
        marker_run = opening.group(1)
        marker = marker_run[0]
        minimum_length = len(marker_run)
        closing_re = re.compile(
            rf"^[ ]{{0,3}}{re.escape(marker)}{{{minimum_length},}}[ \t]*$"
        )
        contents: list[str] = []
        for candidate in lines[start + 1 :]:
            if closing_re.fullmatch(candidate):
                return "\n".join(contents)
            contents.append(candidate)
        # A fenced block that reaches EOF is still a Markdown code block.
        return "\n".join(contents)
    return None


def _concept_file(root: Path, concept_id: str) -> Path:
    """Resolve a concept ID to a file inside ``root``.

    Accepts a leading ``/`` (link style) and a trailing ``.md``. Raises
    ValueError for empty, unsafe, or reserved IDs.
    """
    cid = concept_id.strip().lstrip("/")
    if cid.lower().endswith(".md"):
        cid = cid[:-3]
    if not cid:
        raise ValueError("concept ID must not be empty")

    path = root / f"{cid}.md"
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        raise ValueError(f"'{concept_id}' is outside the bundle directory") from None
    if path.name.lower() in SPEC_RESERVED:
        raise ValueError(f"'{concept_id}' is a reserved filename, not a concept")
    return path


def _concept_sort_key(rel: str) -> tuple[str, ...]:
    """Order bundle paths by path component, like ``Path.rglob`` does."""
    return PurePosixPath(rel).parts


@dataclass
class _ConceptRecord:
    """What the bundle knows about one .md file on disk."""

    rel: str
    stamp: tuple[int, int, int]
    errors: list[str]
    concept_id: str | None
    frontmatter: dict[str, Any]
    search_fields: list[tuple[int, str]]


class Bundle:
    """A conformant OKF bundle loaded into memory for repeated access.

    ``Bundle.open`` validates the whole bundle once and indexes every
    concept's frontmatter. Subsequent calls serve from memory; call
    ``refresh()`` to re-read files that changed on disk (only added,
    modified or removed files are re-read). ``write()`` refreshes itself.
    """

    def __init__(self, root: Path) -> None:
        self.path = root
        self._records: dict[str, _ConceptRecord] = {}
        self._root_fallback = True

    @classmethod
    def open(cls, bundle_dir: str | Path) -> Bundle:
        """Load a bundle and check its conformance.

        Raises:
            NotADirectoryError: If bundle_dir is not a directory.
            ValueError: If the bundle is not OKF-conformant.
        """
        root = Path(bundle_dir)
        if not root.is_dir():
            raise NotADirectoryError(f"'{root}' is not a directory")
        bundle = cls(root)
        bundle.refresh()
        return bundle

    def refresh(self) -> bool:
        """Re-read files added, changed or removed since the last load.

        Returns whether anything changed. On failure the previously loaded
        state is kept and ValueError is raised; the bundle is left
        conformant or untouched, never half-updated.
        """
        found: dict[str, _ConceptRecord] = {}
        scan_errors: list[str] = []
        root_fallback = allows_root_fallback(_declared_version(self.path))
        try:
            candidates = list(iter_concept_candidates(self.path))
        except OSError as exc:
            raise ValueError(
                f"not an OKF-conformant bundle:\nscan failed: {exc.strerror or exc}"
            ) from exc

        for md in candidates:
            rel = md.relative_to(self.path).as_posix()
            try:
                stat = md.stat()
            except OSError as exc:
                scan_errors.append(f"{rel}: unreadable ({exc.strerror or exc})")
                continue
            stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
            prior = self._records.get(rel)
            if prior is not None and prior.stamp == stamp:
                found[rel] = prior
                continue
            found[rel] = self._load(md, rel, stamp)

        errors = scan_errors + [
            error
            for rel in sorted(found, key=_concept_sort_key)
            for error in found[rel].errors
        ]
        if errors:
            raise ValueError("not an OKF-conformant bundle:\n" + "\n".join(errors))

        changed = (
            set(found) != set(self._records)
            or any(found[rel] is not self._records[rel] for rel in found)
            or root_fallback != self._root_fallback
        )
        self._records = found
        self._root_fallback = root_fallback
        return changed

    @staticmethod
    def _load(path: Path, rel: str, stamp: tuple[int, int, int]) -> _ConceptRecord:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return _ConceptRecord(
                rel=rel,
                stamp=stamp,
                errors=[f"{rel}: file is not valid UTF-8"],
                concept_id=None,
                frontmatter={},
                search_fields=[],
            )
        except OSError as exc:
            return _ConceptRecord(
                rel=rel,
                stamp=stamp,
                errors=[f"{rel}: unreadable ({exc.strerror or exc})"],
                concept_id=None,
                frontmatter={},
                search_fields=[],
            )

        check = check_file(rel, text)
        concept_id = rel[:-3] if check.is_concept else None
        frontmatter = check.frontmatter if check.frontmatter is not None else {}
        fields: list[tuple[int, str]] = []
        if concept_id is not None:
            fields = _search_document(concept_id, frontmatter)
        return _ConceptRecord(
            rel=rel,
            stamp=stamp,
            errors=[f"{rel}: {problem}" for problem in check.errors],
            concept_id=concept_id,
            frontmatter=frontmatter,
            search_fields=fields,
        )

    def _concepts(self) -> list[tuple[str, _ConceptRecord]]:
        """(concept_id, record) pairs for every concept, sorted by ID."""
        pairs = [
            (record.concept_id, record)
            for rel, record in self._records.items()
            if record.concept_id is not None
        ]
        pairs.sort(key=lambda pair: PurePosixPath(pair[0]).parts)
        return pairs

    def ids(self) -> list[str]:
        """Sorted concept IDs."""
        return [concept_id for concept_id, _ in self._concepts()]

    def entries(self) -> list[dict[str, str]]:
        """Sorted ``{id, type, title, description}`` for every concept."""
        return [
            _entry(concept_id, record.frontmatter)
            for concept_id, record in self._concepts()
        ]

    def _detail(
        self,
        concept_id: str,
        record: _ConceptRecord,
        now: datetime | None,
    ) -> dict[str, Any]:
        """One concept's listing entry plus its §5 metadata."""
        fm = record.frontmatter
        status, superseded = lifecycle(fm)
        entry: dict[str, Any] = _entry(concept_id, fm)
        entry.update(
            {
                "status": status,
                "trust": trust_tier(fm, now),
                "fresh": freshness(fm, now),
                "superseded_by": (
                    self._resolve_ref(record.rel, superseded, path_field=True)
                    if superseded is not None
                    else None
                ),
            }
        )
        if fm.get("type") == "Attested Computation":
            entry["attestable"] = self.read(concept_id).attestable
        return entry

    def details(
        self,
        now: datetime | None = None,
        *,
        current_only: bool = False,
        status: str | None = None,
        include_frontmatter: bool = False,
    ) -> list[dict[str, Any]]:
        """Sorted listing entries with trust, freshness, and lifecycle (§5).

        Each entry has the ``entries()`` keys plus ``status``, ``trust``,
        ``fresh`` (``None`` when ``stale_after`` is absent), and
        ``superseded_by`` (a resolved bundle-relative path, or ``None``).
        """
        status_norm = status.casefold() if status is not None else None
        output = []
        for concept_id, record in self._concepts():
            detail = self._detail(concept_id, record, now)
            if current_only and not is_current_status(detail["status"]):
                continue
            if status_norm is not None and detail["status"].casefold() != status_norm:
                continue
            if include_frontmatter:
                detail["frontmatter"] = record.frontmatter
            output.append(detail)
        return output

    def search(
        self,
        query: str = "",
        *,
        type_: str | None = None,
        filters: dict[str, Any] | None = None,
        limit: int | None = 20,
        current_only: bool = False,
        status: str | None = None,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Find concepts by words in the ID or any frontmatter value.

        Each word of ``query`` is matched case-insensitively as a substring
        of the ID, type, title, description, tags and every other
        frontmatter value (nested values included; dates and numbers are
        matched as their text; provenance and lifecycle keys are skipped).
        Results rank by how many words they match, then by field weight
        (ID and title weigh more than tags and description, which weigh
        more than other keys); a field equal to the whole query earns a
        bonus. An empty query returns everything that passes the filters.

        Args:
            query: Space-separated words.
            type_: Only concepts whose ``type`` equals this (case-insensitive).
            filters: Frontmatter key -> required value. Scalar comparison
                is case-insensitive; a list-valued key matches when it
                contains the value.
            limit: Maximum results; ``None`` for all, negatives mean none.
            current_only: Only concepts that count as current knowledge,
                i.e. ``status: stable`` (the default when absent). Unknown
                statuses are excluded.
            status: Only concepts whose lifecycle status equals this,
                case-insensitively. An absent status counts as ``stable``.
            now: Instant for freshness; defaults to the current time.

        Returns:
            Entries shaped like ``details()``, best match first.
        """
        terms = query.casefold().split()
        whole = " ".join(terms)
        type_norm = type_.casefold() if type_ is not None else None
        status_norm = status.casefold() if status is not None else None
        ranked: list[tuple[int, int, str, dict[str, Any]]] = []
        for concept_id, record in self._concepts():
            fm = record.frontmatter
            if type_norm is not None:
                actual = fm.get("type")
                actual_text = actual if isinstance(actual, str) else str(actual or "")
                if actual_text.casefold() != type_norm:
                    continue
            if filters and not all(
                _filter_equal(fm.get(key), expected)
                for key, expected in filters.items()
            ):
                continue
            concept_status = lifecycle(fm)[0]
            if current_only and not is_current_status(concept_status):
                continue
            if status_norm is not None and concept_status.casefold() != status_norm:
                continue

            matched = 0
            score = 0
            for term in terms:
                hit = 0
                for weight, text in record.search_fields:
                    if term in text:
                        hit = max(hit, weight)
                if hit:
                    matched += 1
                    score += hit
            if terms and matched == 0:
                continue
            if terms and any(text == whole for _weight, text in record.search_fields):
                score += _WHOLE_VALUE_BONUS
            ranked.append(
                (-matched, -score, concept_id, self._detail(concept_id, record, now))
            )

        ranked.sort(key=lambda row: (row[0], row[1], row[2]))
        results = [row[3] for row in ranked]
        if limit is None:
            return results
        return results[: max(limit, 0)]

    def read(
        self,
        concept_id: str,
        *,
        section: str | None = None,
        now: datetime | None = None,
        _compute_attestability: bool = True,
    ) -> ConceptContent:
        """Read one concept, or only one of its sections.

        With ``section``, ``body`` holds just that section: the heading line
        through the line before the next heading of the same or higher
        level. Heading text is matched case-insensitively, with optional
        leading ``#`` characters accepted. ``raw`` is always the whole file.

        ``id`` is the normalized concept ID. ``links`` lists the bundle-local
        concept links in the returned body, deduplicated, as
        ``{target, id, exists}``: ``target`` as written, ``id`` resolved
        relative to this concept, ``exists`` false when the bundle has no
        concept at that path. Links to reserved files, outside the bundle,
        to external URLs or to anchors are omitted.

        ``trust``, ``fresh``, ``status``, and ``superseded_by`` are the §5
        signals, computed at read time. ``fresh`` is ``None`` when
        ``stale_after`` is absent; ``superseded_by`` is a resolved
        bundle-relative path or ``None``. Pass ``now`` to fix the instant
        used for freshness.

        Raises:
            ValueError: Unsafe or reserved ID, or the section does not exist.
            FileNotFoundError: The concept does not exist.
        """
        path = _concept_file(self.path, concept_id)
        if not path.is_file():
            raise FileNotFoundError(f"Concept '{concept_id}' not found")
        rel = posixpath.normpath(path.relative_to(self.path).as_posix())
        record = self._records.get(rel)
        if record is None or record.concept_id is None:
            raise FileNotFoundError(f"Concept '{concept_id}' not found")

        raw = path.read_text(encoding="utf-8")
        fm = parse_frontmatter(raw) or {}
        body = _split_frontmatter(raw)
        if section is not None:
            part = _section_lines(body, section)
            if part is None:
                names = [
                    text for _index, _level, text in _scan_headings(body.splitlines())
                ] or ["none"]
                available = ", ".join(names)
                raise ValueError(
                    f"No section '{section}' in '{concept_id}'. "
                    f"Available sections: {available}"
                )
            body = part

        status, superseded = lifecycle(fm)
        content = ConceptContent(
            frontmatter=fm,
            body=body,
            raw=raw,
            id=rel[:-3],
            links=self._concept_links(rel, body, fm),
            trust=trust_tier(fm, now),
            fresh=freshness(fm, now),
            status=status,
            superseded_by=(
                self._resolve_ref(rel, superseded, path_field=True)
                if superseded is not None
                else None
            ),
        )
        if _compute_attestability and fm.get("type") == "Attested Computation":
            try:
                content.attestable = self._locate_computation(content).attestable
            except ValueError:
                # Keep read/list usable while refusing to access an
                # out-of-root computation. The explicit computation API
                # reports the refusal to callers that request its code.
                content.attestable = False
        return content

    def computation(self, concept_id: str) -> Computation:
        """Locate an Attested Computation's code without running it."""
        return self._locate_computation(
            self.read(concept_id, _compute_attestability=False)
        )

    def _locate_computation(self, concept: ConceptContent) -> Computation:
        """Locate an Attested Computation's code without running it.

        A non-empty ``computation`` path takes precedence over inline code.
        Its resolved file must remain inside the bundle root; a path that
        escapes via ``..`` or a symlink raises ``ValueError`` and is never
        read. Otherwise, the first fenced block under the ``Computation``
        section is returned.

        Missing runtime, attester, parameters, or computation do not make
        the bundle invalid. ``attestable`` is true only when a runtime,
        attester resource, and located computation are all present.
        """
        fm = concept.frontmatter
        if fm.get("type") != "Attested Computation":
            raise ValueError(f"'{concept.id}' is not an Attested Computation")

        runtime_value = fm.get("runtime")
        runtime = (
            runtime_value.strip()
            if isinstance(runtime_value, str) and runtime_value.strip()
            else None
        )

        raw_parameters = fm.get("parameters")
        if isinstance(raw_parameters, dict):
            parameter_values = [raw_parameters]
        elif isinstance(raw_parameters, list):
            parameter_values = raw_parameters
        else:
            parameter_values = []
        parameters: list[dict[str, Any]] = []
        for value in parameter_values:
            if not isinstance(value, dict):
                continue
            if not all(
                isinstance(value.get(key), str) and value[key].strip()
                for key in ("name", "type")
            ):
                continue
            parameter = dict(value)
            required = parameter.get("required")
            if required is None or required == "" or required == []:
                parameter["required"] = False
            elif not isinstance(required, bool):
                # Preserve the producer's value; check_file reports the
                # contract warning rather than rejecting the bundle.
                pass
            parameters.append(parameter)

        executor_value = fm.get("executor")
        executor = executor_value if isinstance(executor_value, dict) else None
        attester_value = fm.get("attester")
        attester = attester_value if isinstance(attester_value, dict) else None
        has_attester = (
            attester is not None
            and isinstance(attester.get("resource"), str)
            and bool(attester["resource"].strip())
        )

        text: str | None = None
        path: str | None = None
        warnings = check_file(f"{concept.id}.md", concept.raw).warnings
        raw_computation = fm.get("computation")
        path_present = (
            raw_computation is not None
            and raw_computation != ""
            and raw_computation != []
        )
        if path_present:
            if not isinstance(raw_computation, str) or not raw_computation.strip():
                warnings.append(
                    "computation must be a non-empty path string to locate a file"
                )
            else:
                if is_outside_bundle(f"{concept.id}.md", raw_computation):
                    raise ValueError(
                        f"computation path '{raw_computation}' is outside the bundle"
                    )
                path = self._resolve_ref(
                    f"{concept.id}.md", raw_computation, path_field=True
                )
                if path is not None and any(
                    part.startswith(".") for part in PurePosixPath(path).parts
                ):
                    warnings.append(
                        "computation path names a dot-path, which is ignored"
                    )
                    path = None
                if path is None:
                    warnings.append(
                        "computation path does not resolve to a local bundle file"
                    )
                else:
                    computation_file = self.path / path
                    try:
                        resolved_file = computation_file.resolve()
                        resolved_file.relative_to(self.path.resolve())
                    except ValueError:
                        raise ValueError(
                            f"computation path '{raw_computation}' "
                            "is outside the bundle"
                        ) from None
                    except (OSError, RuntimeError) as exc:
                        warnings.append(f"computation file cannot be resolved: {exc}")
                    else:
                        if not computation_file.is_file():
                            warnings.append(f"computation file not found: {path}")
                        else:
                            try:
                                text = computation_file.read_text(encoding="utf-8")
                            except (OSError, UnicodeDecodeError) as exc:
                                warnings.append(
                                    f"computation file is unreadable: {exc}"
                                )
        else:
            section = _section_lines(concept.body, "Computation")
            text = _first_fenced_block(section) if section is not None else None

        if text is None:
            warnings.append("computation was not found")
        return Computation(
            concept_id=concept.id,
            runtime=runtime,
            parameters=parameters,
            text=text,
            path=path,
            executor=executor,
            attester=attester,
            attestable=runtime is not None and has_attester and text is not None,
            warnings=warnings,
        )

    def _exists_in_bundle(self, resolved: str) -> bool:
        """Whether a resolved bundle-relative path names a file in the bundle."""
        if any(part.startswith(".") for part in PurePosixPath(resolved).parts):
            return False
        path = self.path / resolved
        try:
            path.resolve().relative_to(self.path.resolve())
        except (OSError, ValueError):
            return False
        return _path_exists(path)

    def _resolve_ref(self, rel: str, value: str, *, path_field: bool) -> str | None:
        """Resolve one link or path field, applying §12.1 when allowed."""
        resolve = resolve_path_field if path_field else resolve_uri_ref
        resolved = resolve(rel, value)
        if not path_field or not self._root_fallback:
            return resolved
        if value.strip().startswith("/"):
            return resolved
        if resolved is not None and self._exists_in_bundle(resolved):
            return resolved
        from_root = resolve("", value)
        if from_root is not None and (
            resolved is None or self._exists_in_bundle(from_root)
        ):
            return from_root
        return resolved

    def _concept_links(
        self, rel: str, body: str, frontmatter: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Bundle-local edges in one concept (§6.4).

        Body links keep ``{target, id, exists, kind}``. Each §6.2 path field
        adds an edge with ``kind`` ``"path_field"`` and the source ``field``.
        A markdown target gets a concept ``id`` and ``exists`` reports
        whether the bundle has a concept there; another asset keeps its
        resolved path as ``id`` and ``exists`` reports whether the file is
        in the bundle. Values outside the bundle and reserved files are
        omitted; a missing target is never an error.
        """
        links: list[dict[str, Any]] = []
        seen: set[str] = set()

        def add(target: str, resolved: str, kind: str, field: str | None) -> None:
            name_lower = PurePosixPath(resolved).name.lower()
            if name_lower in SPEC_RESERVED:
                return
            if _is_md_target(resolved):
                record = self._records.get(resolved)
                identifier = resolved[:-3]
                exists = record is not None and record.concept_id is not None
            else:
                identifier = resolved
                exists = self._exists_in_bundle(resolved)
            edge: dict[str, Any] = {
                "target": target,
                "id": identifier,
                "exists": exists,
                "kind": kind,
            }
            if field is not None:
                edge["field"] = field
            links.append(edge)

        for target in _iter_links(body):
            resolved = self._resolve_ref(rel, target, path_field=False)
            if resolved is None or not _is_md_target(resolved):
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            add(target, resolved, "link", None)

        seen_fields: set[tuple[str, str]] = set()
        for field_name, value in iter_path_fields(frontmatter):
            resolved = self._resolve_ref(rel, value, path_field=True)
            if resolved is None:
                continue
            key = (field_name, resolved)
            if key in seen_fields:
                continue
            seen_fields.add(key)
            add(value, resolved, "path_field", field_name)

        return links

    def _directory_rel(self, directory: str) -> str:
        """Normalize a directory argument; reject paths outside the bundle."""
        rel = posixpath.normpath(directory.strip().strip("/") or ".")
        if rel == ".." or rel.startswith("../"):
            raise ValueError(f"'{directory}' is outside the bundle directory")
        return rel

    def listdir(self, directory: str = "") -> dict[str, Any]:
        """Concepts and subdirectories directly inside a bundle directory.

        Every path is bundle-relative, so a concept ``id`` can be passed
        straight to ``read`` and a directory back to ``listdir``.

        Returns:
            ``{"path", "concepts", "directories"}``; concepts are shaped
            like ``entries()``, directories are sorted bundle-relative paths.

        Raises:
            ValueError: If the directory is outside the bundle.
            FileNotFoundError: If the directory does not exist or holds no
                concepts.
        """
        rel = self._directory_rel(directory)
        target = self.path / rel if rel != "." else self.path
        if rel != "." and not target.is_dir():
            concept_ids = {cid for cid, _ in self._concepts()}
            if rel in concept_ids:
                raise FileNotFoundError(f"'{rel}' is a concept, not a directory")
            raise FileNotFoundError(f"Directory '{directory}' not found in the bundle")

        concepts: list[dict[str, str]] = []
        subdirs: set[str] = set()
        prefix = "" if rel == "." else f"{rel}/"
        for concept_id, record in self._concepts():
            if not concept_id.startswith(prefix):
                continue
            head, sep, _rest = concept_id[len(prefix) :].partition("/")
            if sep:
                subdirs.add(prefix + head)
            else:
                concepts.append(_entry(concept_id, record.frontmatter))

        if not concepts and not subdirs:
            if rel in self.ids():
                raise FileNotFoundError(f"'{rel}' is a concept, not a directory")
            raise FileNotFoundError(f"No concepts under '{directory or '/'}'")
        return {
            "path": "" if rel == "." else rel,
            "concepts": concepts,
            "directories": sorted(subdirs),
        }

    def browse(self, directory: str = "") -> str:
        """Return the ``index.md`` of a bundle directory (``""`` is the root).

        When the directory has no ``index.md`` file, the same listing is
        generated from the loaded concepts.

        Raises:
            ValueError: If the directory is outside the bundle.
            FileNotFoundError: If the directory does not exist or holds no
                concepts.
        """
        rel = self._directory_rel(directory)
        target = self.path / rel if rel != "." else self.path
        concept_ids = {cid for cid, _ in self._concepts()}
        if rel != "." and not target.is_dir():
            if rel in concept_ids:
                raise FileNotFoundError(f"'{rel}' is a concept, not a directory")
            raise FileNotFoundError(f"Directory '{directory}' not found in the bundle")

        index_file = target / "index.md"
        if index_file.is_file():
            return index_file.read_text(encoding="utf-8")

        processed = [
            (
                Path(entry["id"] + ".md"),
                {"title": entry["title"], "description": entry["description"]},
            )
            for entry in self.entries()
        ]
        dir_path = Path(".") if rel == "." else Path(rel)
        text = _index_texts(processed).get(dir_path)
        if text is None:
            raise FileNotFoundError(f"No concepts under '{directory or '/'}'")
        return text

    def write(self, concept_id: str, frontmatter: dict[str, Any], body: str) -> Path:
        """``write_concept`` into this bundle, then ``refresh()``."""
        path = write_concept(self.path, concept_id, frontmatter, body)
        self.refresh()
        return path


def list_concepts(bundle_dir: str | Path) -> list[str]:
    """List all concept IDs in an OKF-conformant bundle.

    Args:
        bundle_dir: Path to an OKF bundle directory.

    Returns:
        Sorted list of concept IDs (bundle-relative path with .md stripped).

    Raises:
        ValueError: If the directory is not a valid OKF bundle.
    """
    return Bundle.open(bundle_dir).ids()


def list_entries(bundle_dir: str | Path) -> list[dict[str, str]]:
    """List all concepts with their frontmatter metadata.

    Args:
        bundle_dir: Path to an OKF bundle directory.

    Returns:
        Sorted list of dicts with keys ``id``, ``type``, ``title``,
        ``description``.  ``title`` and ``description`` are empty strings
        when absent from frontmatter.

    Raises:
        ValueError: If the directory is not a valid OKF bundle.
    """
    return Bundle.open(bundle_dir).entries()


def list_details(
    bundle_dir: str | Path,
    *,
    now: datetime | None = None,
    current_only: bool = False,
    status: str | None = None,
    include_frontmatter: bool = False,
) -> list[dict[str, Any]]:
    """List every concept with its trust, freshness, and lifecycle signals.

    Returns the ``list_entries`` shape plus ``status``, ``trust``, ``fresh``,
    and ``superseded_by``. See ``Bundle.details``.

    Raises:
        ValueError: If the directory is not a valid OKF bundle.
    """
    return Bundle.open(bundle_dir).details(
        now=now,
        current_only=current_only,
        status=status,
        include_frontmatter=include_frontmatter,
    )


def search(
    bundle_dir: str | Path,
    query: str = "",
    *,
    type_: str | None = None,
    filters: dict[str, Any] | None = None,
    limit: int | None = 20,
    current_only: bool = False,
    status: str | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Search a bundle once. See ``Bundle.search`` for matching and ranking.

    For repeated searches, open a ``Bundle`` and call ``search`` on it.
    """
    return Bundle.open(bundle_dir).search(
        query,
        type_=type_,
        filters=filters,
        limit=limit,
        current_only=current_only,
        status=status,
        now=now,
    )


def show_concept(
    bundle_dir: str | Path,
    concept_id: str,
    *,
    section: str | None = None,
    now: datetime | None = None,
) -> ConceptContent:
    """Read a concept by its ID from an OKF bundle.

    Args:
        bundle_dir: Path to an OKF bundle directory.
        concept_id: Concept ID (e.g. ``tables/orders``).
        section: Optional heading; return only that section as ``body``.
        now: Instant for freshness; defaults to the current time.

    Returns:
        ConceptContent with parsed frontmatter, body, raw text, and the §5
        trust, freshness, and lifecycle signals.

    Raises:
        ValueError: If bundle is not conformant, the ID is unsafe or
            reserved, or the section does not exist.
        FileNotFoundError: If concept file does not exist.
    """
    return Bundle.open(bundle_dir).read(concept_id, section=section, now=now)


def computation(bundle_dir: str | Path, concept_id: str) -> Computation:
    """Locate a computation without running it; see ``Bundle.computation``."""
    return Bundle.open(bundle_dir).computation(concept_id)


def _render_concept(frontmatter: dict[str, Any], body: str) -> str:
    return f"{dump_frontmatter(frontmatter)}\n\n{body}"


def validate_concept(frontmatter: dict[str, Any], body: str) -> ValidateResult:
    """Check one concept before it is written (OKF v0.3 §4, §11).

    The frontmatter is rendered to YAML and parsed back, so values that
    YAML cannot represent — or that break the frontmatter block — are
    reported as errors too. Unlike bundle conformance, the writer contract
    still requires a non-empty string ``type``.

    Returns:
        ValidateResult with ``total_files=1``.
    """
    if not isinstance(frontmatter, dict):
        return ValidateResult(1, ["frontmatter must be a mapping"])
    if not isinstance(body, str):
        return ValidateResult(1, ["body must be a string"])
    try:
        text = _render_concept(frontmatter, body)
        text.encode("utf-8")
    except (yaml.YAMLError, ValueError, TypeError) as exc:
        return ValidateResult(1, [f"frontmatter cannot be written as YAML: {exc}"])

    check = check_file("concept.md", text)
    problems = list(check.errors)
    if not check.is_concept:
        # Writer contract: a concept must always declare a non-empty type,
        # even though a bundle may contain non-concept .md files (§3.2).
        problems.append("frontmatter missing non-empty 'type' field")
    if not problems and check.frontmatter != frontmatter:
        problems.append("frontmatter does not survive a YAML round trip")
    return ValidateResult(1, problems)


def write_concept(
    bundle_dir: str | Path,
    concept_id: str,
    frontmatter: dict[str, Any],
    body: str,
) -> Path:
    """Write one concept file exactly as given, replacing any existing one.

    Unlike ``bundle``/``convert_*``, every frontmatter key is kept as given,
    including ``type`` and ``generated``. ``type``, ``title`` and
    ``description`` are written first. The file is written to a temporary
    file in the same directory and moved into place, so readers never see a
    half-written concept. ``index.md`` files are not updated; call
    ``reindex`` when done.

    Args:
        bundle_dir: Bundle root (must exist; it may be empty).
        concept_id: Target ID, e.g. ``features/import/declaration-entry``.
        frontmatter: Must contain a non-empty string ``type``.
        body: Markdown body.

    Returns:
        Path of the written file.

    Raises:
        NotADirectoryError: If bundle_dir is not a directory.
        ValueError: Unsafe or reserved ID, or the concept is not valid.
    """
    root = Path(bundle_dir)
    if not root.is_dir():
        raise NotADirectoryError(f"'{root}' is not a directory")
    path = _concept_file(root, concept_id)

    report = validate_concept(frontmatter, body)
    if not report.ok:
        raise ValueError(
            f"invalid concept '{concept_id}':\n" + "\n".join(report.errors)
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(_render_concept(frontmatter, body))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return path


def validate(bundle_dir: str | Path) -> ValidateResult:
    """Check whether a directory conforms to OKF v0.3 (§11).

    Args:
        bundle_dir: Path to check.

    Returns:
        ValidateResult with file count, errors, and warnings. Non-concept
        ``.md`` files are warnings, not errors (§3.2, §11.1).
    """
    dir_path = Path(bundle_dir)

    if not dir_path.is_dir():
        raise NotADirectoryError(f"'{dir_path}' is not a directory")

    md_files = list(iter_concept_candidates(dir_path))
    if not md_files:
        return ValidateResult(total_files=0, errors=["No .md files found"], warnings=[])

    errors, warnings = check_conformance(dir_path)

    return ValidateResult(
        total_files=len(md_files),
        errors=errors,
        warnings=warnings,
    )
