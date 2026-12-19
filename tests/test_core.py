"""Unit tests for shared OKF parsing, formatting, and conformance helpers."""

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import yaml

from okf.core import (
    DuplicateFrontmatterKeyError,
    allows_root_fallback,
    build_frontmatter,
    check_conformance,
    check_file,
    freshness,
    is_outside_bundle,
    iter_path_fields,
    lifecycle,
    parse_frontmatter,
    parse_md,
    parse_md_with_frontmatter,
    parse_okf_version,
    parse_timestamp,
    resolve_path_field,
    resolve_uri_ref,
    trust_tier,
    yaml_val,
)

# --- yaml_val ---


def test_yaml_val_returns_json_string():
    value = 'Has: colons and "quotes"'
    encoded = yaml_val(value)

    assert json.loads(encoded) == value


# --- build_frontmatter ---


def _load_frontmatter(text: str) -> dict:
    content = text.split("---\n", 1)[1].rsplit("\n---", 1)[0]
    return yaml.safe_load(content)


def test_build_frontmatter_basic():
    fm = build_frontmatter(
        "tables",
        "Orders",
        "One row.",
        {"by": "okf-cli/0.6.0", "at": "2026-07-04T12:00:00"},
    )

    parsed = _load_frontmatter(fm)
    assert parsed == {
        "type": "tables",
        "title": "Orders",
        "description": "One row.",
        "generated": {"by": "okf-cli/0.6.0", "at": "2026-07-04T12:00:00"},
    }


def test_build_frontmatter_escapes_special_characters():
    fm = build_frontmatter("ref", "Thing: A", 'Has: colons and "quotes"', None)

    parsed = _load_frontmatter(fm)
    assert parsed["type"] == "ref"
    assert parsed["title"] == "Thing: A"
    assert parsed["description"] == 'Has: colons and "quotes"'
    assert "generated" not in parsed


def test_build_frontmatter_omits_empty_title():
    fm = build_frontmatter(
        "ref", "", "Desc here.", {"by": "okf-cli/0.6.0", "at": "2026-07-04T12:00:00"}
    )

    parsed = _load_frontmatter(fm)
    assert "title" not in parsed
    assert parsed["type"] == "ref"
    assert parsed["description"] == "Desc here."
    assert parsed["generated"] == {
        "by": "okf-cli/0.6.0",
        "at": "2026-07-04T12:00:00",
    }


def test_build_frontmatter_preserves_extras():
    fm = build_frontmatter(
        "ref",
        "Title",
        "Desc",
        None,
        extras={
            "tags": ["a", "b"],
            "resource": "https://example.com",
            "status": "stable",
        },
    )

    parsed = _load_frontmatter(fm)
    assert parsed["type"] == "ref"
    assert parsed["title"] == "Title"
    assert parsed["description"] == "Desc"
    assert parsed["tags"] == ["a", "b"]
    assert parsed["resource"] == "https://example.com"
    assert parsed["status"] == "stable"


def test_build_frontmatter_drops_reserved_extras():
    fm = build_frontmatter(
        "ref",
        "Title",
        "Desc",
        {"by": "okf-cli/1.0", "at": "2026-01-01T00:00:00"},
        extras={
            "type": "ignored",
            "generated": {"by": "ignored", "at": "ignored"},
            "okf_version": "0.3",
            "custom": "kept",
        },
    )

    parsed = _load_frontmatter(fm)
    assert parsed["type"] == "ref"
    assert parsed["generated"] == {"by": "okf-cli/1.0", "at": "2026-01-01T00:00:00"}
    assert "okf_version" not in parsed
    assert parsed["custom"] == "kept"


# --- parse_md ---


def test_parse_md_basic():
    text = "# Orders\n\n> One row per order.\n\nBody here."

    title, description, body = parse_md(text)
    assert title == "Orders"
    assert description == "One row per order."
    assert body == text


def test_parse_md_multiline_description():
    text = "# Orders\n\n> Line one\n> Line two\n\nBody."

    title, description, body = parse_md(text)
    assert title == "Orders"
    assert description == "Line one Line two"
    assert body == text


