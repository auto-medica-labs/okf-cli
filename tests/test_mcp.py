"""MCP server and CLI tests."""

import asyncio
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from typer.testing import CliRunner

from okf.cli import app
from okf.commands.serve_mcp import _create_server

runner = CliRunner()


def _write_bundle(bundle_dir: Path, *, conformant: bool = True) -> None:
    concept = bundle_dir / "tables" / "orders.md"
    concept.parent.mkdir(parents=True)
    content = (
        "---\ntype: tables\ntitle: Orders\ndescription: Order records.\n---\n\n"
        "Details about orders.\n"
        if conformant
        else "---\ntype: [unclosed\n---\n\nNot an OKF concept.\n"
    )
    concept.write_text(content, encoding="utf-8")


def test_mcp_tools_list_and_read_concepts(tmp_path: Path):
    bundle_dir = tmp_path / "bundle"
    _write_bundle(bundle_dir)
    server = _create_server(bundle_dir)
    assert server.auth is None

    async def call_tools():
        async with Client(server) as client:
            entries = await client.call_tool("list_concepts")
            concept = await client.call_tool(
                "read_concept", {"concept_id": "tables/orders"}
            )
        return entries, concept

    entries, concept = asyncio.run(call_tools())

    assert entries.is_error is False
    assert entries.structured_content == {
        "result": [
            {
                "id": "tables/orders",
                "type": "tables",
                "title": "Orders",
                "description": "Order records.",
                "status": "stable",
                "trust": "unverified",
                "fresh": None,
                "superseded_by": None,
            }
        ]
    }
    assert concept.is_error is False
    assert concept.structured_content == {
        "id": "tables/orders",
        "body": "Details about orders.\n",
        "links": [],
        "trust": "unverified",
        "fresh": None,
        "status": "stable",
        "superseded_by": None,
    }


def test_mcp_token_authentication(tmp_path: Path):
    bundle_dir = tmp_path / "bundle"
    _write_bundle(bundle_dir)
    server = _create_server(bundle_dir, token="secret-token")

    async def verify_tokens():
        assert server.auth is not None
        valid = await server.auth.verify_token("secret-token")
        invalid = await server.auth.verify_token("wrong-token")
        return valid, invalid

    valid, invalid = asyncio.run(verify_tokens())
    assert valid is not None
    assert invalid is None


def test_serve_mcp_runs_streamable_http(tmp_path: Path, monkeypatch):
    bundle_dir = tmp_path / "bundle"
    _write_bundle(bundle_dir)
    run_options = {}
    server_options = {}

    class FakeServer:
        def run(self, **kwargs):
            run_options.update(kwargs)

    def fake_create_server(_bundle_dir, token=None, loaded=None):
        assert loaded is not None
        server_options.update(token=token, loaded_ids=loaded.ids())
        return FakeServer()

    monkeypatch.setattr("okf.commands.serve_mcp._create_server", fake_create_server)
    result = runner.invoke(
        app,
        [
            "serve-mcp",
            str(bundle_dir),
            "--host",
            "0.0.0.0",
            "--port",
            "9000",
            "--token",
            "secret-token",
        ],
    )

    assert result.exit_code == 0, result.output
    # The command loads the bundle once and hands it to the server.
    assert server_options == {"token": "secret-token", "loaded_ids": ["tables/orders"]}
    assert run_options == {
        "transport": "streamable-http",
        "host": "0.0.0.0",
        "port": 9000,
        "path": "/mcp",
    }


def test_serve_mcp_rejects_nonconformant_bundle(tmp_path: Path, monkeypatch):
    bundle_dir = tmp_path / "bundle"
    _write_bundle(bundle_dir, conformant=False)

    def fail_if_called(_bundle_dir, token=None, loaded=None):
        raise AssertionError("server must not start for a non-conformant bundle")

    monkeypatch.setattr("okf.commands.serve_mcp._create_server", fail_if_called)
    result = runner.invoke(app, ["serve-mcp", str(bundle_dir)])

    assert result.exit_code == 1
    assert "not an OKF-conformant bundle" in result.output


