"""Tests of the expressions a person types: worked out, never executed."""

import math
import time

import pytest

import expressions

_SIMPLE = expressions.SIMPLE_MATH
_MATH = expressions.MATH_EXPRESSION
_NAMES = {"a": 6, "b": 4, "c": 0.5}


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("a + b * c", 8.0),
        ("(a + b) / b", 2.5),
        ("a // b", 1),
        ("a % b", 2),
        ("a ** 2", 36),
        ("-a", -6),
        ("a > b", 1),
        ("b < a < 5", 0),
        ("a == 6 != b", 1),
        ("not a", 0),
        # As Python, `and` and `or` give the value they stop at.
        ("a and b", 4),
        ("0 or c", 0.5),
        ("min(a, b, c)", 0.5),
        ("max(a, b)", 6),
        # Half to even, as Python's round.
        ("round(2.5)", 2),
        ("round(c * 3, 1)", 1.5),
    ],
)
def test_simple_math_works_out_what_it_takes(text: str, value: float) -> None:
    assert expressions.evaluate(_SIMPLE, text, _NAMES) == value


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("a ^ b", 2),
        ("a & b | 1", 5),
        ("~a", -7),
        ("1 << a", 64),
        ("a >> 1", 3),
        ("a and b", 1),
        ("0 or 0", 0),
        ("ceil(c)", 1),
        ("floor(-c)", -1),
        ("sqrt(b)", 2.0),
        ("int(a / b)", 1),
        ("iif(a > b, a, b)", 6),
        ("round(a / 4, 1)", 1.5),
        ("min(a, b, c)", 0.5),
        ("a\n+ b", 10),
    ],
)
def test_math_expression_works_out_what_it_takes(
    text: str, value: float
) -> None:
    assert expressions.evaluate(_MATH, text, _NAMES) == value


# Each hostile or unknown expression, and a part of what is said of it.
_REFUSED = [
    ("__import__('os').system('true')", "__import__"),
    ("open('/etc/passwd')", "the functions it knows are"),
    ("a.__class__.__bases__", "no parts such as .width"),
    ("a.width", "no parts such as .width"),
    ("().__class__", "no parts such as .width"),
    ("()", "it takes numbers"),
    ("[1, 2][0]", "it takes numbers"),
    ("'text'", "only numbers"),
    ("True", "only numbers"),
    ("lambda: 1", "it takes numbers"),
    ("a if b else c", "it takes numbers"),
    ("(x := 1)", "it takes numbers"),
    ("min(*[a, b])", "the functions it knows are"),
    ("round(a, ndigits=1)", "the functions it knows are"),
    ("d + 1", "the names it knows are a, b, c"),
    ("min(a)", "min takes 2 or more arguments"),
    ("1 / 0", "divides by zero"),
    ("a ^ b", "this operator is not one it takes"),
    ("9 ** 9 ** 9", "past 2^63 − 1"),
    ("2 ** 64", "past 2^63 − 1"),
    ("10.0 ** 400", "cannot be worked out"),
    ("1e999", "too large to hold"),
    ("99999999999999999999", "past 2^63 − 1"),
    ("(-8) ** 0.5", "other than a real number"),
    ("round(a, 10 ** 9)", "round takes a whole number of places"),
    ("-" * 500 + "1", "nests deeper than 32 levels"),
    ("(1 + " * 100 + "1" + ")" * 100, "nests deeper than 32 levels"),
    ("(" * 300 + "1" + ")" * 300, "cannot read"),
    ("a +", "cannot read"),
    ("1" * 1001, "at most 1,000 characters"),
    ("   ", "Write an expression"),
]


@pytest.mark.parametrize(("text", "says"), _REFUSED)
def test_anything_else_is_refused_saying_which_part(
    text: str, says: str
) -> None:
    started = time.monotonic()
    with pytest.raises(expressions.ExpressionError) as refused:
        expressions.evaluate(_SIMPLE, text, _NAMES)

    assert says in refused.value.detail
    # Refused before anything large is computed.
    assert time.monotonic() - started < 1


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("1 << 64", "A shift is by 0 to 63 places"),
        ("1 << -1", "A shift is by 0 to 63 places"),
        ("c & 1", "0.5 is not a whole number"),
        ("sqrt(-1)", "sqrt takes a number of 0 or more"),
        ("int(1e300)", "past 2^63 − 1"),
        ("iif(1, 2)", "iif takes 3 arguments"),
        ("randomint(1, 6)", "the functions it knows are"),
        ("Node.widget", "no parts such as .width"),
    ],
)
def test_math_expression_refuses_what_it_cannot_take(
    text: str, says: str
) -> None:
    with pytest.raises(expressions.ExpressionError) as refused:
        expressions.evaluate(_MATH, text, _NAMES)

    assert says in refused.value.detail


def test_a_name_not_connected_is_said() -> None:
    with pytest.raises(expressions.ExpressionError) as refused:
        expressions.evaluate(_MATH, "a + b", {"a": 1, "b": None, "c": None})

    assert refused.value.detail == (
        "Math Expression does not understand “b”: connect a number to b."
    )


@pytest.mark.parametrize("given", [math.nan, math.inf, -math.inf])
def test_a_name_that_is_not_a_finite_number_is_refused(given: float) -> None:
    with pytest.raises(expressions.ExpressionError) as refused:
        expressions.evaluate(_SIMPLE, "a + 1", {"a": given, "b": 0, "c": 0})

    assert "Use smaller numbers" in refused.value.detail or (
        "not a number" in refused.value.detail
    )


def test_a_whole_number_fits_a_signed_64_bits() -> None:
    most = expressions.MAX_WHOLE

    assert expressions.evaluate(_MATH, f"{most}", _NAMES) == 2**63 - 1
    assert expressions.evaluate(_MATH, f"-{most} - 1", _NAMES) == -(2**63)
    with pytest.raises(expressions.ExpressionError):
        expressions.evaluate(_MATH, "2 ** 63", _NAMES)


def test_any_line_break_is_a_space_and_the_part_refused_is_quoted() -> None:
    assert expressions.evaluate(_MATH, "a\r\n+ b\r+ c", _NAMES) == sum(
        _NAMES.values()
    )
    with pytest.raises(expressions.ExpressionError) as refused:
        expressions.evaluate(_MATH, "a +\r\nd", _NAMES)

    assert "does not understand “d”" in refused.value.detail


def test_nothing_typed_is_executed(tmp_path, monkeypatch) -> None:
    # Were it run, it would write a file.
    monkeypatch.chdir(tmp_path)
    attack = "__import__('pathlib').Path('owned').touch()"

    with pytest.raises(expressions.ExpressionError):
        expressions.evaluate(_MATH, attack, _NAMES)

    assert not (tmp_path / "owned").exists()