def test_parse_md_no_blank_after_title():
    text = "# Orders\n> Desc\n\nBody."

    title, description, body = parse_md(text)
    assert title == "Orders"
    assert description == "Desc"
    assert body == text


def test_parse_md_missing_title_uses_lenient_fallback():
    text = "No hash\n> Desc\n\nBody."

    assert parse_md(text) == ("", "No hash > Desc Body.", text)


def test_parse_md_missing_description_uses_body():
    text = "# Orders\n\nBody no desc."

    title, description, body = parse_md(text)
    assert title == "Orders"
    assert description == "Body no desc."
    assert body == text


def test_parse_md_empty_title_uses_lenient_fallback():
    text = "# \n> Desc\n\nBody."

    title, description, body = parse_md(text)
    assert title == ""
    assert description == "> Desc Body."
    assert body == text


def test_parse_md_only_title_and_description():
    text = "# Orders\n> Just a description"

    title, description, body = parse_md(text)
    assert title == "Orders"
    assert description == "Just a description"
    assert body == text


def test_parse_md_preserves_trailing_newline_in_body():
    text = "# Orders\n> Desc\n\nBody\n"

    title, description, body = parse_md(text)
    assert title == "Orders"
    assert description == "Desc"
    assert body == text


def test_parse_md_truncates_lenient_description():
    long_body = "x" * 120

    assert parse_md(long_body) == ("", "x" * 80 + "...", long_body)


def test_parse_md_empty_file():
    assert parse_md("") == ("", "", "")


# --- parse_frontmatter ---


def test_parse_frontmatter_basic():
    text = "---\ntype: table\ntitle: Orders\n---\n\nBody."

    assert parse_frontmatter(text) == {"type": "table", "title": "Orders"}


def test_parse_frontmatter_missing_opening():
    assert parse_frontmatter("type: table\n---\nBody.") is None


def test_parse_frontmatter_missing_closing():
    assert parse_frontmatter("---\ntype: table\nBody.") is None


@pytest.mark.parametrize("yaml_content", ["", "null", "~"])
def test_parse_frontmatter_requires_a_yaml_mapping(yaml_content: str):
    assert parse_frontmatter(f"---\n{yaml_content}\n---\nBody.") is None


def test_parse_frontmatter_empty_file():
    assert parse_frontmatter("") is None


def test_parse_frontmatter_supports_yaml_values():
    text = "---\ntype: table\ntags: [sales, orders]\n---\n\nBody."

    assert parse_frontmatter(text) == {
        "type": "table",
        "tags": ["sales", "orders"],
    }


def test_parse_frontmatter_malformed_yaml():
    text = '---\ntype: table\ntitle: "unclosed\n---\n\nBody.'

    assert parse_frontmatter(text) is None


def test_parse_frontmatter_rejects_non_dict():
    text = "---\n- just\n- a\n- list\n---\n\nBody."

    assert parse_frontmatter(text) is None


@pytest.mark.parametrize("opening", ["----", "---foo", "--- "])
def test_frontmatter_opening_delimiter_must_be_exact(opening: str):
    text = f"{opening}\ntype: ref\n---\n\nBody."

    assert parse_frontmatter(text) is None
    fm, _title, _description, body = parse_md_with_frontmatter(text)
    assert fm == {}
    assert body == text


def test_frontmatter_closing_delimiter_must_be_exact():
    text = "---\ntype: ref\n --- \n\nBody."

    assert parse_frontmatter(text) is None
    fm, _title, _description, body = parse_md_with_frontmatter(text)
    assert fm == {}
    assert body == text
    check = check_file("bad.md", text)
    assert check.errors == ["unparseable YAML frontmatter"]


def test_frontmatter_delimiters_accept_crlf():
    text = "---\r\ntype: ref\r\n---\r\n\r\nBody."

    assert parse_frontmatter(text) == {"type": "ref"}
    assert parse_md_with_frontmatter(text)[3] == "Body."


def test_parse_frontmatter_detects_duplicate_keys():
    text = "---\ntype: ref\ntype: Metric\n---\n\nBody."

    with pytest.raises(DuplicateFrontmatterKeyError, match="duplicate YAML key 'type'"):
        parse_frontmatter(text)
    assert check_file("duplicate.md", text).errors == [
        "duplicate YAML key 'type' in frontmatter"
    ]


