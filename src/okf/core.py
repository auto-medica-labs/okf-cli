"""Shared OKF parsing and formatting utilities."""

import json
import posixpath
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import yaml
from markdown_it import MarkdownIt
from rich.console import Console
from yaml.constructor import ConstructorError

console = Console()
err_console = Console(stderr=True)

OKF_VERSION = "0.3"

# Filenames with a defined meaning at every level of the hierarchy (§3.1).
RESERVED = frozenset({"index.md", "log.md"})
SPEC_RESERVED = frozenset({"index.md", "log.md"})

# Optional bundle-root index.md metadata keys (§8.1).
_ROOT_INDEX_STRING_KEYS = ("okf_version", "title", "description", "license")
_VERSION_RE = re.compile(r"^\d+\.\d+$")
_YAML_BOOL_TAG = "tag:yaml.org,2002:bool"
_YAML_INT_TAG = "tag:yaml.org,2002:int"
_YAML_FLOAT_TAG = "tag:yaml.org,2002:float"
_YAML_MERGE_TAG = "tag:yaml.org,2002:merge"
_YAML_VALUE_TAG = "tag:yaml.org,2002:value"
_ATX_HEADING_RE = re.compile(r"^[ ]{0,3}#{1,6}[ \t]+(.+?)\s*#*[ \t]*$")
_DATE_HEADING_CANDIDATE_RE = re.compile(
    r"^\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}(?:[ \t].*)?$"
)
_COMMONMARK = MarkdownIt("commonmark")


class DuplicateFrontmatterKeyError(ValueError):
    """Raised when frontmatter repeats a YAML mapping key."""

    def __init__(self, key: Any) -> None:
        self.key = key
        super().__init__(f"duplicate YAML key {key!r} in frontmatter")


class _OKFLoader(yaml.SafeLoader):
    """Safe YAML 1.2 core loader with timestamps and duplicate-key checks.

    PyYAML's default safe loader uses several YAML 1.1 scalar rules. Replace
    those implicit resolvers with YAML 1.2 core rules. Keep its timestamp
    resolver because OKF also accepts YAML-native timestamps.
    """

    yaml_implicit_resolvers = {
        initial: [
            (tag, resolver)
            for tag, resolver in resolvers
            if tag
            not in {
                _YAML_BOOL_TAG,
                _YAML_INT_TAG,
                _YAML_FLOAT_TAG,
                _YAML_MERGE_TAG,
                _YAML_VALUE_TAG,
            }
        ]
        for initial, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }

    def construct_mapping(self, node: yaml.Node, deep: bool = False) -> dict:
        if isinstance(node, yaml.MappingNode):
            self.flatten_mapping(node)
            seen: set[Any] = set()
            for key_node, _value_node in node.value:
                key = self.construct_object(key_node, deep=deep)
                try:
                    if key in seen:
                        raise DuplicateFrontmatterKeyError(key)
                    seen.add(key)
                except TypeError:
                    # The safe constructor below will report unhashable keys.
                    continue
        return super().construct_mapping(node, deep=deep)


def _yaml_constructor_error(loader: _OKFLoader, node: yaml.Node, message: str) -> None:
    """Raise PyYAML's standard constructor error for an invalid explicit tag."""
    raise ConstructorError(None, None, message, node.start_mark)


def _construct_yaml12_bool(loader: _OKFLoader, node: yaml.Node) -> bool:
    value = loader.construct_scalar(node)
    if value not in {"true", "True", "TRUE", "false", "False", "FALSE"}:
        _yaml_constructor_error(loader, node, f"invalid YAML 1.2 boolean {value!r}")
    return value.casefold() == "true"


def _construct_yaml12_int(loader: _OKFLoader, node: yaml.Node) -> int:
    value = loader.construct_scalar(node).replace("_", "")
    if _OKF_INT_RE.fullmatch(loader.construct_scalar(node)) is None:
        _yaml_constructor_error(loader, node, f"invalid YAML 1.2 integer {value!r}")
    sign = -1 if value.startswith("-") else 1
    magnitude = value[1:] if value[:1] in {"+", "-"} else value
    if magnitude.startswith("0b"):
        return sign * int(magnitude[2:], 2)
    if magnitude.startswith("0o"):
        return sign * int(magnitude[2:], 8)
    if magnitude.startswith("0x"):
        return sign * int(magnitude[2:], 16)
    return sign * int(magnitude, 10)


