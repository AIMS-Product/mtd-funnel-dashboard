"""Pacific sales-reporting week boundaries shared by all sales dashboards."""

from datetime import date, timedelta

WEEK = timedelta(days=7)
# First complete Friday–Thursday period. The preceding four days close the
# final Monday-based period without changing already completed weeks.
FIRST_FRIDAY = date(2026, 11, 27)
TRANSITION_MONDAY = FIRST_FRIDAY - timedelta(days=4)


def week_start(day: date) -> date:
    if day < FIRST_FRIDAY:
        return day - timedelta(days=day.weekday())
    return day - timedelta(days=(day.weekday() - 4) % 7)


def week_end(start: date) -> date:
    if start == TRANSITION_MONDAY:
        return FIRST_FRIDAY
    return start + WEEK

