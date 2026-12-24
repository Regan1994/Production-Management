from app.services import format_duration
from app.work_calendar import work_seconds


def test_fixed_calendar_periods_and_holidays():
    def local(day, hour):
        return f"{day}T{hour}:00+08:00"

    friday = "2027-01-08"
    assert work_seconds(local(friday, "08:00"), local(friday, "17:00")) == 8 * 3600
    assert work_seconds(local(friday, "11:00"), local(friday, "14:00")) == 2 * 3600
    assert work_seconds(local(friday, "16:00"), local(friday, "20:00")) == 3600
    assert work_seconds(local("2027-01-09", "09:00"), local("2027-01-09", "17:00")) == 0
    assert work_seconds(local("2027-12-24", "08:00"), local("2027-12-24", "17:00")) == 0
    assert work_seconds(local(friday, "16:00"), local("2027-01-11", "09:00")) == 7200


def test_pause_overlap_and_timezone():
    start, end = "2027-01-08T00:00:00Z", "2027-01-08T09:00:00Z"
    pauses = [("2027-01-08T11:30:00+08:00", "2027-01-08T13:30:00+08:00"),
              ("2027-01-08T13:00:00+08:00", "2027-01-08T14:00:00+08:00")]
    assert work_seconds(start, end, pauses) == int(6.5 * 3600)
    assert format_duration(start, end, "finished") == "08:00:00"
    assert format_duration(end, start, "finished") == "00:00:00"