def _construct_yaml12_float(loader: _OKFLoader, node: yaml.Node) -> float:
    value = loader.construct_scalar(node)
    if _OKF_FLOAT_RE.fullmatch(value) is None:
        _yaml_constructor_error(loader, node, f"invalid YAML 1.2 float {value!r}")
    return yaml.SafeLoader.construct_yaml_float(loader, node)


_OKF_BOOL_RE = re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$")
_OKF_DECIMAL_DIGITS = r"[0-9](?:_?[0-9])*"
_OKF_INT_RE = re.compile(
    r"^(?:[-+]?0|[-+]?[1-9](?:_?[0-9])*|"
    r"[-+]?0b[0-1](?:_?[0-1])*|"
    r"[-+]?0o[0-7](?:_?[0-7])*|"
    r"[-+]?0x[0-9a-fA-F](?:_?[0-9a-fA-F])*)$"
)
_OKF_FLOAT_RE = re.compile(
    rf"^(?:[-+]?(?:{_OKF_DECIMAL_DIGITS}\.(?:{_OKF_DECIMAL_DIGITS})?|"
    rf"\.{_OKF_DECIMAL_DIGITS})(?:[eE][-+]?{_OKF_DECIMAL_DIGITS})?|"
    rf"[-+]?{_OKF_DECIMAL_DIGITS}[eE][-+]?{_OKF_DECIMAL_DIGITS}|"
    r"[-+]?\.(?:inf|Inf|INF)|[-+]?\.(?:nan|NaN|NAN))$"
)
_OKFLoader.add_implicit_resolver(_YAML_BOOL_TAG, _OKF_BOOL_RE, list("tTfF"))
_OKFLoader.add_implicit_resolver(_YAML_INT_TAG, _OKF_INT_RE, list("-+0123456789"))
_OKFLoader.add_implicit_resolver(_YAML_FLOAT_TAG, _OKF_FLOAT_RE, list("-+0123456789."))
_OKFLoader.add_constructor(_YAML_BOOL_TAG, _construct_yaml12_bool)
_OKFLoader.add_constructor(_YAML_INT_TAG, _construct_yaml12_int)
_OKFLoader.add_constructor(_YAML_FLOAT_TAG, _construct_yaml12_float)


class _OKFDumper(yaml.SafeDumper):
    """Safe dumper whose implicit scalar rules match the YAML 1.2 loader."""

    yaml_implicit_resolvers = _OKFLoader.yaml_implicit_resolvers


def _dump_yaml(data: Any) -> str:
    """Serialize YAML using the same scalar schema as the OKF frontmatter loader."""
    return yaml.dump(
        data,
        Dumper=_OKFDumper,
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
    )


def yaml_val(v: str) -> str:
    """Format a string value as valid YAML via JSON encoding."""
    return json.dumps(v, ensure_ascii=True)


def build_frontmatter(
    type_: str,
    title: str,
    description: str,
    generated: dict[str, str] | None = None,
    extras: dict[str, Any] | None = None,
) -> str:
    """Render OKF concept frontmatter as a YAML block.

    ``extras`` are producer-defined keys preserved from input frontmatter.
    ``type``, ``generated``, and ``okf_version`` are ignored inside ``extras``;
    input ``title``/``description`` should already have been applied by the
    caller if desired.
    """
    data: dict[str, Any] = {"type": type_}
    if title:
        data["title"] = title
    data["description"] = description
    if generated:
        data["generated"] = generated
    for key, value in (extras or {}).items():
        if key in {"type", "title", "description", "generated", "okf_version"}:
            continue
        data[key] = value

    yaml_text = _dump_yaml(data).rstrip("\n")
    return f"---\n{yaml_text}\n---"


def _parse_strict(text: str) -> tuple[str, str, str]:
    """Parse strict: line 1 must be '# Title' followed by '>' block.

    The original text is returned as body so the bundled concept keeps the
    same markdown content as the source. Raises ValueError on format violation.
    """
    lines = text.splitlines(keepends=True)

    if not lines or not lines[0].startswith("# "):
        raise ValueError("Line 1 must be '# Title'")

    title = lines[0][2:].strip()
    if not title:
        raise ValueError("Title cannot be empty")

    i = 1
    while i < len(lines) and not lines[i].strip():
        i += 1

    desc_lines = []
    while i < len(lines) and lines[i].startswith(">"):
        content = lines[i][1:].strip()
        desc_lines.append(content)
        i += 1

    if not desc_lines:
        raise ValueError("Must have a '> description' block after title")

    description = " ".join(desc_lines).strip()

    return title, description, text