def test_check_conformance_reports_duplicate_key_message(tmp_path: Path):
    (tmp_path / "duplicate.md").write_text("---\ntype: ref\ntype: Metric\n---\n\nBody.")

    errors, warnings = check_conformance(tmp_path)

    assert errors == ["duplicate.md: duplicate YAML key 'type' in frontmatter"]
    assert warnings == []


def test_parse_md_with_frontmatter_duplicate_key_is_rejected_in_strict_mode():
    text = "---\ntype: ref\ntype: Metric\n---\n\nBody."

    with pytest.raises(ValueError, match="duplicate YAML key 'type'"):
        parse_md_with_frontmatter(text, strict=True)


def test_parse_frontmatter_uses_yaml_12_core_scalars_and_keeps_timestamps():
    text = (
        "---\n"
        "values: [yes, no, on, off, true, false]\n"
        "leading_zero: 012\n"
        "binary: 0b11\n"
        "octal: 0o12\n"
        "hex: 0x10\n"
        "decimal: +12\n"
        "exponent: 1e3\n"
        "sexagesimal: 1:20\n"
        "empty: null\n"
        "generated_at: 2026-06-30T14:00:00Z\n"
        "---\n"
    )

    frontmatter = parse_frontmatter(text)

    assert frontmatter == {
        "values": ["yes", "no", "on", "off", True, False],
        "leading_zero": 12,
        "binary": "0b11",
        "octal": 10,
        "hex": 16,
        "decimal": 12,
        "exponent": 1000.0,
        "sexagesimal": "1:20",
        "empty": None,
        "generated_at": datetime(2026, 6, 30, 14, tzinfo=UTC),
    }


def test_yaml_12_core_does_not_resolve_separators_or_signed_base_prefixes():
    text = (
        "---\n"
        "strings: [1_000, 1_0.5, -0xA, +0o7, -.nan]\n"
        "numbers: [-012, +012, 012.5, 012e2, !!float 12]\n"
        "---\n"
    )

    assert parse_frontmatter(text) == {
        "strings": ["1_000", "1_0.5", "-0xA", "+0o7", "-.nan"],
        "numbers": [-12, 12, 12.5, 1200.0, 12.0],
    }


def test_numeric_type_with_leading_zero_is_not_a_concept():
    result = check_file("concept.md", "---\ntype: 012\n---\n")

    assert not result.is_concept
    assert result.errors == []
    assert result.frontmatter == {"type": 12}


# --- check_conformance ---


def test_check_conformance_accepts_valid_bundle(tmp_path: Path):
    (tmp_path / "concept.md").write_text("---\ntype: ref\n---\n\nBody.")
    (tmp_path / "index.md").write_text("# Contents")
    (tmp_path / "log.md").write_text("## 2026-01-01")

    assert check_conformance(tmp_path) == ([], [])


def test_check_conformance_non_concepts_are_warnings(tmp_path: Path):
    (tmp_path / "missing.md").write_text("# Title\n\nBody.")
    (tmp_path / "no_type.md").write_text("---\ntitle: Thing\n---\n\nBody.")
    (tmp_path / "empty_type.md").write_text("---\ntype: \n---\n\nBody.")

    errors, warnings = check_conformance(tmp_path)

    assert errors == []
    assert warnings == [
        "empty_type.md: not a concept (no non-empty `type`)",
        "missing.md: not a concept (no frontmatter)",
        "no_type.md: not a concept (no non-empty `type`)",
    ]


def test_check_conformance_validates_reserved_frontmatter(tmp_path: Path):
    (tmp_path / "index.md").write_text("---\ntitle: Acme\n---\n\n# Contents")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "index.md").write_text("---\ntype: index\n---\n")
    (tmp_path / "log.md").write_text("---\nversion: 1\n---\n")

    errors, warnings = check_conformance(tmp_path)

    assert warnings == [
        "nested/index.md: non-root index.md has unexpected frontmatter (§8)"
    ]
    assert errors == [
        "log.md: log.md must not contain frontmatter (§9)",
        "nested/index.md: index.md must not contain frontmatter (§8)",
    ]