def _write_kb(bundle_dir: Path) -> None:
    files = {
        "tables/orders.md": "---\ntype: Table\ntitle: Orders\ndescription: "
        "Order records.\ntags: [sales]\nreviewed_on: 2026-06-01\n"
        "stale_after: 2026-12-31\n---\n\n"
        "# Schema\n\n| order_id |\n\n# Notes\n\n"
        "Joined with [customers](customers.md) and [refunds](/tables/refunds.md).\n",
        "tables/customers.md": "---\ntype: Table\ntitle: Customers\n"
        "description: One row per customer.\n---\n\nBody.\n",
    }
    for rel, text in files.items():
        path = bundle_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def test_mcp_search_browse_and_read_section(tmp_path: Path):
    bundle_dir = tmp_path / "bundle"
    _write_kb(bundle_dir)
    server = _create_server(bundle_dir)

    async def call_tools():
        async with Client(server) as client:
            found = await client.call_tool("search", {"query": "sales orders"})
            filtered = await client.call_tool(
                "search", {"type": "table", "filters": {"tags": "SALES"}}
            )
            index = await client.call_tool("browse", {"path": "tables"})
            section = await client.call_tool(
                "read_concept", {"concept_id": "tables/orders", "section": "Schema"}
            )
            section_with_frontmatter = await client.call_tool(
                "read_concept",
                {
                    "concept_id": "tables/orders",
                    "section": "Schema",
                    "include_frontmatter": True,
                },
            )
        return found, filtered, index, section, section_with_frontmatter

    found, filtered, index, section, section_with_frontmatter = asyncio.run(
        call_tools()
    )

    assert [e["id"] for e in found.structured_content["result"]] == ["tables/orders"]
    # Only orders carries the "sales" tag in the fixture.
    assert [e["id"] for e in filtered.structured_content["result"]] == ["tables/orders"]
    assert index.structured_content == {
        "path": "tables",
        "concepts": [
            {
                "id": "tables/customers",
                "type": "Table",
                "title": "Customers",
                "description": "One row per customer.",
            },
            {
                "id": "tables/orders",
                "type": "Table",
                "title": "Orders",
                "description": "Order records.",
            },
        ],
        "directories": [],
    }
    assert section.structured_content["body"] == "# Schema\n\n| order_id |\n"
    assert section.structured_content["links"] == []
    assert "frontmatter" not in section.structured_content
    assert section_with_frontmatter.structured_content["frontmatter"] == {
        "type": "Table",
        "title": "Orders",
        "description": "Order records.",
        "tags": ["sales"],
        "reviewed_on": "2026-06-01",
        "stale_after": "2026-12-31",
    }


def test_mcp_search_matches_dates(tmp_path: Path):
    bundle_dir = tmp_path / "bundle"
    _write_kb(bundle_dir)
    server = _create_server(bundle_dir)

    async def call_tools():
        async with Client(server) as client:
            found = await client.call_tool("search", {"query": "2026-06-01"})
            ignored = await client.call_tool("search", {"query": "2026-12-31"})
            return found, ignored

    result, ignored = asyncio.run(call_tools())

    assert [e["id"] for e in result.structured_content["result"]] == ["tables/orders"]
    assert ignored.structured_content["result"] == []


def test_mcp_search_exposes_lifecycle_and_current_filter(tmp_path: Path):
    bundle_dir = tmp_path / "bundle"
    files = {
        "stable.md": "---\ntype: Metric\n---\n\nBody.\n",
        "deprecated.md": "---\ntype: Metric\nstatus: deprecated\n---\n\nBody.\n",
        "unknown.md": "---\ntype: Metric\nstatus: weird\n---\n\nBody.\n",
    }
    for rel, content in files.items():
        path = bundle_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    server = _create_server(bundle_dir)

    async def call_tools():
        async with Client(server) as client:
            all_concepts = await client.call_tool("search")
            current = await client.call_tool("search", {"current_only": True})
        return all_concepts, current

    all_concepts, current = asyncio.run(call_tools())

    assert {item["status"] for item in all_concepts.structured_content["result"]} == {
        "stable",
        "deprecated",
        "weird",
    }
    assert [item["id"] for item in current.structured_content["result"]] == ["stable"]


