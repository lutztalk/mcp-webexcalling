"""Unit tests for the pure helpers in mcp_webexcalling.area_codes."""

from mcp_webexcalling.area_codes import (
    extract_area_code,
    get_area_codes_for_state,
    is_number_from_state,
    normalize_state_name,
)


def test_normalize_state_name_variants():
    assert normalize_state_name("California") == "California"
    assert normalize_state_name("california") == "California"
    assert normalize_state_name("CA") == "California"
    assert normalize_state_name("ca") == "California"
    assert normalize_state_name("north carolina") == "North Carolina"
    assert normalize_state_name("NC") == "North Carolina"


def test_normalize_state_name_invalid_returns_none():
    assert normalize_state_name("Atlantis") is None
    assert normalize_state_name("") is None


def test_get_area_codes_for_state():
    ca_codes = get_area_codes_for_state("CA")
    assert "212" not in ca_codes  # 212 is New York
    assert "415" in ca_codes
    assert get_area_codes_for_state("Atlantis") == []


def test_extract_area_code_formats():
    assert extract_area_code("+12125550100") == "212"
    assert extract_area_code("12125550100") == "212"
    assert extract_area_code("2125550100") == "212"
    assert extract_area_code("+1 (212) 555-0100") == "212"
    assert extract_area_code("") is None
    assert extract_area_code("+442071234567") is None  # non-US


def test_is_number_from_state():
    assert is_number_from_state("+12125550100", "New York") is True
    assert is_number_from_state("+12125550100", "California") is False
    assert is_number_from_state("garbage", "California") is False