def test_check_conformance_allows_root_index_metadata(tmp_path: Path):
    (tmp_path / "index.md").write_text(
        '---\nokf_version: "0.3"\ntitle: Acme retail\n'
        "description: Tables and metrics for Acme retail.\n"
        "license: CC-BY-4.0\nx-acme-owner: team:data\n---\n\n# Contents"
    )

    assert check_conformance(tmp_path) == ([], [])


def test_check_conformance_warns_on_non_extension_root_index_key(tmp_path: Path):
    (tmp_path / "index.md").write_text(
        '---\nokf_version: "0.3"\nowner: team:data\n---\n\n# Contents'
    )

    errors, warnings = check_conformance(tmp_path)

    assert errors == []
    assert warnings == [
        "index.md: index.md frontmatter 'owner' is not a §8.1 key; "
        "prefer an 'x-' extension key"
    ]


def test_check_conformance_warns_on_newer_okf_version(tmp_path: Path):
    (tmp_path / "index.md").write_text('---\nokf_version: "0.4"\n---\n\n# Contents')

    errors, warnings = check_conformance(tmp_path)

    assert errors == []
    assert warnings == [
        "index.md: index.md declares OKF 0.4, newer than supported 0.3; "
        "using best-effort consumption (§12)"
    ]


def test_check_conformance_rejects_invalid_root_index_metadata(tmp_path: Path):
    (tmp_path / "index.md").write_text(
        '---\nokf_version: "0.3"\ntitle: [not, a, string]\n---\n\n# Contents'
    )

    errors, warnings = check_conformance(tmp_path)

    assert warnings == []
    assert errors == ["index.md: index.md frontmatter 'title' must be a string (§8.1)"]


def test_check_conformance_rejects_unquoted_root_okf_version(tmp_path: Path):
    (tmp_path / "index.md").write_text("---\nokf_version: 0.3\n---\n\n# Contents")

    errors, warnings = check_conformance(tmp_path)

    assert warnings == []
    assert errors == [
        "index.md: index.md frontmatter 'okf_version' must be a string (§8.1)"
    ]


def test_check_conformance_warns_on_unexpected_index_body(tmp_path: Path):
    (tmp_path / "index.md").write_text(
        '---\nokf_version: "0.3"\n---\n\n# Contents\n\nThis is prose.'
    )

    errors, warnings = check_conformance(tmp_path)

    assert errors == []
    assert warnings == [
        "index.md: index.md line 3 contains content other than a link entry (§8)"
    ]


def test_check_conformance_warns_on_prose_with_a_link_in_index(tmp_path: Path):
    (tmp_path / "index.md").write_text(
        "# Contents\n\nSee [orders](orders.md) for details.\n"
    )

    errors, warnings = check_conformance(tmp_path)

    assert errors == []
    assert warnings == [
        "index.md: index.md line 3 contains content other than a link entry (§8)"
    ]


def test_check_conformance_accepts_link_list_entries_in_index(tmp_path: Path):
    (tmp_path / "index.md").write_text(
        "# Contents\n\n* [Orders](orders.md) - Orders table.\n"
        "  Description continues on this line.\n"
    )

    assert check_conformance(tmp_path) == ([], [])


@pytest.mark.parametrize("heading", ["## 2026/05/22", "2026/05/22\n----------"])
def test_check_conformance_rejects_malformed_log_date_heading(
    tmp_path: Path, heading: str
):
    (tmp_path / "log.md").write_text(f"# Update log\n\n{heading}\n\n* Changed.")

    errors, warnings = check_conformance(tmp_path)

    assert errors == [
        "log.md: log.md date heading '2026/05/22' must use YYYY-MM-DD (§9)"
    ]
    assert warnings == []


def test_check_conformance_ignores_dot_paths(tmp_path: Path):
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "secret.md").write_text("No frontmatter.")
    (tmp_path / ".dot.md").write_text("No frontmatter.")
    (tmp_path / "ok.md").write_text("---\ntype: ref\n---\n\nBody.")

    assert check_conformance(tmp_path) == ([], [])


def test_check_conformance_ignores_symlinks_outside_root(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "escape.md").write_text("No frontmatter.")
    root = tmp_path / "bundle"
    root.mkdir()
    (root / "ok.md").write_text("---\ntype: ref\n---\n\nBody.")
    (root / "escape.md").symlink_to(outside / "escape.md")

    assert check_conformance(root) == ([], [])


