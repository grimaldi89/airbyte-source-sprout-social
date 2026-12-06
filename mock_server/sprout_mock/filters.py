"""Parser and evaluator for Sprout Social request filters.

Filters are strings like ``customer_profile_id.eq(1234, 5678)`` or
``created_time.in(2025-01-01..2025-01-07T23:59:59)``. A request sends a list of
them, and every entry must match (AND). One entry may hold several conditions
separated by top-level commas, of which any must match (OR), for example
``explicit_label.exists(false), explicit_label.eq(false)``.

Operators, from the Listening "Filters" table, which the other endpoints use a
subset of: eq, neq, gt, gte, lt, lte, in, exists, match. ``in`` takes a range:
``a..b`` includes b, ``a...b`` excludes it. Dates without a time mean midnight.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any, Callable, Iterable

OPERATORS = ("eq", "neq", "gte", "gt", "lte", "lt", "in", "exists", "match")

_CONDITION_RE = re.compile(
    r"^\s*(?P<field>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*?)"
    r"\.(?P<op>" + "|".join(OPERATORS) + r")\((?P<args>.*)\)\s*$",
    re.DOTALL,
)


class FilterError(ValueError):
    """An invalid filter. The server answers 400 with the message."""


@dataclass(frozen=True)
class Range:
    start: str
    end: str
    inclusive_end: bool


@dataclass(frozen=True)
class Condition:
    field: str
    op: str
    args: tuple[str, ...] = ()
    range: Range | None = None

    def __str__(self) -> str:
        if self.range:
            sep = ".." if self.range.inclusive_end else "..."
            return f"{self.field}.{self.op}({self.range.start}{sep}{self.range.end})"
        return f"{self.field}.{self.op}({', '.join(self.args)})"


# One entry of the filters list: the conditions are OR-ed.
Group = tuple[Condition, ...]


def split_top_level(text: str, sep: str = ",") -> list[str]:
    """Split on ``sep`` outside parentheses and quotes."""
    parts, depth, quote, current = [], 0, None, []
    for ch in text:
        if quote:
            current.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'“”":
            quote = "”" if ch == "“" else ch
            current.append(ch)
        elif ch == "(":
            depth += 1
            current.append(ch)
        elif ch == ")":
            depth -= 1
            if depth < 0:
                raise FilterError(f"Unbalanced parentheses in filter: {text!r}")
            current.append(ch)
        elif ch == sep and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    if depth != 0 or quote:
        raise FilterError(f"Unbalanced parentheses or quotes in filter: {text!r}")
    parts.append("".join(current))
    return parts


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] in "\"'“" and value[-1] in "\"'”":
        return value[1:-1]
    return value


def parse_condition(text: str) -> Condition:
    match = _CONDITION_RE.match(text)
    if not match:
        raise FilterError(
            f"Invalid filter {text.strip()!r}: expected <field>.<operator>(<values>) "
            f"with an operator in {', '.join(OPERATORS)}"
        )
    field, op, raw = match.group("field"), match.group("op"), match.group("args").strip()
    if op == "in":
        if "..." in raw:
            start, _, end = raw.partition("...")
            inclusive = False
        elif ".." in raw:
            start, _, end = raw.partition("..")
            inclusive = True
        else:
            raise FilterError(f"Invalid range in {text.strip()!r}: use start..end or start...end")
        if not start.strip() or not end.strip():
            raise FilterError(f"Invalid range in {text.strip()!r}: both ends are required")
        return Condition(field, op, range=Range(start.strip(), end.strip(), inclusive))
    if op == "match":
        if not raw:
            raise FilterError(f"Empty match in {text.strip()!r}")
        return Condition(field, op, args=(raw,))
    args = tuple(_unquote(a) for a in split_top_level(raw)) if raw else ()
    if not args or any(a == "" for a in args):
        raise FilterError(f"Missing values in filter {text.strip()!r}")
    if op in ("gt", "gte", "lt", "lte") and len(args) != 1:
        raise FilterError(f"{op} takes exactly one value: {text.strip()!r}")
    if op == "exists" and (len(args) != 1 or args[0].lower() not in ("true", "false")):
        raise FilterError(f"exists takes true or false: {text.strip()!r}")
    return Condition(field, op, args=args)


def parse_filters(filters: Any) -> list[Group]:
    if filters is None:
        return []
    if not isinstance(filters, list) or not all(isinstance(f, str) for f in filters):
        raise FilterError("filters must be a list of strings")
    groups = []
    for entry in filters:
        conditions = tuple(parse_condition(part) for part in split_top_level(entry))
        groups.append(conditions)
    return groups


# --- dates -----------------------------------------------------------------


def parse_datetime(value: str, tz: tzinfo) -> datetime:
    """Parse a filter date or datetime in ``tz`` and return it in UTC.

    Dates without a time are midnight of that date. A trailing Z or offset
    overrides ``tz``.
    """
    text = value.strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            parsed = datetime.combine(date.fromisoformat(text), datetime.min.time())
        else:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise FilterError(f"Invalid date or datetime {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True)
class TimeRange:
    """A half-open interval [start, end) in UTC."""

    start: datetime
    end: datetime

    @property
    def length(self) -> timedelta:
        return self.end - self.start

    def contains(self, moment: datetime) -> bool:
        return self.start <= moment < self.end


def time_range(condition: Condition, tz: tzinfo) -> TimeRange:
    """Turn ``field.in(a..b)`` into [a, b] or [a, b) as a half-open range.

    For an inclusive end, a date-only end covers the whole day and a datetime
    end covers that second (the API's examples use ``T23:59:59``).
    """
    if condition.op != "in" or condition.range is None:
        raise FilterError(f"{condition.field} only supports the in(start..end) operator")
    start = parse_datetime(condition.range.start, tz)
    end = parse_datetime(condition.range.end, tz)
    if condition.range.inclusive_end:
        date_only = re.fullmatch(r"\d{4}-\d{2}-\d{2}", condition.range.end.strip())
        end += timedelta(days=1) if date_only else timedelta(seconds=1)
    if end <= start:
        raise FilterError(f"Empty or reversed range in {condition}")
    return TimeRange(start, end)


# --- evaluation ------------------------------------------------------------


def _as_comparable(value: Any, arg: str, tz: tzinfo) -> tuple[Any, Any]:
    if isinstance(value, bool):
        return value, arg.lower() == "true"
    if isinstance(value, (int, float)):
        try:
            return value, float(arg)
        except ValueError as exc:
            raise FilterError(f"Expected a number, got {arg!r}") from exc
    if isinstance(value, datetime):
        return value, parse_datetime(arg, tz)
    return str(value).lower(), arg.lower()


def _values(value: Any) -> list[Any]:
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def evaluate(condition: Condition, value: Any, tz: tzinfo) -> bool:
    """Whether a record value matches the condition. Lists match if any item does."""
    op = condition.op
    if op == "exists":
        present = value is not None and value != [] and value != ""
        return present == (condition.args[0].lower() == "true")
    if value is None:
        return op == "neq"
    if op == "in":
        assert condition.range is not None
        if isinstance(value, datetime):
            return time_range(condition, tz).contains(value)
        lo, hi = float(condition.range.start), float(condition.range.end)
        return any(lo <= float(v) and (float(v) <= hi if condition.range.inclusive_end else float(v) < hi)
                   for v in _values(value))
    if op == "match":
        text = " ".join(str(v) for v in _values(value)).lower()
        needle = condition.args[0]
        if needle[:1] in ("\"", "'", "“"):
            return _unquote(needle).lower() in text
        return any(word in text for word in needle.lower().split())
    items = _values(value)
    if op == "eq":
        return any(_as_comparable(item, arg, tz)[0] == _as_comparable(item, arg, tz)[1]
                   for item in items for arg in condition.args)
    if op == "neq":
        return not any(_as_comparable(item, arg, tz)[0] == _as_comparable(item, arg, tz)[1]
                       for item in items for arg in condition.args)
    compare: dict[str, Callable[[Any, Any], bool]] = {
        "gt": lambda a, b: a > b,
        "gte": lambda a, b: a >= b,
        "lt": lambda a, b: a < b,
        "lte": lambda a, b: a <= b,
    }
    return any(compare[op](*_as_comparable(item, condition.args[0], tz)) for item in items)


def matches(groups: Iterable[Group], getter: Callable[[str], Any], tz: tzinfo) -> bool:
    return all(any(evaluate(c, getter(c.field), tz) for c in group) for group in groups)


def conditions_for(groups: Iterable[Group], field: str) -> list[Condition]:
    return [c for group in groups for c in group if c.field == field]
