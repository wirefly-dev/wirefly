"""Cron expressions (Inject › Repeat › cron): parsing, refusals, and the next matching minute."""

from __future__ import annotations

import os
from datetime import datetime, timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from wirefly.cron import CronError, parse

EXAMPLES = int(os.environ.get("FUZZ_EXAMPLES", "20")) * 5
T0 = datetime(2026, 12, 15, 10, 17, 42)  # a Tuesday


def brute_next(expr: str, after: datetime, minutes: int = 60 * 24 * 400) -> datetime | None:
    c = parse(expr)
    d = after.replace(second=0, microsecond=0)
    for _ in range(minutes):
        d += timedelta(minutes=1)
        if c.matches(d):
            return d
    return None


# ---------------------------------------------------------------- parsing


@pytest.mark.parametrize(
    ("expr", "field", "values"),
    [
        ("* * * * *", "minutes", set(range(60))),
        ("*/15 * * * *", "minutes", {0, 15, 30, 45}),
        ("5/20 * * * *", "minutes", {5, 25, 45}),
        ("10-20/5 * * * *", "minutes", {10, 15, 20}),
        ("1,2,3-4 * * * *", "minutes", {1, 2, 3, 4}),
        ("0 9-17 * * *", "hours", set(range(9, 18))),
        ("0 0 1,15 * *", "days", {1, 15}),
        ("0 0 * jan,JUL-aug *", "months", {1, 7, 8}),
        ("0 0 * * mon-fri", "weekdays", {1, 2, 3, 4, 5}),
        ("0 0 * * 7", "weekdays", {0}),
        ("0 0 * * 0,7", "weekdays", {0}),
    ],
)
def test_fields(expr: str, field: str, values: set[int]) -> None:
    assert getattr(parse(expr), field) == values


@pytest.mark.parametrize(
    ("alias", "same"),
    [("@hourly", "0 * * * *"), ("@daily", "0 0 * * *"), ("@midnight", "0 0 * * *"), ("@weekly", "0 0 * * 0"),
     ("@monthly", "0 0 1 * *"), ("@yearly", "0 0 1 1 *"), ("@annually", "0 0 1 1 *"), ("@DAILY", "0 0 * * *")],
)
def test_aliases(alias: str, same: str) -> None:
    a, b = parse(alias), parse(same)
    assert (a.minutes, a.hours, a.days, a.months, a.weekdays) == (b.minutes, b.hours, b.days, b.months, b.weekdays)


def test_spaces_are_forgiven() -> None:
    assert parse("  0   8 *\t* *  ").text == "0 8 * * *"


@pytest.mark.parametrize(
    ("expr", "says"),
    [
        ("", "5 fields"),
        ("* * * *", "5 fields"),
        ("* * * * * *", "5 fields"),
        ("60 * * * *", "minute: 60 is out of 0-59"),
        ("* 24 * * *", "hour: 24 is out of 0-23"),
        ("* * 0 * *", "day of month: 0 is out of 1-31"),
        ("* * * 13 *", "month: 13 is out of 1-12"),
        ("* * * * 8", "day of week: 8 is out of 0-7"),
        ("*/0 * * * *", "step"),
        ("*/x * * * *", "step"),
        ("*/-1 * * * *", "step"),
        ("5-1 * * * *", "goes backwards"),
        ("0 0 * * sat-sun", "goes backwards"),
        ("a * * * *", "not a number"),
        ("* * * foo *", "not a number or a name"),
        ("1,,2 * * * *", "empty item"),
        ("-1 * * * *", "not a number"),
        ("١ * * * *", "not a number"),  # an Arabic-Indic digit is not a cron number
        ("@reboot", "unknown shorthand"),
        ("0 0 30 2 *", "never happens"),
        ("0 0 31 4,6,9,11 *", "never happens"),
        ("x" * 201, "at most 200"),
    ],
)
def test_refusals_say_what_is_wrong(expr: str, says: str) -> None:
    with pytest.raises(CronError, match=says.replace("*", r"\*")):
        parse(expr)