def _parse_lenient(text: str) -> tuple[str, str, str]:
    """Parse lenient: best-effort title from line 0, description from body.

    The original text is returned as body so the bundled concept keeps the
    same markdown content as the source. Description falls back to the first
    80 characters of the text after the title line. Never raises.
    """
    lines = text.splitlines(keepends=True)

    if lines and lines[0].startswith("# "):
        title = lines[0][2:].strip()
        rest = "".join(lines[1:])
    else:
        title = ""
        rest = text

    body = text

    rest_stripped = rest.strip()
    if rest_stripped:
        collapsed = " ".join(rest_stripped.split())
        desc = collapsed[:80]
        if len(collapsed) > 80:
            desc = desc.rstrip() + "..."
    else:
        desc = ""

    return title, desc, body


def parse_md(text: str) -> tuple[str, str, str]:
    """Parse title, description, body from plain markdown.

    Tries strict parsing first (line 1 '# Title', '>' block).
    Falls back to lenient: title from line 0 if present, description
    derived from first 80 chars of body.

    The returned body preserves the original markdown content; only the
    caller (e.g. ``parse_md_with_frontmatter``) strips input frontmatter.

    Returns (title, description, body). Never raises.
    """
    try:
        return _parse_strict(text)
    except ValueError:
        return _parse_lenient(text)


def _delimiter_line(line: str) -> str:
    """Remove a line ending, but no other whitespace."""
    if line.endswith("\r\n"):
        return line[:-2]
    if line.endswith(("\r", "\n")):
        return line[:-1]
    return line


def _frontmatter_bounds(text: str) -> tuple[list[str], int] | None:
    """Frontmatter lines and closing delimiter index, if fully delimited."""
    lines = text.splitlines(keepends=True)
    if not lines or _delimiter_line(lines[0]) != "---":
        return None
    for index in range(1, len(lines)):
        if _delimiter_line(lines[index]) == "---":
            return lines, index
    return None


def _body_without_frontmatter(text: str) -> str:
    """Return the body after an exact frontmatter block, when present."""
    bounds = _frontmatter_bounds(text)
    if bounds is None:
        return text
    lines, closing = bounds
    return "".join(lines[closing + 1 :]).lstrip("\r\n")


def _is_link_open(token: Any) -> bool:
    """Whether a CommonMark inline token is a Markdown link, not an autolink."""
    return token.type == "link_open" and token.markup != "autolink"


def iter_markdown_links(text: str) -> Iterator[str]:
    """Yield inline and reference-style CommonMark link destinations.

    Images and links inside code are not links here. Autolinks are excluded:
    OKF §6.1 defines body links as inline or reference-style Markdown links.
    """
    for token in _COMMONMARK.parse(text):
        if token.type != "inline":
            continue
        for child in token.children or []:
            if not _is_link_open(child):
                continue
            target = child.attrGet("href")
            if isinstance(target, str):
                yield target


def _index_entry_lines(text: str) -> set[int]:
    """Zero-based lines inside list entries that contain a Markdown link."""
    entry_lines: set[int] = set()
    list_items: list[tuple[int, int, bool]] = []
    for token in _COMMONMARK.parse(text):
        if token.type == "list_item_open" and token.map is not None:
            list_items.append((token.map[0], token.map[1], False))
        elif token.type == "list_item_close" and list_items:
            start, end, has_link = list_items.pop()
            if has_link:
                entry_lines.update(range(start, end))
        elif (
            token.type == "inline"
            and list_items
            and any(_is_link_open(child) for child in token.children or [])
        ):
            start, end, _has_link = list_items[-1]
            list_items[-1] = (start, end, True)
    return entry_lines


def _atx_headings(text: str) -> Iterator[str]:
    """Yield ATX heading titles outside fenced code blocks."""
    fence: tuple[str, int] | None = None
    for line in text.splitlines():
        opening = re.match(r"^[ ]{0,3}(`{3,}|~{3,})", line)
        if opening is not None:
            marker_run = opening.group(1)
            marker = marker_run[0]
            if fence is None:
                fence = (marker, len(marker_run))
            elif fence[0] == marker:
                closing = re.fullmatch(
                    rf"[ ]{{0,3}}{re.escape(marker)}{{{fence[1]},}}[ \t]*",
                    line,
                )
                if closing is not None:
                    fence = None
            continue
        if fence is not None:
            continue
        match = _ATX_HEADING_RE.match(line)
        if match is not None:
            title = re.sub(r"[ \t]+#+[ \t]*$", "", match.group(1)).strip()
            yield title


