"""Arithmetic a person types, worked out without running what they type.

An expression is parsed with `ast` and walked: only the kinds of node,
operators, names and functions its grammar lists are worked out, its
numbers are held within bounds before anything large is computed, and
anything else is refused with the part that was not understood. Nothing
is compiled, executed or looked up by name.
"""

import ast
from collections.abc import Callable
import dataclasses
import math
import operator

# The most characters an expression may have, and the deepest it may nest.
MAX_LENGTH = 1000
MAX_DEPTH = 32
# The largest whole number an expression may reach, a signed 64-bit
# one's, and so the most a shift may move.
MAX_WHOLE = 2**63 - 1
_MAX_SHIFT = 63
# The most decimal places `round` takes, either way.
_MAX_PLACES = 15
# The most characters of an expression a sentence quotes.
_QUOTED = 40

Number = int | float


class ExpressionError(ValueError):
    """An expression that cannot be worked out: `detail` says why."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


@dataclasses.dataclass(frozen=True)
class Function:
    """A function an expression may call.

    Attributes:
        least: The fewest arguments it takes.
        most: The most it takes; None for any number.
        call: What it does.
    """

    least: int
    most: int | None
    call: Callable[..., Number]


@dataclasses.dataclass(frozen=True)
class Grammar:
    """What an expression may say.

    Attributes:
        title: The node's name, for the sentences it refuses with.
        binary: Each operator between two numbers it takes.
        unary: Each operator before a number it takes.
        functions: Each function it takes, by name.
        logic_values: `and` and `or` give the value they stop at, as
            Python's; otherwise 1 or 0.
    """

    title: str
    binary: dict[type[ast.operator], Callable[[Number, Number], Number]]
    unary: dict[type[ast.unaryop], Callable[[Number], Number]]
    functions: dict[str, Function]
    logic_values: bool


_COMPARE: dict[type[ast.cmpop], Callable[[Number, Number], bool]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}


def evaluate(
    grammar: Grammar, text: str, names: dict[str, Number | None]
) -> Number:
    """Works out an expression.

    Args:
        grammar: What it may say.
        text: The expression, as typed.
        names: The value of each name it may use; None for one not
            connected, which it may not use.

    Returns:
        Its value: a whole number or a finite float.

    Raises:
        ExpressionError: It says something the grammar does not take, too much,
            or a number out of bounds; or its value cannot be worked out.
    """
    if len(text) > MAX_LENGTH:
        raise ExpressionError(
            f"An expression may have at most {MAX_LENGTH:,} characters. "
            "Shorten it."
        )
    if not text.strip():
        raise ExpressionError("Write an expression, such as a + b.")
    # A line break of any kind is a space, so an expression may wrap.
    text = " ".join(text.splitlines())
    try:
        tree = ast.parse(text, mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError) as e:
        raise ExpressionError(
            f"{grammar.title} cannot read “{_short(text)}”. Check its "
            "brackets and operators."
        ) from e
    _check_depth(tree)
    return _Walk(grammar, text, names).value(tree.body)


def _short(text: str) -> str:
    return text if len(text) <= _QUOTED else text[: _QUOTED - 1] + "…"


def _check_depth(tree: ast.AST) -> None:
    """Refuses a tree nested deeper than `MAX_DEPTH`, walking it flat."""
    stack = [(tree, 0)]
    while stack:
        node, depth = stack.pop()
        if depth > MAX_DEPTH:
            raise ExpressionError(
                f"This expression nests deeper than {MAX_DEPTH} levels. "
                "Split it over several nodes."
            )
        stack.extend((child, depth + 1) for child in ast.iter_child_nodes(node))


def _bounded(value: object) -> Number:
    """A value an operation gave, if it is a number within bounds."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        if not -MAX_WHOLE - 1 <= value <= MAX_WHOLE:
            raise ExpressionError(
                f"This expression reaches a whole number past 2^63 − 1 "
                f"({MAX_WHOLE:,}). Use smaller numbers."
            )
        return value
    if isinstance(value, float):
        if math.isnan(value):
            raise ExpressionError(
                "This expression reaches something that is not a number, "
                "such as infinity less infinity. Check what feeds a, b and c."
            )
        if math.isinf(value):
            raise ExpressionError(
                "This expression reaches a number too large to hold. Use "
                "smaller numbers."
            )
        return value
    raise ExpressionError(
        "This expression gives something other than a real number, such "
        "as the root of a negative number."
    )


def _whole(value: Number) -> int:
    if isinstance(value, float):
        raise ExpressionError(
            f"{value:g} is not a whole number, and this operator works on "
            "whole numbers only."
        )
    return value


def _power(base: Number, exponent: Number) -> Number:
    # ExpressionError before it is computed: 9 ** 9 ** 9 would take minutes.
    if (
        isinstance(base, int)
        and isinstance(exponent, int)
        and exponent > 0
        and abs(base) > 1
        and exponent * (abs(base).bit_length() - 1) > _MAX_SHIFT
    ):
        raise ExpressionError(
            f"{base} ** {exponent} is past 2^63 − 1. Use smaller numbers."
        )
    return base**exponent


def _shift(value: Number, by: Number) -> Number:
    value, by = _whole(value), _whole(by)
    if not 0 <= by <= _MAX_SHIFT:
        raise ExpressionError(f"A shift is by 0 to {_MAX_SHIFT} places.")
    return value << by


def _right(value: Number, by: Number) -> Number:
    value, by = _whole(value), _whole(by)
    if by < 0:
        raise ExpressionError(f"A shift is by 0 to {_MAX_SHIFT} places.")
    return value >> min(by, _MAX_SHIFT + 1)


