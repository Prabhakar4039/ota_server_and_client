import pytest

from ota.versions import is_newer, is_valid_version, parse_version


@pytest.mark.parametrize(
    ("text", "expected"),
    [("0.0.0", (0, 0, 0)), ("1.4.2", (1, 4, 2)), ("10.20.30", (10, 20, 30))],
)
def test_parse_valid(text, expected):
    assert parse_version(text) == expected
    assert is_valid_version(text)


@pytest.mark.parametrize(
    "text",
    ["", "1", "1.2", "1.2.3.4", "v1.2.3", "01.2.3", "1.02.3", "1.2.x", " 1.2.3", "1.2.3\n", "-1.2.3"],
)
def test_parse_rejects_bad_strings(text):
    assert not is_valid_version(text)
    with pytest.raises(ValueError):
        parse_version(text)


@pytest.mark.parametrize("value", [None, 123, 1.2, ["1.0.0"]])
def test_non_strings_are_invalid(value):
    assert not is_valid_version(value)


def test_versions_compare_as_numbers_not_text():
    assert is_newer("1.10.0", "1.9.0")  # as text, "1.10.0" < "1.9.0"
    assert is_newer("2.0.0", "1.99.99")
    assert is_newer("1.0.1", "1.0.0")


def test_same_or_older_is_not_newer():
    assert not is_newer("1.0.0", "1.0.0")
    assert not is_newer("0.9.9", "1.0.0")
