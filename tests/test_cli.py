"""CLI tests — only typer-specific behavior (exit codes, error messages)."""

import json
from pathlib import Path

from typer.testing import CliRunner

from okf.cli import app

runner = CliRunner()


def _write(dir_path: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        p = dir_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# bundle — exit codes & error messages
# ---------------------------------------------------------------------------


def test_bundle_no_force_shows_flag(tmp_path: Path):
    src = tmp_path / "src"
    dst = tmp_path / "out"
    src.mkdir()
    dst.mkdir()
    _write(src, {"tables/a.md": "# A\n\n> Desc.\n"})

    result = runner.invoke(app, ["bundle", str(src), str(dst)])
    assert result.exit_code == 1
    assert "--force" in result.output


def test_bundle_same_dir_shows_different(tmp_path: Path):
    src = tmp_path / "src"
    src.mkdir()
    _write(src, {"tables/a.md": "# A\n\n> Desc.\n"})

    result = runner.invoke(app, ["bundle", str(src), str(src), "--force"])
    assert result.exit_code == 1
    assert "must be different" in result.output


def test_bundle_missing_input_shows_not_found(tmp_path: Path):
    result = runner.invoke(app, ["bundle", str(tmp_path / "nope")])
    assert result.exit_code == 1
    assert "not found" in " ".join(result.output.split())


def test_bundle_empty_dir_shows_error(tmp_path: Path):
    src = tmp_path / "src"
    src.mkdir()

    result = runner.invoke(app, ["bundle", str(src), str(tmp_path / "out")])
    assert result.exit_code == 1
    assert "No markdown files" in result.output


def test_bundle_force_shows_replaced(tmp_path: Path):
    src = tmp_path / "src"
    dst = tmp_path / "out"
    src.mkdir()
    dst.mkdir()
    _write(src, {"tables/a.md": "# A\n\n> Desc.\n"})

    result = runner.invoke(app, ["bundle", str(src), str(dst), "--force"])
    assert result.exit_code == 0
    assert "Replaced existing" in result.output


def test_bundle_strict_shows_error(tmp_path: Path):
    src = tmp_path / "src"
    dst = tmp_path / "out"
    src.mkdir()
    _write(
        src,
        {
            "tables/orders.md": ("# Orders\n\n> One row.\n\nSee [C](customers.md)."),
        },
    )

    result = runner.invoke(app, ["bundle", str(src), str(dst), "--strict"])
    assert result.exit_code == 1
    assert "strict link check failed" in result.output
    assert not (dst / "AGENTS.md").exists()


def test_bundle_dry_run_no_writes(tmp_path: Path):
    src = tmp_path / "src"
    dst = tmp_path / "out"
    src.mkdir()
    _write(src, {"tables/a.md": "# A\n\n> Desc.\n"})

    result = runner.invoke(app, ["bundle", str(src), str(dst), "--dry-run"])
    assert result.exit_code == 0
    assert "Dry run" in result.output
    assert "Would convert" in result.output
    assert not dst.exists()


def test_bundle_dry_run_existing_output_no_force(tmp_path: Path):
    src = tmp_path / "src"
    dst = tmp_path / "out"
    src.mkdir()
    dst.mkdir()
    _write(src, {"tables/a.md": "# A\n\n> Desc.\n"})

    result = runner.invoke(app, ["bundle", str(src), str(dst), "--dry-run"])
    assert result.exit_code == 0
    assert "Dry run" in result.output
    assert "--force" not in result.output
    assert dst.exists()


def test_bundle_dry_run_shows_warnings(tmp_path: Path):
    src = tmp_path / "src"
    dst = tmp_path / "out"
    src.mkdir()
    _write(
        src,
        {"tables/orders.md": "# Orders\n\n> One row.\n\nSee [C](customers.md)."},
    )

    result = runner.invoke(app, ["bundle", str(src), str(dst), "--dry-run"])
    assert result.exit_code == 0
    normalized = " ".join(result.output.split())
    assert "not found in bundle" in normalized
    assert not dst.exists()


def test_bundle_dry_run_strict_exits_on_error(tmp_path: Path):
    src = tmp_path / "src"
    dst = tmp_path / "out"
    src.mkdir()
    _write(
        src,
        {"tables/orders.md": "# Orders\n\n> One row.\n\nSee [C](customers.md)."},
    )

    result = runner.invoke(app, ["bundle", str(src), str(dst), "--dry-run", "--strict"])
    assert result.exit_code == 1
    assert "strict link check failed" in result.output
    assert not dst.exists()


# ---------------------------------------------------------------------------
# validate — exit codes & error messages
# ---------------------------------------------------------------------------


def test_validate_help_names_okf_v03():
    result = runner.invoke(app, ["validate", "--help"])

    assert result.exit_code == 0
    assert "OKF v0.3 bundle" in result.output


def test_validate_reports_malformed_log_date_as_error(tmp_path: Path):
    d = tmp_path / "bundle"
    d.mkdir()
    _write(d, {"concept.md": "---\ntype: ref\n---\n\nBody."})
    (d / "log.md").write_text("# Log\n\n## 2026/05/22\n* Changed.")

    result = runner.invoke(app, ["validate", str(d)])

    assert result.exit_code == 1
    assert "Error: log.md: log.md date heading" in result.output


def test_validate_no_md_shows_error(tmp_path: Path):
    d = tmp_path / "empty"
    d.mkdir()

    result = runner.invoke(app, ["validate", str(d)])
    assert result.exit_code == 1
    assert "No .md files" in result.output


def test_validate_not_a_dir_shows_error(tmp_path: Path):
    f = tmp_path / "file"
    f.write_text("hello")

    result = runner.invoke(app, ["validate", str(f)])
    assert result.exit_code == 1
    assert "not a directory" in result.output


def test_validate_shows_error_and_warning_counts(tmp_path: Path):
    d = tmp_path / "bundle"
    d.mkdir()
    _write(
        d,
        {
            "good.md": "---\ntype: ref\n---\n\nBody.",
            "unparseable.md": "---\ntype: [unclosed\n---\n\nBody.",
            "README.md": "No frontmatter.",
        },
    )
    (d / "log.md").write_text("---\nversion: 1\n---\n\n## Log")

    result = runner.invoke(app, ["validate", str(d)])
    assert result.exit_code == 1
    assert "2 errors" in result.output
    assert "1 warnings" in result.output
    assert "2 ok" in result.output


def test_validate_non_concepts_only_warn(tmp_path: Path):
    d = tmp_path / "bundle"
    d.mkdir()
    _write(
        d,
        {
            "good.md": "---\ntype: ref\n---\n\nBody.",
            "README.md": "No frontmatter.",
            "CONTRIBUTING.md": "---\ntitle: Contributing\n---\n\nBody.",
        },
    )

    result = runner.invoke(app, ["validate", str(d)])
    assert result.exit_code == 0
    assert "Warning: README.md: not a concept (no frontmatter)" in result.output
    assert "Warning: CONTRIBUTING.md: not a concept" in result.output


# ---------------------------------------------------------------------------
# list — exit codes & error messages
# ---------------------------------------------------------------------------


def test_list_non_conformant_shows_message(tmp_path: Path):
    d = tmp_path / "raw"
    d.mkdir()
    _write(d, {"notes.md": "---\ntype: [unclosed\n---\n\nBody."})

    result = runner.invoke(app, ["list", str(d)])
    assert result.exit_code == 1
    assert "not an OKF-conformant bundle" in result.output


def test_list_empty_shows_message(tmp_path: Path):
    d = tmp_path / "bundle"
    d.mkdir()

    result = runner.invoke(app, ["list", str(d)])
    assert result.exit_code == 1
    assert "No concepts found" in result.output


def test_list_shows_table(tmp_path: Path):
    d = tmp_path / "bundle"
    d.mkdir()
    _write(
        d,
        {
            "tables/orders.md": (
                "---\n"
                "type: tables\n"
                "title: Orders\n"
                "description: Customer orders.\n"
                "---\n\n"
                "Body."
            ),
            "datasets/sales.md": (
                "---\n"
                "type: datasets\n"
                "title: Sales\n"
                "description: Sales data.\n"
                "---\n\n"
                "Body."
            ),
        },
    )

    result = runner.invoke(app, ["list", str(d)])
    assert result.exit_code == 0
    assert "Type" in result.output
    assert "Title" in result.output
    assert "Description" in result.output
    assert "ID" in result.output
    assert "Orders" in result.output
    assert "Customer orders." in result.output
    assert "tables/orders" in result.output
    assert "okf read" in result.output


def test_list_falls_back_to_stem_for_missing_title(tmp_path: Path):
    d = tmp_path / "bundle"
    d.mkdir()
    _write(
        d,
        {
            "tables/bad.md": ("---\ntype: tables\n---\n\nBody."),
        },
    )

    result = runner.invoke(app, ["list", str(d)])
    assert result.exit_code == 0
    assert "bad" in result.output


def test_list_shows_status_and_current_hides_non_stable(tmp_path: Path):
    d = tmp_path / "bundle"
    d.mkdir()
    _write(
        d,
        {
            "stable.md": "---\ntype: Metric\n---\n\nStable.\n",
            "deprecated.md": (
                "---\ntype: Metric\nstatus: deprecated\n---\n\nDeprecated.\n"
            ),
            "unknown.md": "---\ntype: Metric\nstatus: weird\n---\n\nUnknown.\n",
        },
    )

    all_entries = runner.invoke(app, ["list", str(d)])
    current_entries = runner.invoke(app, ["list", str(d), "--current"])

    assert all_entries.exit_code == 0
    assert "Status" in all_entries.output
    assert "deprecated" in all_entries.output
    assert "weird" in all_entries.output
    assert current_entries.exit_code == 0
    assert "stable" in current_entries.output
    assert "deprecated" not in current_entries.output
    assert "unknown" not in current_entries.output


def test_list_json_includes_full_and_computed_metadata(tmp_path: Path):
    d = tmp_path / "bundle"
    d.mkdir()
    _write(
        d,
        {
            "metric.md": (
                "---\ntype: Metric\ntitle: Revenue\n"
                "verified: {by: 'human:alice', at: '2026-06-25T00:00:00Z'}\n"
                "stale_after: '2026-12-31'\ntags: [finance]\n---\n\nBody.\n"
            ),
        },
    )

    result = runner.invoke(app, ["list", str(d), "--json"])

    assert result.exit_code == 0, result.output
    entry = json.loads(result.output)[0]
    assert entry["trust"] == "human-reviewed"
    assert entry["status"] == "stable"
    assert entry["fresh"] in {"fresh", "stale"}
    assert entry["frontmatter"]["tags"] == ["finance"]


def test_list_json_does_not_wrap_stdout(tmp_path: Path):
    description = "A long description with [literal markup]. " * 10 + "End."
    _write(
        tmp_path,
        {"metric.md": f"---\ntype: Metric\ndescription: {description}\n---\n"},
    )

    result = runner.invoke(
        app, ["list", str(tmp_path), "--json"], env={"COLUMNS": "60"}
    )

    assert result.exit_code == 0, result.output
    entry = json.loads(result.stdout)[0]
    assert entry["description"] == description
    assert entry["frontmatter"]["description"] == description


def test_list_json_fails_cleanly_on_nonfinite_yaml_number(tmp_path: Path):
    _write(tmp_path, {"metric.md": "---\ntype: Metric\nx-value: .inf\n---\n"})

    result = runner.invoke(app, ["list", str(tmp_path), "--json"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "cannot serialize concept metadata as JSON" in result.stderr


def test_list_and_read_report_computation_attestability(tmp_path: Path):
    d = tmp_path / "bundle"
    d.mkdir()
    _write(
        d,
        {
            "computations/revenue.md": (
                "---\ntype: Attested Computation\nruntime: sql\n"
                "attester: {resource: /check.py}\n---\n\n"
                "# Computation\n\n```sql\nSELECT 1\n```\n"
            ),
        },
    )

    listed = runner.invoke(app, ["list", str(d)])
    read = runner.invoke(app, ["read", str(d), "computations/revenue"])
    as_json = runner.invoke(app, ["list", str(d), "--json"])

    assert listed.exit_code == 0, listed.output
    assert "Attestable" in listed.output
    assert "yes" in listed.output
    assert read.exit_code == 0, read.output
    assert "Attestable: yes" in " ".join(read.output.split())
    assert json.loads(as_json.output)[0]["attestable"] is True


# ---------------------------------------------------------------------------
# read — exit codes & error messages
# ---------------------------------------------------------------------------


def test_read_not_found_shows_path(tmp_path: Path):
    d = tmp_path / "bundle"
    d.mkdir()
    _write(d, {"tables/orders.md": "---\ntype: tables\n---\n\nBody."})

    result = runner.invoke(app, ["read", str(d), "tables/customers"])
    assert result.exit_code == 1
    assert "not found" in result.output


def test_read_shows_computed_trust_freshness_and_status(tmp_path: Path):
    d = tmp_path / "bundle"
    d.mkdir()
    _write(
        d,
        {
            "metrics/revenue.md": (
                "---\ntype: Metric\nverified: "
                "{by: 'human:alice', at: '2026-06-25T00:00:00Z'}\n"
                "stale_after: 'not-a-date'\nstatus: deprecated\n"
                "superseded_by: /metrics/new.md\n---\n\nBody.\n"
            ),
        },
    )

    result = runner.invoke(app, ["read", str(d), "metrics/revenue"])

    assert result.exit_code == 0, result.output
    assert "Trust: human-reviewed" in result.output
    assert "Freshness: malformed" in result.output
    assert "Status: deprecated" in result.output
    assert "Superseded by: metrics/new.md" in " ".join(result.output.split())


def test_read_reserved_shows_error(tmp_path: Path):
    d = tmp_path / "bundle"
    d.mkdir()
    _write(d, {"index.md": "# Contents"})

    result = runner.invoke(app, ["read", str(d), "index"])
    assert result.exit_code == 1
    assert "reserved filename" in result.output


def test_read_traversal_shows_error(tmp_path: Path):
    d = tmp_path / "bundle"
    d.mkdir()

    result = runner.invoke(app, ["read", str(d), "../../../etc/passwd"])
    assert result.exit_code == 1
    assert "outside the bundle directory" in result.output


def test_read_non_conformant_shows_message(tmp_path: Path):
    d = tmp_path / "raw"
    d.mkdir()
    _write(d, {"notes.md": "---\ntype: [unclosed\n---\n\nBody."})

    result = runner.invoke(app, ["read", str(d), "notes"])
    assert result.exit_code == 1
    assert "not an OKF-conformant bundle" in result.output


# ---------------------------------------------------------------------------
# reindex — exit codes & output
# ---------------------------------------------------------------------------


def test_reindex_writes_indexes(tmp_path: Path):
    d = tmp_path / "bundle"
    d.mkdir()
    _write(d, {"tables/orders.md": "---\ntype: tables\ntitle: Orders\n---\n\nBody."})

    result = runner.invoke(app, ["reindex", str(d)])

    assert result.exit_code == 0, result.output
    assert "Wrote 2 index files" in result.output
    assert "[Orders](orders.md)" in (d / "tables" / "index.md").read_text()


def test_reindex_empties_stale_indexes_and_warns(tmp_path: Path):
    d = tmp_path / "bundle"
    d.mkdir()
    _write(d, {"tables/orders.md": "---\ntype: tables\ntitle: Orders\n---\n\nBody."})
    assert runner.invoke(app, ["reindex", str(d)]).exit_code == 0
    (d / "tables" / "orders.md").unlink()

    result = runner.invoke(app, ["reindex", str(d)])

    assert result.exit_code == 0, result.output
    assert "Emptied stale index" in result.output
    assert (d / "tables" / "index.md").read_text() == ""


def test_reindex_non_conformant_shows_message(tmp_path: Path):
    d = tmp_path / "raw"
    d.mkdir()
    _write(d, {"notes.md": "---\ntype: [unclosed\n---\n\nBody."})

    result = runner.invoke(app, ["reindex", str(d)])

    assert result.exit_code == 1
    assert "not an OKF-conformant bundle" in result.output