def test_check_conformance_reports_unparseable_frontmatter(tmp_path: Path):
    (tmp_path / "bad.md").write_text("---\ntype: [unclosed\n---\n\nBody.")

    errors, warnings = check_conformance(tmp_path)

    assert warnings == []
    assert errors == ["bad.md: unparseable YAML frontmatter"]


def test_check_conformance_reports_non_utf8_files(tmp_path: Path):
    (tmp_path / "bad.md").write_bytes(b"\xff\xfe")

    errors, warnings = check_conformance(tmp_path)

    assert warnings == []
    assert errors == ["bad.md: file is not valid UTF-8"]


def test_check_conformance_warns_on_invalid_attested_computation_contract():
    text = (
        "---\ntype: Attested Computation\n"
        "parameters:\n  - {type: string}\n  - {name: year}\n"
        "executor: invalid\nattester: {resource: ''}\n---\n\nBody."
    )

    check = check_file("computation.md", text)

    assert check.errors == []
    assert check.is_concept is True
    assert any("requires a non-empty string 'runtime'" in w for w in check.warnings)
    assert any("parameters[0] requires" in w for w in check.warnings)
    assert any("parameters[1] requires" in w for w in check.warnings)
    assert any("'executor' must be a mapping" in w for w in check.warnings)
    assert any("'attester.resource'" in w for w in check.warnings)


# --- parse_md_with_frontmatter ---


def test_parse_md_with_frontmatter_basic():
    text = "---\ntype: ref\ntags: [a, b]\n---\n\n# Title\n\n> Desc\n\nBody."

    fm, title, description, body = parse_md_with_frontmatter(text)

    assert fm == {"type": "ref", "tags": ["a", "b"]}
    assert title == "Title"
    assert description == "Desc"
    assert body == "# Title\n\n> Desc\n\nBody."


def test_parse_md_with_frontmatter_no_frontmatter():
    text = "# Title\n\n> Desc\n\nBody."

    fm, title, description, body = parse_md_with_frontmatter(text)

    assert fm == {}
    assert title == "Title"
    assert description == "Desc"
    assert body == text


def test_parse_md_with_frontmatter_title_override():
    text = "---\ntitle: Frontmatter Title\n---\n\n# Body Title\n\n> Desc\n\nBody."

    fm, title, description, body = parse_md_with_frontmatter(text)

    assert fm == {"title": "Frontmatter Title"}
    assert title == "Body Title"
    assert description == "Desc"
    assert body == "# Body Title\n\n> Desc\n\nBody."


def test_parse_md_with_frontmatter_empty_frontmatter_falls_back():
    text = "---\n---\n\n# Title\n\n> Desc\n\nBody."

    fm, title, _description, body = parse_md_with_frontmatter(text)

    assert fm == {}
    assert title == ""
    assert body == text


@pytest.mark.parametrize("yaml_content", ["", "null", "~"])
def test_parse_md_with_frontmatter_non_mapping_strict_raises(yaml_content: str):
    text = f"---\n{yaml_content}\n---\n\nBody."

    with pytest.raises(ValueError, match="YAML mapping"):
        parse_md_with_frontmatter(text, strict=True)


def test_parse_md_with_frontmatter_malformed_normal_fallback():
    text = "---\ntype: [unclosed\n---\n\n# Title\n\n> Desc\n\nBody."

    fm, title, description, body = parse_md_with_frontmatter(text)

    assert fm == {}
    assert "---" in body


def test_parse_md_with_frontmatter_malformed_strict_raises():
    text = "---\ntype: [unclosed\n---\n\n# Title\n\n> Desc\n\nBody."

    with pytest.raises(ValueError, match="Malformed YAML frontmatter"):
        parse_md_with_frontmatter(text, strict=True)


def test_parse_md_with_frontmatter_unclosed_strict_raises():
    text = "---\ntype: ref\n\n# Title\n\nBody."

    with pytest.raises(ValueError, match="Unclosed frontmatter"):
        parse_md_with_frontmatter(text, strict=True)


