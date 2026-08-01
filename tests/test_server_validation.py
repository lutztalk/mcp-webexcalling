"""Unit tests for the server's pre-dispatch argument handling.

These exercise coercion and type validation in-process. Every ``call_tool``
case here is rejected before any client is built, so no token and no HTTP
are ever involved.
"""

import pytest
from mcp.types import CallToolResult

from mcp_webexcalling.server import (
    _check_argument_types,
    _coerce_arguments,
    _type_matches,
    call_tool,
)

SCHEMA = {
    "type": "object",
    "properties": {
        "count": {"type": "integer"},
        "ratio": {"type": "number"},
        "enabled": {"type": "boolean"},
        "name": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "settings": {"type": "object"},
        "anything": {},
    },
    "required": [],
}


# ------------------------------------------------------------------ #
# _coerce_arguments
# ------------------------------------------------------------------ #
def test_coerce_string_scalars_to_declared_types():
    out = _coerce_arguments(
        SCHEMA, {"count": "5", "ratio": "2.5", "enabled": "true"}
    )
    assert out == {"count": 5, "ratio": 2.5, "enabled": True}


def test_coerce_number_to_declared_string():
    out = _coerce_arguments(SCHEMA, {"name": 1001})
    assert out == {"name": "1001"}
    # bool is NOT silently stringified — "True" is never what the API wants.
    out = _coerce_arguments(SCHEMA, {"name": True})
    assert out == {"name": True}


def test_coerce_json_text_to_array_and_object():
    out = _coerce_arguments(
        SCHEMA, {"tags": '["a", "b"]', "settings": '{"k": 1}'}
    )
    assert out == {"tags": ["a", "b"], "settings": {"k": 1}}


def test_coerce_json_text_of_wrong_shape_is_left_alone():
    # A JSON object where an array is declared must not be accepted.
    out = _coerce_arguments(SCHEMA, {"tags": '{"k": 1}'})
    assert out == {"tags": '{"k": 1}'}


def test_uncoercible_values_left_for_validation():
    out = _coerce_arguments(
        SCHEMA, {"count": "abc", "enabled": "maybe", "tags": "not json"}
    )
    assert out == {"count": "abc", "enabled": "maybe", "tags": "not json"}


# ------------------------------------------------------------------ #
# _type_matches / _check_argument_types
# ------------------------------------------------------------------ #
@pytest.mark.parametrize(
    ("declared", "value", "ok"),
    [
        ("string", "x", True),
        ("string", 5, False),
        ("string", ["x"], False),
        ("integer", 5, True),
        ("integer", 5.0, True),  # JSON Schema: 5.0 is an integer
        ("integer", 5.5, False),
        ("integer", True, False),  # bool is not a number
        ("integer", "5", False),
        ("number", 2.5, True),
        ("number", 3, True),
        ("number", True, False),
        ("boolean", True, True),
        ("boolean", "true", False),
        ("array", [], True),
        ("array", "x", False),
        ("object", {}, True),
        ("object", [], False),
    ],
)
def test_type_matches(declared, value, ok):
    assert _type_matches(declared, value) is ok


def test_check_argument_types_names_each_offender():
    problems = _check_argument_types(SCHEMA, {"count": "abc", "tags": 5})
    assert len(problems) == 2
    text = "; ".join(problems)
    assert "count (expected integer, got str)" in text
    assert "tags (expected array, got int)" in text


def test_check_argument_types_skips_none_unknown_and_untyped():
    problems = _check_argument_types(
        SCHEMA, {"count": None, "mystery": object(), "anything": object()}
    )
    assert problems == []


# ------------------------------------------------------------------ #
# call_tool pre-dispatch behaviour (in-process; rejected before any HTTP)
# ------------------------------------------------------------------ #
async def test_call_tool_rejects_wrong_type_with_actionable_message():
    result = await call_tool("list_locations", {"max_results": {"nope": 1}})
    assert isinstance(result, CallToolResult)
    assert result.is_error
    text = result.content[0].text
    assert "list_locations" in text
    assert "max_results" in text
    assert "expected integer" in text
    assert "got dict" in text


async def test_call_tool_rejects_uncoercible_string_for_integer():
    result = await call_tool("list_locations", {"max_results": "lots"})
    assert isinstance(result, CallToolResult)
    assert result.is_error
    assert "expected integer" in result.content[0].text


async def test_call_tool_names_missing_required_arguments():
    result = await call_tool("get_user_details", {})
    assert isinstance(result, CallToolResult)
    assert result.is_error
    text = result.content[0].text
    assert "missing required argument(s)" in text
    assert "person_id" in text
