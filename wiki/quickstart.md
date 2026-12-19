# okf-cli Wiki quickstart

`okf-cli` converts plain Markdown directories into Open Knowledge Format
(OKF v0.3) bundles, then validates and reads them. The canonical format
specification is [SPEC/OKF_SPEC_V0_3.md](../SPEC/OKF_SPEC_V0_3.md).

- CLI entrypoint: `src/okf/cli.py`
- Programmatic Python API: `src/okf/api.py`
- Shared parsing/conformance logic: `src/okf/core.py`
- Commands (thin wrappers): `src/okf/commands/bundle.py`, `src/okf/commands/validate.py`, `src/okf/commands/list.py`, `src/okf/commands/read.py`, `src/okf/commands/reindex.py`, `src/okf/commands/serve_mcp.py`

## Start in 5 minutes

### CLI

```bash
uv sync
uv run okf --help
uv run okf bundle example --default-type reference --force
uv run okf validate example_knowledge_base
uv run okf list example_knowledge_base
uv run okf list example_knowledge_base --current
uv run okf list example_knowledge_base --json
uv run okf read example_knowledge_base tables/customers
uv run okf bundle example --default-type reference --force --strict
uv run okf bundle example --default-type reference --dry-run
```

#### MCP server

Install the optional MCP dependency and serve a conformant bundle over Streamable HTTP:

```bash
uv sync --extra mcp
uv run okf serve-mcp out
# Default endpoint: http://127.0.0.1:8000/mcp
```

The server exposes read-only `search`, `browse` (concepts and subdirectories with bundle-relative IDs/paths), `read_concept` (whole concept or one `section`, with resolved graph links and computed trust, freshness, and lifecycle signals; set `include_frontmatter=true` to get YAML frontmatter, omitted by default), and `list_concepts` tools. Search supports `current_only` and `status` filters. Every call re-reads files changed on disk since the last call, so a bundle can be regenerated while it is served. It binds to localhost by default. Pass `--token <secret>` to require an `Authorization: Bearer <secret>` header on MCP requests; without it requests are unauthenticated. Use HTTPS (for example, through a TLS-terminating proxy) when serving beyond localhost. The token is passed as a command-line argument and may appear in shell history or process listings.

## Python API

```python
from okf.api import (
    Bundle,
    bundle,
    computation,
    convert_file,
    convert_content,
    list_concepts,
    list_details,
    reindex,
    show_concept,
    validate,
    write_concept,
)

# Full directory bundle
result = bundle("example", "out", default_type="reference", force=True)
assert result.errors == []

# Single-file conversions
convert_file("example/tables/orders.md", "out/tables/orders.md", type_="tables")
convert_content("# Title\n\n> Desc\n\nBody.", "out/single.md", type_="reference")

concepts = list_concepts("out")
details = list_details("out")
concept = show_concept("out", "tables/customers")
print(concept.body)
print(concept.trust, concept.fresh, concept.status)

# Locate, but do not execute, a computation contract.
located = computation("out", "computations/revenue")
print(located.attestable, located.path)

report = validate("out")
assert report.ok

# Programs that write concepts themselves keep every frontmatter key as given.
write_concept(
    "out", "tables/invoices", {"type": "tables", "title": "Invoices"}, "Body."
)

# After adding or removing concepts directly, rebuild the index.md files.
reindex("out")  # same as `okf reindex out`; stale indexes are emptied, never deleted

# Repeated reads: load once, then search and read from memory.
kb = Bundle.open("out")
kb.search("customer", type_="tables")
kb.read("tables/customers", section="Schema").body
```

Why this sequence:

1. `bundle` transforms raw markdown into OKF structure.
1. `validate` checks OKF conformance gate used by readers.
1. `list`/`show` operate only on conformant bundles.
1. `--current` hides concepts whose lifecycle status is not `stable`; the default list keeps all concepts visible.
1. `--strict` catches broken local `.md` references at bundle time and skips `AGENTS.md` generation.
1. `--dry-run` validates the source and reports warnings/errors without writing any files.
1. `reindex` refreshes `index.md` files after concepts were added directly, so the bundle stays navigable.

## Wiki map

- [Architecture](architecture.md) — runtime shape, command wiring, extension points.
- [Workflows](workflows.md) — day-to-day CLI and contributor workflows.
- [Domain model](domain-model.md) — OKF concepts, frontmatter rules, reserved names, `.okfignore`.
- [Operations](operations.md) — setup, CI, release hygiene.
- [Testing](testing.md) — test suite map and change-focused test strategy.

## Where to start for common tasks

- Add/modify CLI behavior: start at [Architecture](architecture.md), then [Testing](testing.md).
- Change format/conformance rules: start at [Domain model](domain-model.md), then `src/okf/core.py` + validate/list/show tests.
- Update docs/user guidance: check `README.md` and align with this Wiki.