def test_parse_md_with_frontmatter_non_dict_strict_raises():
    text = "---\n- one\n- two\n---\n\nBody."

    with pytest.raises(ValueError, match="YAML mapping"):
        parse_md_with_frontmatter(text, strict=True)


# --- resolution (§6) ---


def test_resolve_uri_ref_file_relative():
    assert resolve_uri_ref("a/b.md", "c.md") == "a/c.md"
    assert resolve_uri_ref("a/b.md", "./c.md") == "a/c.md"
    assert resolve_uri_ref("a/b.md", "../d/e.md") == "d/e.md"


def test_resolve_uri_ref_root_relative():
    assert resolve_uri_ref("a/b.md", "/tables/x.md") == "tables/x.md"


def test_resolve_uri_ref_percent_decodes():
    assert resolve_uri_ref("a/b.md", "my%20concept.md") == "a/my concept.md"
    assert resolve_uri_ref("a/b.md", "/sub/my%20concept.md") == "sub/my concept.md"


def test_resolve_uri_ref_drops_fragment_and_query():
    assert resolve_uri_ref("a/b.md", "c.md#section") == "a/c.md"
    assert resolve_uri_ref("a/b.md", "c.md?raw=1") == "a/c.md"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "#anchor",
        "https://example.com/x.md",
        "mailto:a@b.com",
        "//example.com/x.md",
        "<>",
    ],
)
def test_resolve_uri_ref_external_values(value: str):
    assert resolve_uri_ref("a/b.md", value) is None


@pytest.mark.parametrize("value", ["../../escape.md", "/../escape.md"])
def test_resolve_uri_ref_rejects_escape(value: str):
    assert resolve_uri_ref("a/b.md", value) is None


def test_resolve_uri_ref_is_case_sensitive():
    assert resolve_uri_ref("a/b.md", "C.md") == "a/C.md"


def test_is_outside_bundle_distinguishes_external_from_escape():
    assert is_outside_bundle("a/b.md", "../../escape.md") is True
    assert is_outside_bundle("a/b.md", "https://example.com") is False
    assert is_outside_bundle("a/b.md", "c.md") is False
    assert is_outside_bundle("a/b.md", "../") is False
    assert is_outside_bundle("a.md", "./") is False
    assert is_outside_bundle("a.md", "/") is False


def test_resolve_path_field_resolves_paths():
    assert resolve_path_field("a/b.md", "/references/x.sql") == "references/x.sql"
    assert resolve_path_field("a/b.md", "../metrics/y.md") == "metrics/y.md"


def test_resolve_path_field_ignores_scope_descriptors():
    assert resolve_path_field("a/b.md", "all queries in BigQuery project X") is None
    assert resolve_path_field("a/b.md", "https://example.com/x") is None
    assert resolve_path_field("a/b.md", "") is None


def test_iter_path_fields_covers_every_family():
    frontmatter = {
        "resource": "/resources/table.csv",
        "sources": [
            {"resource": "https://example.com/a"},
            {"resource": "all queries in project X"},
            {"title": "no resource"},
        ],
        "computation": "/computations/revenue.md",
        "executor": {"resource": "/references/run.md"},
        "attester": {"resource": "/references/check.py"},
        "superseded_by": "/metrics/new.md",
    }

    assert list(iter_path_fields(frontmatter)) == [
        ("resource", "/resources/table.csv"),
        ("sources[].resource", "https://example.com/a"),
        ("sources[].resource", "all queries in project X"),
        ("computation", "/computations/revenue.md"),
        ("executor.resource", "/references/run.md"),
        ("attester.resource", "/references/check.py"),
        ("superseded_by", "/metrics/new.md"),
    ]


def test_iter_path_fields_accepts_a_bare_source_mapping():
    assert list(iter_path_fields({"sources": {"resource": "a.csv"}})) == [
        ("sources[].resource", "a.csv")
    ]


# --- version (§12.1) ---


def test_parse_okf_version():
    assert parse_okf_version("0.3") == (0, 3)
    assert parse_okf_version(" 1.10 ") == (1, 10)
    assert parse_okf_version("v0.3") is None
    assert parse_okf_version(0.3) is None
    assert parse_okf_version(None) is None