def _round(value: Number, places: Number | None = None) -> Number:
    if places is None:
        return round(value)
    if isinstance(places, float) or abs(places) > _MAX_PLACES:
        raise ExpressionError(
            f"round takes a whole number of places, from -{_MAX_PLACES} to "
            f"{_MAX_PLACES}."
        )
    return round(value, places)


def _sqrt(value: Number) -> float:
    if value < 0:
        raise ExpressionError("sqrt takes a number of 0 or more.")
    return math.sqrt(value)


# Simple Math's grammar: ComfyUI_essentials' operators and the functions
# that take numbers (its `sum` and `len` take lists, which the Lab has not).
SIMPLE_MATH = Grammar(
    title="Simple Math",
    binary={
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv,
        ast.Pow: _power,
        ast.Mod: operator.mod,
    },
    unary={ast.USub: operator.neg, ast.Not: lambda x: int(not x)},
    functions={
        "min": Function(2, None, min),
        "max": Function(2, None, max),
        "round": Function(1, 2, _round),
    },
    logic_values=True,
)
# Math Expression's grammar: ComfyUI-Custom-Scripts' operators and
# functions, but for those that draw at random.
MATH_EXPRESSION = Grammar(
    title="Math Expression",
    binary={
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv,
        ast.Pow: _power,
        ast.Mod: operator.mod,
        ast.BitXor: lambda a, b: _whole(a) ^ _whole(b),
        ast.BitAnd: lambda a, b: _whole(a) & _whole(b),
        ast.BitOr: lambda a, b: _whole(a) | _whole(b),
        ast.LShift: _shift,
        ast.RShift: _right,
    },
    unary={
        ast.USub: operator.neg,
        ast.Invert: lambda x: ~_whole(x),
        ast.Not: lambda x: int(not x),
    },
    functions={
        "round": Function(1, 2, _round),
        "ceil": Function(1, 1, math.ceil),
        "floor": Function(1, 1, math.floor),
        "min": Function(2, None, min),
        "max": Function(2, None, max),
        "sqrt": Function(1, 1, _sqrt),
        "int": Function(1, 1, int),
        "iif": Function(3, 3, lambda test, yes, no: yes if test else no),
    },
    logic_values=False,
)


@dataclasses.dataclass
class _Walk:
    grammar: Grammar
    text: str
    names: dict[str, Number | None]

    def refuse(self, node: ast.AST, why: str) -> ExpressionError:
        part = ast.get_source_segment(self.text, node) or self.text
        return ExpressionError(
            f"{self.grammar.title} does not understand “{_short(part)}”: {why}."
        )

    def value(self, node: ast.AST) -> Number:
        try:
            return _bounded(self._value(node))
        except ZeroDivisionError as e:
            raise self.refuse(node, "it divides by zero") from e
        except (OverflowError, ValueError, TypeError) as e:
            if isinstance(e, ExpressionError):
                raise
            raise self.refuse(node, "its value cannot be worked out") from e

    def _value(self, node: ast.AST) -> object:  # noqa: PLR0911, PLR0912 (a case a kind)
        match node:
            case ast.Constant(value=bool()) | ast.Constant(value=str()):
                raise self.refuse(node, "only numbers are understood")
            case ast.Constant(value=int() | float() as number):
                return number
            case ast.Name(id=name) if name in self.names:
                given = self.names[name]
                if given is None:
                    raise self.refuse(node, f"connect a number to {name}")
                return given
            case ast.Name():
                names = ", ".join(self.names)
                raise self.refuse(node, f"the names it knows are {names}")
            case ast.BinOp(op=op) if type(op) in self.grammar.binary:
                left, right = self.value(node.left), self.value(node.right)
                return self.grammar.binary[type(op)](left, right)
            case ast.UnaryOp(op=op) if type(op) in self.grammar.unary:
                return self.grammar.unary[type(op)](self.value(node.operand))
            case ast.Compare(ops=ops) if all(type(o) in _COMPARE for o in ops):
                left = self.value(node.left)
                for op, each in zip(ops, node.comparators, strict=True):
                    right = self.value(each)
                    if not _COMPARE[type(op)](left, right):
                        return 0
                    left = right
                return 1
            case ast.BoolOp(op=ast.And() | ast.Or() as op):
                return self._logic(isinstance(op, ast.And), node.values)
            case ast.Call(func=ast.Name(id=name), args=args, keywords=[]) if (
                name in self.grammar.functions
                and not any(isinstance(a, ast.Starred) for a in args)
            ):
                return self._call(node, name, args)
            case ast.Call():
                known = ", ".join(self.grammar.functions)
                raise self.refuse(node, f"the functions it knows are {known}")
            case ast.BinOp() | ast.UnaryOp() | ast.Compare():
                raise self.refuse(node, "this operator is not one it takes")
            case ast.Attribute():
                raise self.refuse(
                    node, "a name has no parts such as .width; connect a number"
                )
            case _:
                raise self.refuse(
                    node, "it takes numbers, names, operators and functions"
                )

    def _logic(self, every: bool, values: list[ast.expr]) -> Number:
        # Python's `and` stops at the first false value, `or` at the first
        # true one, without working out the rest.
        value: Number = 0
        for each in values:
            value = self.value(each)
            if bool(value) != every:
                break
        if self.grammar.logic_values:
            return value
        return int(bool(value))

    def _call(self, node: ast.Call, name: str, args: list[ast.expr]) -> Number:
        function = self.grammar.functions[name]
        if len(args) < function.least or (
            function.most is not None and len(args) > function.most
        ):
            if function.most is None:
                count = f"{function.least} or more"
            elif function.most == function.least:
                count = f"{function.least}"
            else:
                count = f"{function.least} or {function.most}"
            raise self.refuse(node, f"{name} takes {count} arguments")
        return function.call(*(self.value(each) for each in args))
