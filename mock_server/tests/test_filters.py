from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from sprout_mock import filters as F

UTC = timezone.utc


def test_parse_eq_with_several_values():
    [group] = F.parse_filters(["customer_profile_id.eq(1234, 5678)"])
    assert group == (F.Condition("customer_profile_id", "eq", ("1234", "5678")),)


def test_comma_between_conditions_is_or():
    [group] = F.parse_filters(["explicit_label.exists(false), explicit_label.eq(false)"])
    assert [c.op for c in group] == ["exists", "eq"]


def test_nested_field_names():
    [group] = F.parse_filters(["internal.tags.id.eq(1)"])
    assert group[0].field == "internal.tags.id"


@pytest.mark.parametrize("text, inclusive", [("a..b", True), ("a...b", False)])
def test_range_inclusive_and_exclusive(text, inclusive):
    [group] = F.parse_filters([f"created_time.in({text.replace('a', '2025-01-01').replace('b', '2025-01-07')})"])
    assert group[0].range.inclusive_end is inclusive


@pytest.mark.parametrize("bad", [
    "created_time", "foo.bar(1)", "x.eq()", "x.in(2025-01-01)", "x.gt(1, 2)", "x.exists(maybe)",
    "x.eq((1)", "x.in(..2025-01-01)",
])
def test_invalid_filters(bad):
    with pytest.raises(F.FilterError):
        F.parse_filters([bad])


def test_filters_must_be_list_of_strings():
    with pytest.raises(F.FilterError):
        F.parse_filters("x.eq(1)")
    assert F.parse_filters(None) == []


def test_time_range_inclusive_date_covers_whole_day():
    [group] = F.parse_filters(["created_time.in(2025-01-01..2025-01-07)"])
    window = F.time_range(group[0], UTC)
    assert window.start == datetime(2025, 1, 1, tzinfo=UTC)
    assert window.end == datetime(2025, 1, 8, tzinfo=UTC)


def test_time_range_inclusive_datetime_covers_that_second():
    [group] = F.parse_filters(["created_time.in(2025-01-01T00:00:00..2025-01-07T23:59:59)"])
    assert F.time_range(group[0], UTC).end == datetime(2025, 1, 8, tzinfo=UTC)


def test_time_range_exclusive_and_timezone():
    [group] = F.parse_filters(["created_time.in(2025-01-01...2025-01-08)"])
    window = F.time_range(group[0], ZoneInfo("America/Chicago"))
    assert window.start == datetime(2025, 1, 1, 6, tzinfo=UTC)
    assert window.length == timedelta(days=7)


def test_explicit_offset_overrides_timezone():
    assert F.parse_datetime("2025-01-01T00:00:00Z", ZoneInfo("America/Chicago")) == datetime(2025, 1, 1, tzinfo=UTC)


def test_reversed_range_is_an_error():
    [group] = F.parse_filters(["created_time.in(2025-01-08..2025-01-01)"])
    with pytest.raises(F.FilterError):
        F.time_range(group[0], UTC)


def matches(filters, record):
    return F.matches(F.parse_filters(filters), record.get, UTC)


def test_evaluate_operators():
    record = {"likes": 12, "network": "INSTAGRAM", "tags": [1, 2], "text": "The blue car is fast",
              "flag": False, "missing": None, "created": datetime(2025, 1, 2, tzinfo=UTC)}
    assert matches(["likes.gt(10)", "likes.lte(12)"], record)
    assert not matches(["likes.lt(12)"], record)
    assert matches(["network.eq(twitter, instagram)"], record)  # case-insensitive
    assert matches(["network.neq(FACEBOOK)"], record)
    assert matches(["tags.eq(2)"], record)
    assert not matches(["tags.neq(2)"], record)
    assert matches(["likes.in(10..12)"], record)
    assert not matches(["likes.in(10...12)"], record)
    assert matches(["missing.exists(false)", "tags.exists(true)"], record)
    assert matches(["flag.eq(false)"], record)
    assert matches(["text.match(red blue)"], record)
    assert matches(['text.match("blue car")'], record)
    assert not matches(['text.match("car blue")'], record)
    assert matches(["created.in(2025-01-01..2025-01-02)"], record)
    assert matches(["created.gt(2025-01-01T23:00:00)"], record)
    assert matches(["likes.eq(1), network.eq(INSTAGRAM)"], record)


def test_number_filter_on_text_is_an_error():
    with pytest.raises(F.FilterError):
        matches(["likes.gt(abc)"], {"likes": 1})
