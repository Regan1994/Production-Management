"""Taipei fixed work hours shared with the calibration calendar (2027)."""

from datetime import date, datetime, time, timedelta, timezone

TAIPEI = timezone(timedelta(hours=8), name="Asia/Taipei")
WORK_PERIODS = ((time(8), time(12)), (time(13), time(17)))
HOLIDAY_RANGES = (
    ("2027-01-01", "2027-01-01"),
    ("2027-02-04", "2027-02-10"),
    ("2027-02-27", "2027-03-01"),
    ("2027-04-03", "2027-04-06"),
    ("2027-04-30", "2027-05-02"),
    ("2027-06-09", "2027-06-09"),
    ("2027-09-15", "2027-09-15"),
    ("2027-09-28", "2027-09-28"),
    ("2027-10-09", "2027-10-11"),
    ("2027-10-23", "2027-10-25"),
    ("2027-12-24", "2027-12-26"),
    ("2027-12-31", "2028-01-02"),
)
WORK_CALENDAR_HOLIDAYS = frozenset(
    date.fromisoformat(first) + timedelta(days=offset)
    for first, last in HOLIDAY_RANGES
    for offset in range((date.fromisoformat(last) - date.fromisoformat(first)).days + 1)
)


def _taipei_datetime(value):
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(TAIPEI)


def work_seconds(started_at, finished_at, pauses=()):
    """Count only work periods, excluding the union of overlapping pauses."""
    start, end = _taipei_datetime(started_at), _taipei_datetime(finished_at)
    if end <= start:
        return 0
    intervals = []
    for pause_start, pause_end in pauses:
        if pause_start:
            left = max(start, _taipei_datetime(pause_start))
            right = min(end, _taipei_datetime(pause_end) if pause_end else end)
            if left < right:
                intervals.append((left, right))
    merged = []
    for left, right in sorted(intervals):
        if merged and left <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], right))
        else:
            merged.append((left, right))
    total = timedelta()
    day = start.date()
    while day <= end.date():
        if day.weekday() < 5 and day not in WORK_CALENDAR_HOLIDAYS:
            for opening, closing in WORK_PERIODS:
                left = max(start, datetime.combine(day, opening, TAIPEI))
                right = min(end, datetime.combine(day, closing, TAIPEI))
                if left >= right:
                    continue
                total += right - left
                for pause_start, pause_end in merged:
                    overlap_start, overlap_end = max(left, pause_start), min(right, pause_end)
                    if overlap_start < overlap_end:
                        total -= overlap_end - overlap_start
        day += timedelta(days=1)
    return int(total.total_seconds())
