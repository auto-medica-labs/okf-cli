"""Property-based regression tests for OKF core invariants."""

import posixpath

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from okf.core import check_file, dump_frontmatter, parse_frontmatter, resolve_uri_ref

# Keep the supported frontmatter strategy deliberately bounded and composed of
# YAML 1.2 core values. Example-based tests cover timestamps and duplicate keys.
_scalar = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(10**12), max_value=10**12),
    st.floats(allow_nan=False, allow_infinity=False),
    st.text(
        alphabet=st.characters(blacklist_categories=("Cc", "Cs", "Zl", "Zp")),
        max_size=80,
    ),
)
_yaml_value = st.recursive(
    _scalar,
    lambda children: st.one_of(
        st.lists(children, max_size=4),
        st.dictionaries(
            st.text(
                alphabet=st.characters(blacklist_categories=("Cc", "Cs", "Zl", "Zp")),
                min_size=1,
                max_size=20,
            ),
            children,
            max_size=4,
        ),
    ),
    max_leaves=16,
)


@given(
    frontmatter=st.dictionaries(
        st.text(
            alphabet=st.characters(blacklist_categories=("Cc", "Cs", "Zl", "Zp")),
            min_size=1,
            max_size=20,
        ),
        _yaml_value,
        max_size=8,
    )
)
@settings(max_examples=100)
def test_frontmatter_dump_parse_round_trip(frontmatter: dict):
    assert parse_frontmatter(dump_frontmatter(frontmatter)) == frontmatter


def test_frontmatter_serializer_quotes_yaml_12_implicit_keys():
    frontmatter = {"0E0": "preserve this string key"}

    assert parse_frontmatter(dump_frontmatter(frontmatter)) == frontmatter


_path_component = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-",
    min_size=1,
    max_size=12,
)


@given(
    parent=st.lists(_path_component, min_size=0, max_size=4),
    filename=_path_component,
    target=st.text(max_size=100),
)
@settings(max_examples=200)
def test_uri_resolution_never_returns_a_path_outside_the_bundle(
    parent: list[str], filename: str, target: str
):
    current_rel = "/".join([*parent, f"{filename}.md"])
    resolved = resolve_uri_ref(current_rel, target)

    if resolved is not None:
        assert resolved == posixpath.normpath(resolved)
        assert not posixpath.isabs(resolved)
        assert resolved not in {"", ".", ".."}
        assert not resolved.startswith("../")


@given(digits=st.text(alphabet="0123456789", min_size=4301, max_size=4500))
@settings(
    max_examples=10,
    suppress_health_check=[HealthCheck.large_base_example],
)
def test_root_index_with_huge_version_component_is_validated_without_crashing(
    digits: str,
):
    version = f"1{digits}.0"
    text = f"---\nokf_version: '{version}'\n---\n"

    result = check_file("index.md", text)

    assert result.errors == []
    assert any("newer than supported" in warning for warning in result.warnings)