def test_not_text_is_refused() -> None:
    with pytest.raises(CronError):
        parse(None)  # type: ignore[arg-type]


def test_29_february_is_possible() -> None:
    assert parse("0 0 29 2 *").next_after(T0) == datetime(2028, 2, 29)


# ---------------------------------------------------------------- next_after


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("* * * * *", datetime(2026, 12, 15, 10, 18)),
        ("17 10 * * *", datetime(2026, 12, 16, 10, 17)),  # strictly after: the current minute is past
        ("0 8 * * *", datetime(2026, 12, 16, 8, 0)),
        ("30 7 * * mon-fri", datetime(2026, 12, 16, 7, 30)),
        ("0 9 * * sat", datetime(2026, 12, 19, 9, 0)),
        ("0 0 1 * *", datetime(2027, 1, 1)),
        ("*/5 * * * *", datetime(2026, 12, 15, 10, 20)),
        ("0 0 25 12 *", datetime(2026, 12, 25)),
        ("0 0 1 jan *", datetime(2027, 1, 1)),
        # both day fields restricted: either matches (the 1st, or a Friday — Friday comes first)
        ("0 12 1 * fri", datetime(2026, 12, 18, 12, 0)),
        # day of week starts with *: only the day of month counts
        ("0 12 20 * */2", datetime(2026, 12, 20, 12, 0)),
    ],
)
def test_next_after(expr: str, expected: datetime) -> None:
    assert parse(expr).next_after(T0) == expected
    assert brute_next(expr, T0) == expected


def test_next_after_ignores_seconds_and_moves_on() -> None:
    c = parse("* * * * *")
    assert c.next_after(datetime(2026, 1, 1, 0, 0, 0)) == datetime(2026, 1, 1, 0, 1)
    assert c.next_after(datetime(2026, 12, 31, 23, 59, 59)) == datetime(2027, 1, 1)


def test_next_after_is_quick_for_rare_schedules() -> None:
    import time

    start = time.perf_counter()
    for _ in range(50):
        parse("0 0 29 2 mon").next_after(T0)  # either 29 Feb or a Monday
        parse("59 23 29 2 *").next_after(T0)
    assert time.perf_counter() - start < 1


# ---------------------------------------------------------------- fuzz

PART = st.one_of(
    st.just("*"),
    st.integers(-2, 70).map(str),
    st.tuples(st.integers(0, 60), st.integers(0, 60)).map(lambda t: f"{t[0]}-{t[1]}"),
    st.tuples(st.sampled_from(["*", "0", "3-40", "5"]), st.integers(-1, 30)).map(lambda t: f"{t[0]}/{t[1]}"),
    st.sampled_from(["mon", "fri-sun", "jan", "dec", "x", "", ",", "**", "1-", "-"]),
)
FIELD = st.lists(PART, min_size=1, max_size=3).map(",".join)


@settings(max_examples=EXAMPLES, deadline=None)
@given(st.text(max_size=40))
def test_any_text_parses_or_says_why(text: str) -> None:
    try:
        parse(text)
    except CronError:
        pass


@settings(max_examples=EXAMPLES, deadline=None)
@given(st.lists(FIELD, min_size=5, max_size=5).map(" ".join), st.datetimes(datetime(2000, 1, 1), datetime(2090, 1, 1)))
def test_next_is_the_first_match_strictly_after(expr: str, after: datetime) -> None:
    try:
        c = parse(expr)
    except CronError:
        return
    nxt = c.next_after(after)
    assert nxt is not None  # parse refuses the schedules that never happen
    assert nxt > after and nxt.second == 0 and nxt.microsecond == 0
    assert c.matches(nxt)
    # nothing matches in between (checked over the first two days at most)
    d = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(min(int((nxt - d).total_seconds() // 60), 2 * 24 * 60)):
        assert not c.matches(d), d
        d += timedelta(minutes=1)
