"""Cron expressions: when a schedule fires next (Inject › Repeat › cron).

Five fields, as in crontab: minute (0-59), hour (0-23), day of month (1-31), month (1-12 or jan-dec),
day of week (0-7 or sun-sat, 0 and 7 both Sunday). Each field is `*`, a value, a range `a-b`, a step
`*/n`, `a-b/n` or `a/n`, or a comma list of those. `@yearly`, `@monthly`, `@weekly`, `@daily` and
`@hourly` are shorthands. When both day fields are restricted, a day matches either one (crontab rule).
Times are the server's local time.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

ALIASES = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
DAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]
# (name, low, high, names starting at `low`)
FIELDS = [
    ("minute", 0, 59, None),
    ("hour", 0, 23, None),
    ("day of month", 1, 31, None),
    ("month", 1, 12, MONTHS),
    ("day of week", 0, 7, DAYS),
]
MAX_LEN = 200
# far enough for "29 Feb on a Monday" (every 28 years), short enough to stay instant
HORIZON_DAYS = 366 * 30


class CronError(ValueError):
    pass


def _value(text: str, name: str, low: int, high: int, names: list[str] | None) -> int:
    t = text.lower()
    if names and t in names:
        return names.index(t) + low
    if not t.isdigit() or not t.isascii():
        raise CronError(f"{name}: {text!r} is not a number{' or a name' if names else ''}")
    v = int(t)
    if not low <= v <= high:
        raise CronError(f"{name}: {v} is out of {low}-{high}")
    return v


def _field(text: str, name: str, low: int, high: int, names: list[str] | None) -> set[int]:
    out: set[int] = set()
    for part in text.split(","):
        if not part:
            raise CronError(f"{name}: empty item in {text!r}")
        base, slash, step_text = part.partition("/")
        step = 1
        if slash:
            if not step_text.isdigit() or not step_text.isascii() or int(step_text) == 0:
                raise CronError(f"{name}: the step in {part!r} must be a number above 0")
            step = int(step_text)
        if base == "*":
            start, end = low, high
        elif "-" in base:
            a, _, b = base.partition("-")
            start, end = _value(a, name, low, high, names), _value(b, name, low, high, names)
            if start > end:
                raise CronError(f"{name}: the range {base!r} goes backwards")
        else:
            start = _value(base, name, low, high, names)
            end = high if slash else start
        out.update(range(start, end + 1, step))
    return out


@dataclass(frozen=True)
class Cron:
    text: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 0 = Sunday
    any_day: bool  # day of month is *
    any_weekday: bool  # day of week is *

    def day_matches(self, d: datetime) -> bool:
        dom = d.day in self.days
        dow = (d.weekday() + 1) % 7 in self.weekdays
        if self.any_day and self.any_weekday:
            return True
        if self.any_day:
            return dow
        if self.any_weekday:
            return dom
        return dom or dow

    def matches(self, d: datetime) -> bool:
        return d.minute in self.minutes and d.hour in self.hours and d.month in self.months and self.day_matches(d)

    def next_after(self, after: datetime) -> datetime | None:
        """The first matching minute strictly after `after` (naive local time), or None when there is none."""
        d = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
        limit = after + timedelta(days=HORIZON_DAYS)
        hours, minutes = sorted(self.hours), sorted(self.minutes)
        while d <= limit:
            if d.month not in self.months or not self.day_matches(d):
                d = d.replace(hour=0, minute=0) + timedelta(days=1)
                continue
            h = next((h for h in hours if h >= d.hour), None)
            if h is None:
                d = d.replace(hour=0, minute=0) + timedelta(days=1)
                continue
            if h > d.hour:
                d = d.replace(hour=h, minute=0)
            m = next((m for m in minutes if m >= d.minute), None)
            if m is None:
                d = d.replace(minute=0) + timedelta(hours=1)
                continue
            return d.replace(minute=m)
        return None


def parse(text: str) -> Cron:
    """A cron expression, or CronError saying what is wrong with it."""
    if not isinstance(text, str):
        raise CronError("a cron expression is text")
    if len(text) > MAX_LEN:
        raise CronError(f"a cron expression has at most {MAX_LEN} characters")
    src = " ".join(text.split())
    expanded = ALIASES.get(src.lower(), src)
    if expanded.startswith("@"):
        raise CronError(f"unknown shorthand {src!r}: use {', '.join(sorted(set(ALIASES)))}")
    parts = expanded.split(" ")
    if len(parts) != 5 or not expanded:
        raise CronError("5 fields: minute hour day-of-month month day-of-week (e.g. 0 8 * * mon-fri)")
    sets = [_field(p, *spec) for p, spec in zip(parts, FIELDS, strict=True)]
    weekdays = frozenset(0 if v == 7 else v for v in sets[4])
    cron = Cron(
        text=src,
        minutes=frozenset(sets[0]),
        hours=frozenset(sets[1]),
        days=frozenset(sets[2]),
        months=frozenset(sets[3]),
        weekdays=weekdays,
        any_day=parts[2].startswith("*"),
        any_weekday=parts[4].startswith("*"),
    )
    # 30 February, 31 April…: a schedule that never fires is a mistake, said at once
    if cron.next_after(datetime(2000, 1, 1)) is None:
        raise CronError("this schedule never happens (no such date)")
    return cron