def _check_index_body(rel: str, text: str) -> list[str]:
    """Warnings for index body lines that are not headings or link entries."""
    body = _body_without_frontmatter(text)
    entry_lines = _index_entry_lines(body)
    warnings: list[str] = []
    for line_number, line in enumerate(body.splitlines(), 1):
        stripped = line.strip()
        if (
            not stripped
            or _ATX_HEADING_RE.match(line)
            or line_number - 1 in entry_lines
        ):
            continue
        warnings.append(
            f"{rel} line {line_number} contains content other than a link entry (§8)"
        )
    return warnings


def _check_log_headings(text: str) -> list[str]:
    """Warn when date-like log headings are not valid ``YYYY-MM-DD`` dates."""
    warnings: list[str] = []
    for title in _atx_headings(_body_without_frontmatter(text)):
        if not _DATE_HEADING_CANDIDATE_RE.fullmatch(title):
            continue
        try:
            valid = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", title))
            if valid:
                date.fromisoformat(title)
        except ValueError:
            valid = False
        if not valid:
            warnings.append(f"log.md date heading '{title}' must use YYYY-MM-DD (§9)")
    return warnings


def parse_md_with_frontmatter(
    text: str,
    *,
    strict: bool = False,
) -> tuple[dict[str, Any], str, str, str]:
    """Parse frontmatter, title, description, and body from markdown.

    Only lines exactly equal to ``---`` delimit frontmatter. In normal mode
    malformed or unclosed frontmatter falls back to plain Markdown. In
    ``strict`` mode it raises ``ValueError``. Duplicate keys are reported
    distinctly in strict mode.

    Returns (frontmatter_dict, title, description, body). ``frontmatter_dict``
    is empty when there is no parseable frontmatter.
    """
    bounds = _frontmatter_bounds(text)
    if bounds is None:
        if strict and _starts_with_frontmatter(text):
            raise ValueError("Unclosed frontmatter block")
        return {}, *parse_md(text)

    lines, closing = bounds
    content = "".join(lines[1:closing])
    try:
        frontmatter = yaml.load(content, Loader=_OKFLoader)
    except DuplicateFrontmatterKeyError as exc:
        if strict:
            raise ValueError(str(exc)) from exc
        return {}, *parse_md(text)
    except yaml.YAMLError as exc:
        if strict:
            raise ValueError(f"Malformed YAML frontmatter: {exc}") from exc
        return {}, *parse_md(text)

    if not isinstance(frontmatter, dict):
        if strict:
            raise ValueError("Frontmatter must be a YAML mapping")
        return {}, *parse_md(text)

    body_source = "".join(lines[closing + 1 :]).lstrip("\r\n")
    title, description, body = parse_md(body_source)
    return frontmatter, title, description, body


def parse_frontmatter(text: str) -> dict[str, Any] | None:
    """Parse YAML frontmatter from an OKF concept file.

    Returns dict of key-value pairs, or None if frontmatter is missing,
    malformed, or not a YAML mapping. Raises ``DuplicateFrontmatterKeyError``
    for duplicate keys.
    """
    bounds = _frontmatter_bounds(text)
    if bounds is None:
        return None

    lines, closing = bounds
    content = "".join(lines[1:closing])
    try:
        result = yaml.load(content, Loader=_OKFLoader)
    except DuplicateFrontmatterKeyError:
        raise
    except yaml.YAMLError:
        return None
    if not isinstance(result, dict):
        return None
    return result


def dump_frontmatter(data: dict[str, Any]) -> str:
    """Serialize a frontmatter mapping as a ``---`` delimited YAML block.

    ``type``, ``title`` and ``description`` are emitted first, in that order,
    when present; all remaining keys keep the order of ``data``. Values the
    safe YAML dumper cannot represent raise, which callers may use for
    validation.
    """
    ordered: dict[str, Any] = {}
    for key in ("type", "title", "description"):
        if key in data:
            ordered[key] = data[key]
    for key, value in data.items():
        if key not in ordered:
            ordered[key] = value
    yaml_text = _dump_yaml(ordered).rstrip("\n")
    return f"---\n{yaml_text}\n---"


def _starts_with_frontmatter(text: str) -> bool:
    """Whether the file opens with a ``---`` frontmatter delimiter."""
    lines = text.splitlines(keepends=True)
    return bool(lines and _delimiter_line(lines[0]) == "---")