def test_allows_root_fallback_only_for_02_or_earlier():
    assert allows_root_fallback(None) is True
    assert allows_root_fallback((0, 2)) is True
    assert allows_root_fallback((0, 1)) is True
    assert allows_root_fallback((0, 3)) is False
    assert allows_root_fallback((1, 0)) is False


# --- provenance, trust, freshness, and lifecycle (§5) ---


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-06-30", datetime(2026, 6, 30, tzinfo=UTC)),
        ("2026-06-30T14:00:00Z", datetime(2026, 6, 30, 14, tzinfo=UTC)),
        (
            "2026-06-30T16:00:00+02:00",
            datetime(2026, 6, 30, 14, tzinfo=UTC),
        ),
        (date(2026, 6, 30), datetime(2026, 6, 30, tzinfo=UTC)),
        (
            datetime(2026, 6, 30, 16, tzinfo=UTC),
            datetime(2026, 6, 30, 16, tzinfo=UTC),
        ),
    ],
)
def test_parse_timestamp_accepts_rfc3339_and_yaml_native(value, expected):
    assert parse_timestamp(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "2026-06-30T14:00:00",
        "2026-02-30",
        "2026-06-30T14:00Z",
        "not-a-date",
        20260630,
        datetime(2026, 6, 30, 14),
    ],
)
def test_parse_timestamp_rejects_malformed_values(value):
    assert parse_timestamp(value) is None


def test_trust_tier_normalizes_bare_verification_and_uses_current_events():
    assert (
        trust_tier(
            {
                "generated": {"at": "2026-06-20T00:00:00Z"},
                "verified": {"by": "human:alice", "at": "2026-06-25T00:00:00Z"},
            }
        )
        == "human-reviewed"
    )
    assert (
        trust_tier(
            {
                "generated": {"at": "2026-06-25"},
                "verified": [
                    {"by": "human:alice", "at": "2026-06-20"},
                    {"by": "process:nightly", "at": "2026-06-26"},
                ],
            }
        )
        == "machine-confirmed"
    )


def test_trust_tier_ignores_incomplete_events():
    assert (
        trust_tier(
            {
                "verified": [
                    {"by": "human:alice"},
                    {"at": "2026-06-26"},
                    {"by": "human:bob", "at": "invalid"},
                ]
            }
        )
        == "unverified"
    )


def test_trust_tier_without_generated_uses_any_valid_verification():
    assert (
        trust_tier({"verified": {"by": "process:nightly", "at": "2026-06-26"}})
        == "machine-confirmed"
    )
    assert trust_tier({"verified": {"by": "human:", "at": "2026-06-26"}}) == (
        "machine-confirmed"
    )


def test_trust_tier_requires_timestamp_when_generated_is_present():
    assert (
        trust_tier(
            {
                "generated": {"by": "agent/tool"},
                "verified": {"by": "human:alice", "at": "2026-06-26"},
            }
        )
        == "unverified"
    )
    # Null has the same meaning as an absent key under §11.2.
    assert (
        trust_tier(
            {
                "generated": None,
                "verified": {"by": "human:alice", "at": "2026-06-26"},
            }
        )
        == "human-reviewed"
    )


def test_freshness_distinguishes_missing_fresh_stale_and_malformed():
    now = datetime(2026, 6, 30, tzinfo=UTC)

    assert freshness({}, now) is None
    assert freshness({"stale_after": None}, now) is None
    assert freshness({"stale_after": ""}, now) is None
    assert freshness({"stale_after": []}, now) is None
    assert freshness({"stale_after": "2026-07-01"}, now) == "fresh"
    assert freshness({"stale_after": "2026-06-30"}, now) == "stale"
    assert freshness({"stale_after": "not-a-date"}, now) == "malformed"


def test_lifecycle_defaults_and_preserves_unknown_status():
    assert lifecycle({}) == ("stable", None)
    assert lifecycle({"status": []}) == ("stable", None)
    assert lifecycle({"status": "", "superseded_by": "/new.md"}) == (
        "stable",
        "/new.md",
    )
    assert lifecycle({"status": "weird", "superseded_by": 2}) == ("weird", None)
    assert lifecycle({"status": " stable "}) == (" stable ", None)
