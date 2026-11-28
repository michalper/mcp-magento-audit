import pytest

from mcp_magento_audit.composer_semver import ConstraintError, satisfies


@pytest.mark.parametrize(
    ("constraint", "version", "expected"),
    [
        ("^7.4", "7.4", True),
        ("^7.4", "8.0", False),
        ("^7.4", "7.9", True),
        ("^7.4", "7.4.33", True),
        ("~8.2.0", "8.2.5", True),
        ("~8.2.0", "8.3.0", False),
        ("~8.2", "8.9", True),
        ("~8.2", "9.0", False),
        ("~8.2.0||~8.3.0", "8.3.1", True),
        ("~8.2.0||~8.3.0", "8.4.0", False),
        (">=7.4 <8.1", "7.4", True),
        (">=7.4 <8.1", "8.1", False),
        (">=7.4 <8.1", "8.0.9", True),
        ("<=7.4", "7.4", True),
        ("<=7.4", "7.4.1", False),
        ("<=7.4", "7.3", True),
        (">7.4", "7.4", False),
        (">7.4", "7.4.1", True),
        (">7.4", "7.5", True),
        ("7.4.33", "7.4.33", True),
        ("7.4.33", "7.4.34", False),
        ("*", "7.0", True),
        ("*", "9.9.9", True),
    ],
)
def test_satisfies(constraint: str, version: str, expected: bool):
    assert satisfies(constraint, version) is expected


@pytest.mark.parametrize("constraint", ["abc", "", "^"])
def test_invalid_constraint_raises(constraint: str):
    with pytest.raises(ConstraintError):
        satisfies(constraint, "8.3")


def test_invalid_version_raises():
    with pytest.raises(ConstraintError):
        satisfies("^7.4", "abc")


def test_absurdly_long_digit_version_raises_constraint_error_not_value_error():
    # Found by fuzzing composer_semver.satisfies: a digit-only version/
    # constraint long enough to trip CPython's own integer-string-length
    # safety limit (sys.set_int_max_str_digits) used to raise a bare
    # ValueError here instead of the documented ConstraintError -- a caller
    # (e.g. updates.check) that only catches ConstraintError would have
    # seen that propagate uncaught.
    long_digits = "9" * 10000
    with pytest.raises(ConstraintError):
        satisfies(f">={long_digits}", "1.0")
    with pytest.raises(ConstraintError):
        satisfies("^7.4", long_digits)