# ---------------------------------------------------------------------------
# Link and path-field resolution (§6)
# ---------------------------------------------------------------------------

_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def _strip_angle(value: str) -> str:
    """Remove Markdown angle brackets around a link target."""
    if value.startswith("<") and value.endswith(">"):
        return value[1:-1].strip()
    return value


def _normalized_ref(current_rel: str, value: str) -> str | None:
    """Resolve a URI reference to a normalized bundle-relative path.

    Returns ``None`` for values that are not in-bundle references (empty,
    fragment-only, URI scheme, protocol-relative). The result may still
    escape the bundle root; callers decide whether that is external.
    """
    if not isinstance(value, str):
        return None
    target = _strip_angle(value.strip())
    if not target or target.startswith("#") or target.startswith("//"):
        return None
    if _SCHEME_RE.match(target):
        return None

    path = target.split("#", 1)[0].split("?", 1)[0]
    path = unquote(path)
    if not path:
        return None
    if path.startswith("/"):
        return posixpath.normpath(path.lstrip("/"))
    joined = posixpath.join(posixpath.dirname(current_rel), path)
    return posixpath.normpath(joined)


def _escapes_root(resolved: str) -> bool:
    """Whether a normalized bundle-relative path leaves the bundle root."""
    return (
        posixpath.isabs(resolved)
        or resolved in {"", ".", ".."}
        or resolved.startswith("../")
    )


def resolve_uri_ref(current_rel: str, value: str) -> str | None:
    """Resolve a §6 link target or path field to a bundle-relative path.

    ``current_rel`` is the bundle-relative POSIX path of the file that
    contains the reference (for example ``metrics/income.md``). Values are
    percent-decoded before path resolution; a leading ``/`` resolves from
    the bundle root and any other value from the file's directory. Paths
    are case-sensitive.

    Returns ``None`` for external values (URI scheme, protocol-relative,
    fragment-only, empty), and for values that escape the bundle root.
    """
    resolved = _normalized_ref(current_rel, value)
    if resolved is None or _escapes_root(resolved):
        return None
    return resolved


def is_outside_bundle(current_rel: str, value: str) -> bool:
    """Whether a local URI reference resolves to a path outside the root."""
    resolved = _normalized_ref(current_rel, value)
    return resolved is not None and _escapes_root(resolved)


def resolve_path_field(current_rel: str, value: str) -> str | None:
    """Resolve a §6.2 path field to a bundle-relative path.

    A ``sources[].resource`` may be a scope descriptor (prose) rather than
    a path (§5.1). Such values are not URI references: they contain
    whitespace. They resolve to ``None`` and are not an error.
    """
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw or any(char.isspace() for char in raw):
        return None
    return resolve_uri_ref(current_rel, raw)


def _path_field_value(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def iter_path_fields(
    frontmatter: dict[str, Any],
) -> Iterator[tuple[str, str]]:
    """Yield ``(field name, value)`` for every §6.2 path field.

    The field name is written as the spec names it, for example
    ``sources[].resource`` or ``attester.resource``. A bare mapping where a
    list is expected is treated as a one-item list (§11.2).
    """
    resource = _path_field_value(frontmatter.get("resource"))
    if resource is not None:
        yield "resource", resource

    sources = frontmatter.get("sources")
    if sources is not None and not isinstance(sources, list):
        sources = [sources]
    for entry in sources or []:
        if not isinstance(entry, dict):
            continue
        value = _path_field_value(entry.get("resource"))
        if value is not None:
            yield "sources[].resource", value

    computation = _path_field_value(frontmatter.get("computation"))
    if computation is not None:
        yield "computation", computation

    for key in ("executor", "attester"):
        mapping = frontmatter.get(key)
        if not isinstance(mapping, dict):
            continue
        value = _path_field_value(mapping.get("resource"))
        if value is not None:
            yield f"{key}.resource", value

    superseded = _path_field_value(frontmatter.get("superseded_by"))
    if superseded is not None:
        yield "superseded_by", superseded


def parse_okf_version(value: Any) -> tuple[int, int] | None:
    """Parse an ``okf_version`` value, or return ``None`` when malformed.

    Parse long decimal components in chunks so Python's configurable limit on
    converting a whole string to ``int`` cannot make bundle validation fail.
    """
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"(\d+)\.(\d+)", value.strip())
    if match is None:
        return None

    def decimal(component: str) -> int:
        result = 0
        for start in range(0, len(component), 1000):
            chunk = component[start : start + 1000]
            result = result * (10 ** len(chunk)) + int(chunk)
        return result

    return decimal(match.group(1)), decimal(match.group(2))