@pytest.mark.parametrize("section", [None, "Notes"])
def test_mcp_read_reports_attested_computation_state(
    tmp_path: Path, section: str | None
):
    bundle_dir = tmp_path / "bundle"
    concept = bundle_dir / "computations" / "query.md"
    concept.parent.mkdir(parents=True)
    concept.write_text(
        "---\ntype: Attested Computation\nruntime: sql\n"
        "attester: {resource: /check.py}\n---\n\n"
        "# Computation\n\n```sql\nSELECT 1\n```\n\n# Notes\n\nRead-only.\n",
        encoding="utf-8",
    )
    server = _create_server(bundle_dir)

    async def call_read():
        async with Client(server) as client:
            return await client.call_tool(
                "read_concept", {"concept_id": "computations/query", "section": section}
            )

    result = asyncio.run(call_read())

    assert result.is_error is False
    assert result.structured_content["trust"] == "unverified"
    assert result.structured_content["attestable"] is True
    if section is not None:
        assert result.structured_content["body"] == "# Notes\n\nRead-only.\n"


def test_mcp_tools_see_files_written_after_start(tmp_path: Path):
    bundle_dir = tmp_path / "bundle"
    _write_kb(bundle_dir)
    server = _create_server(bundle_dir)
    (bundle_dir / "tables" / "invoices.md").write_text(
        "---\ntype: Table\ntitle: Invoices\n---\n\nBody.\n", encoding="utf-8"
    )

    async def call_tools():
        async with Client(server) as client:
            return await client.call_tool("search", {"query": "invoices"})

    result = asyncio.run(call_tools())

    assert [e["id"] for e in result.structured_content["result"]] == ["tables/invoices"]


def test_mcp_instructions_include_bundle_agents_md(tmp_path: Path):
    bundle_dir = tmp_path / "bundle"
    _write_kb(bundle_dir)

    plain = _create_server(bundle_dir)
    (bundle_dir / "AGENTS.md").write_text("Code wins over the KB.", encoding="utf-8")
    guided = _create_server(bundle_dir)

    assert "`search`" in plain.instructions
    assert "Code wins over the KB." not in plain.instructions
    assert guided.instructions.startswith(plain.instructions)
    assert guided.instructions.endswith("Code wins over the KB.")


def test_mcp_instructions_point_agents_md_index_to_browse(tmp_path: Path):
    bundle_dir = tmp_path / "bundle"
    _write_kb(bundle_dir)
    (bundle_dir / "AGENTS.md").write_text("Read index.md first.", encoding="utf-8")

    instructions = _create_server(bundle_dir).instructions

    assert "browse" in instructions
    assert instructions.index("browse") < instructions.index("Read index.md first.")


def test_mcp_read_concept_resolves_links_and_id(tmp_path: Path):
    bundle_dir = tmp_path / "bundle"
    _write_kb(bundle_dir)
    server = _create_server(bundle_dir)

    async def call_tools():
        async with Client(server) as client:
            tools = await client.list_tools()
            concept = await client.call_tool(
                "read_concept", {"concept_id": "/tables/orders.md"}
            )
            root = await client.call_tool("browse", {"path": ""})
        return tools, concept, root

    tools, concept, root = asyncio.run(call_tools())

    assert all(t.annotations.read_only_hint for t in tools)
    assert concept.structured_content["id"] == "tables/orders"
    assert concept.structured_content["links"] == [
        {
            "target": "customers.md",
            "id": "tables/customers",
            "exists": True,
            "kind": "link",
        },
        {
            "target": "/tables/refunds.md",
            "id": "tables/refunds",
            "exists": False,
            "kind": "link",
        },
    ]
    assert root.structured_content == {
        "path": "",
        "concepts": [],
        "directories": ["tables"],
    }


def test_mcp_tools_fail_cleanly_on_nonconformant_change(tmp_path: Path):
    bundle_dir = tmp_path / "bundle"
    _write_kb(bundle_dir)
    server = _create_server(bundle_dir)
    # Break the bundle after the server started.
    (bundle_dir / "tables" / "orders.md").write_text(
        "---\ntype: [unclosed\n---\n\nBroken.\n"
    )

    async def call_tools():
        async with Client(server) as client:
            return await client.call_tool("search", {"query": "orders"})

    with pytest.raises(ToolError, match="not an OKF-conformant bundle"):
        asyncio.run(call_tools())