def allows_root_fallback(version: tuple[int, int] | None) -> bool:
    """Whether the §12.1 root fallback applies to a declared version."""
    return version is None or version <= (0, 2)


# ---------------------------------------------------------------------------
# Provenance, trust, freshness, and lifecycle (§5)
# ---------------------------------------------------------------------------

# RFC 3339 profile: ``full-date`` or ``date-time`` with a mandatory offset.
_DATE_ONLY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_DATE_TIME_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})"
)
_HUMAN_ACTOR = "human:"


def _as_utc(now: datetime | None) -> datetime:
    """``now`` as an aware UTC datetime; the current instant when omitted."""
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None or now.utcoffset() is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


def parse_timestamp(value: Any) -> datetime | None:
    """Parse one §5 timestamp as an aware UTC datetime.

    Accepts an RFC 3339 ``date-time`` with an offset (quoted string or
    YAML-native ``datetime``), and a ``full-date`` (quoted string or
    YAML-native ``date``), which means the start of that day in UTC. A
    date-time without an offset, or any other value, is invalid and returns
    ``None``.
    """
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            return None
        return value.astimezone(UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if not isinstance(value, str):
        return None

    text = value.strip()
    if _DATE_ONLY_RE.fullmatch(text):
        try:
            day = date.fromisoformat(text)
        except ValueError:
            return None
        return datetime(day.year, day.month, day.day, tzinfo=UTC)
    if not _DATE_TIME_RE.fullmatch(text):
        return None

    normalized = f"{text[:10]}T{text[11:]}"
    if normalized[-1] in "Zz":
        normalized = f"{normalized[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _is_human_actor(actor: str) -> bool:
    """Whether an actor (§7) is ``human:<id>`` with a non-empty id."""
    if not actor.startswith(_HUMAN_ACTOR):
        return False
    return bool(actor[len(_HUMAN_ACTOR) :].strip())


def trust_tier(fm: dict[str, Any], now: datetime | None = None) -> str:
    """The §5.3 trust tier of one concept's frontmatter.

    Returns ``"unverified"``, ``"machine-confirmed"``, or
    ``"human-reviewed"``. Only *current* verification events count: an
    event at or after ``generated.at``, or any event when ``generated`` is
    absent. Events without both ``by`` and ``at`` are ignored. A bare
    ``verified`` mapping is one event (§5.2).

    ``now`` is accepted for a uniform call surface with ``freshness``; the
    tier itself depends only on ``generated.at`` and the events.
    """
    events = fm.get("verified")
    if events is None or events == "" or events == []:
        return "unverified"
    if isinstance(events, dict):
        events = [events]
    elif not isinstance(events, list):
        return "unverified"

    generated = fm.get("generated")
    generated_at: datetime | None = None
    if generated is not None and generated != "" and generated != []:
        if not isinstance(generated, dict):
            return "unverified"
        raw = generated.get("at")
        if raw is None or raw == "":
            # A present generated record without a usable timestamp gives no
            # basis to prove that a verification event is current.
            return "unverified"
        generated_at = parse_timestamp(raw)
        if generated_at is None:
            # A generated timestamp we cannot read leaves no event that
            # can be proven current; stay at the safe, lower tier.
            return "unverified"

    current: list[str] = []
    for event in events:
        if not isinstance(event, dict):
            continue
        actor = event.get("by")
        at = parse_timestamp(event.get("at"))
        if not isinstance(actor, str) or not actor.strip() or at is None:
            continue
        if generated_at is not None and at < generated_at:
            continue
        current.append(actor.strip())

    if not current:
        return "unverified"
    if any(_is_human_actor(actor) for actor in current):
        return "human-reviewed"
    return "machine-confirmed"


def freshness(fm: dict[str, Any], now: datetime | None = None) -> str | None:
    """The §5.5 freshness of one concept: ``fresh``, ``stale``, or ``malformed``.

    A missing, null, or empty ``stale_after`` means no opinion and returns
    ``None``. A value that does not parse as a §5 timestamp returns
    ``"malformed"``; it is never treated as fresh.
    """
    value = fm.get("stale_after")
    if value is None or value == "" or value == []:
        return None
    stale_after = parse_timestamp(value)
    if stale_after is None:
        return "malformed"
    return "stale" if _as_utc(now) >= stale_after else "fresh"


def lifecycle(fm: dict[str, Any]) -> tuple[str, str | None]:
    """The §5.4 lifecycle of one concept as ``(status, superseded_by)``.

    ``status`` defaults to ``"stable"`` when absent, null, or empty. Any
    other string is kept as written, so an unknown status is not stable.
    ``superseded_by`` is the raw path value (resolve it with
    ``resolve_path_field``), or ``None``.
    """
    raw_status = fm.get("status")
    if raw_status is None or raw_status == "" or raw_status == []:
        status = "stable"
    elif isinstance(raw_status, str):
        # Status values are an exact vocabulary; whitespace makes a value
        # unknown and therefore not current.
        status = raw_status
    else:
        status = str(raw_status)

    superseded = fm.get("superseded_by")
    if isinstance(superseded, str) and superseded.strip():
        return status, superseded.strip()
    return status, None


def is_current_status(status: str) -> bool:
    """Whether a lifecycle status counts as current knowledge (§5.4)."""
    return status == "stable"


def _check_root_index_frontmatter(
    fm: dict[str, Any],
) -> tuple[list[str], list[str]]:
    """Errors and warnings for bundle-root ``index.md`` metadata (§8.1)."""
    errors: list[str] = []
    warnings: list[str] = []
    for key in _ROOT_INDEX_STRING_KEYS:
        value = fm.get(key)
        if value is None or value == "" or value == []:
            continue
        if not isinstance(value, str):
            errors.append(f"index.md frontmatter '{key}' must be a string (§8.1)")
    version = fm.get("okf_version")
    if isinstance(version, str) and version != "":
        if not _VERSION_RE.fullmatch(version):
            errors.append(
                "index.md 'okf_version' must have the form '<major>.<minor>' (§12)"
            )
        else:
            declared = parse_okf_version(version)
            supported = parse_okf_version(OKF_VERSION)
            if declared is not None and supported is not None and declared > supported:
                warnings.append(
                    f"index.md declares OKF {version}, newer than supported "
                    f"{OKF_VERSION}; using best-effort consumption (§12)"
                )
    for key in fm:
        if isinstance(key, str) and (
            key in _ROOT_INDEX_STRING_KEYS or key.startswith("x-")
        ):
            continue
        warnings.append(
            f"index.md frontmatter '{key}' is not a §8.1 key; "
            "prefer an 'x-' extension key"
        )
    return errors, warnings


def _check_attested_computation_frontmatter(fm: dict[str, Any]) -> list[str]:
    """Warnings for an Attested Computation contract (§10.2)."""
    warnings: list[str] = []

    def nonempty_string(value: Any) -> bool:
        return isinstance(value, str) and bool(value.strip())

    if not nonempty_string(fm.get("runtime")):
        warnings.append(
            "Attested Computation requires a non-empty string 'runtime' (§10.2)"
        )

    parameters = fm.get("parameters")
    if parameters is not None and parameters != "" and parameters != []:
        if isinstance(parameters, dict):
            entries = [parameters]
        elif isinstance(parameters, list):
            entries = parameters
        else:
            warnings.append(
                "Attested Computation 'parameters' must be a mapping or list (§10.2)"
            )
            entries = []
        for index, entry in enumerate(entries):
            label = f"Attested Computation parameters[{index}]"
            if not isinstance(entry, dict):
                warnings.append(f"{label} must be a mapping (§10.2)")
                continue
            for key in ("name", "type"):
                if not nonempty_string(entry.get(key)):
                    warnings.append(
                        f"{label} requires a non-empty string '{key}' (§10.2)"
                    )
            required = entry.get("required")
            if required is not None and required != "" and required != []:
                if not isinstance(required, bool):
                    warnings.append(f"{label} 'required' must be a boolean (§10.2)")

    for family in ("executor", "attester"):
        value = fm.get(family)
        if value is None or value == "" or value == []:
            continue
        if not isinstance(value, dict):
            warnings.append(
                f"Attested Computation '{family}' must be a mapping (§10.2)"
            )
            continue
        if not nonempty_string(value.get("resource")):
            warnings.append(
                f"Attested Computation '{family}.resource' must be a "
                "non-empty string (§10.2)"
            )
        if family == "executor":
            receipt = value.get("receipt")
            if receipt is not None and receipt != "" and receipt != []:
                receipt_values = [receipt] if isinstance(receipt, str) else receipt
                if not isinstance(receipt_values, list) or any(
                    not nonempty_string(item) for item in receipt_values
                ):
                    warnings.append(
                        "Attested Computation 'executor.receipt' must be a "
                        "string or list of non-empty strings (§10.2)"
                    )

    return warnings


@dataclass
class FileCheck:
    """Result of checking one bundle file against OKF v0.3."""

    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    frontmatter: dict[str, Any] | None = None
    is_concept: bool = False


def check_file(rel: str, text: str) -> FileCheck:
    """Check one bundle file against OKF v0.3 §3.2, §8, and §9.

    ``rel`` is the bundle-relative path with ``/`` separators; the bundle
    root index is ``index.md``. Messages carry no path prefix, so the caller
    can add one.

    A non-reserved ``.md`` file without frontmatter, or whose frontmatter has
    no non-empty string ``type``, is *not a concept*: it produces a warning
    and does not make the bundle non-conformant (§3.2, §11.1). A frontmatter
    block that does not parse as a YAML mapping is still an error.
    """
    name_lower = Path(rel).name.lower()
    try:
        fm = parse_frontmatter(text)
    except DuplicateFrontmatterKeyError as exc:
        return FileCheck(errors=[str(exc)])
    check = FileCheck(frontmatter=fm)

    if name_lower == "index.md":
        if rel == "index.md":
            if fm is not None:
                index_errors, index_warnings = _check_root_index_frontmatter(fm)
                check.errors.extend(index_errors)
                check.warnings.extend(index_warnings)
            elif _starts_with_frontmatter(text):
                check.errors.append("unparseable YAML frontmatter")
            if fm is not None or not _starts_with_frontmatter(text):
                check.warnings.extend(_check_index_body(rel, text))
        elif fm is not None or _starts_with_frontmatter(text):
            check.errors.append("index.md must not contain frontmatter (§8)")
            check.warnings.append("non-root index.md has unexpected frontmatter (§8)")
            if fm is not None:
                check.warnings.extend(_check_index_body(rel, text))
        else:
            check.warnings.extend(_check_index_body(rel, text))
    elif name_lower == "log.md":
        if fm is not None or _starts_with_frontmatter(text):
            check.errors.append("log.md must not contain frontmatter (§9)")
        else:
            check.warnings.extend(_check_log_headings(text))
    elif fm is None:
        if _starts_with_frontmatter(text):
            check.errors.append("unparseable YAML frontmatter")
        else:
            check.warnings.append("not a concept (no frontmatter)")
    else:
        type_value = fm.get("type")
        if not isinstance(type_value, str) or not type_value.strip():
            check.warnings.append("not a concept (no non-empty `type`)")
        else:
            check.is_concept = True
            if type_value == "Attested Computation":
                check.warnings.extend(_check_attested_computation_frontmatter(fm))

    return check


def iter_concept_candidates(root: Path) -> Iterator[Path]:
    """Yield the ``.md`` files under ``root`` that belong to the bundle.

    Files and directories whose names start with ``.`` are not part of the
    bundle (§3.2(4)), and a consumer does not follow symbolic links that
    resolve outside the bundle root (§3.2(5)). Results follow ``Path.rglob``
    order.
    """
    root_abs = root.resolve()
    for path in sorted(root.rglob("*.md")):
        try:
            rel_parts = path.relative_to(root).parts
        except ValueError:
            continue
        if any(part.startswith(".") for part in rel_parts):
            continue
        try:
            path.resolve().relative_to(root_abs)
        except (OSError, ValueError):
            continue
        yield path


def check_conformance(dir_path: Path) -> tuple[list[str], list[str]]:
    """Check OKF v0.3 conformance for a directory (§11).

    Returns (errors, warnings). An empty directory produces no errors.

    Only two things invalidate a bundle (§11.1):

    1. A frontmatter block in a ``.md`` file does not parse as a YAML mapping.
    2. A reserved file (``index.md``, ``log.md``) violates §8 or §9.

    A non-reserved ``.md`` file without a non-empty ``type`` is not a concept;
    it is reported as a warning (§3.2).
    """
    errors: list[str] = []
    warnings: list[str] = []
    for f in iter_concept_candidates(dir_path):
        rel = f.relative_to(dir_path).as_posix()
        try:
            text = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            errors.append(f"{rel}: file is not valid UTF-8")
            continue
        except OSError as exc:
            errors.append(f"{rel}: unreadable file ({exc.strerror or exc})")
            continue
        check = check_file(rel, text)
        errors.extend(f"{rel}: {problem}" for problem in check.errors)
        warnings.extend(f"{rel}: {warning}" for warning in check.warnings)

    return errors, warnings
