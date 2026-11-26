from datetime import date, datetime, timezone

import pytest

from jarvis.market.calendar import MarketCalendar, easter, fx_sessions, nyse_early_closes, nyse_holidays

UTC = timezone.utc

# Published NYSE schedules
NYSE_2025 = {"2025-01-01", "2025-01-20", "2025-02-17", "2025-04-18", "2025-05-26", "2025-06-19", "2025-07-04",
             "2025-09-01", "2025-11-27", "2025-12-25"}
NYSE_2026 = {"2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
             "2026-09-07", "2026-11-26", "2026-12-25"}
NYSE_2027 = {"2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05",
             "2027-09-06", "2027-11-25", "2027-12-24"}


@pytest.mark.parametrize("year,expected", [(2025, NYSE_2025), (2026, NYSE_2026), (2027, NYSE_2027)])
def test_nyse_holidays_match_published_schedule(year, expected):
    assert {d.isoformat() for d in nyse_holidays(year)} == expected


def test_new_year_on_saturday_is_not_observed_on_friday():
    assert date(2021, 12, 31) not in nyse_holidays(2022)   # 1 Jan 2022 was a Saturday
    assert date(2022, 1, 1) not in nyse_holidays(2022)


def test_early_closes():
    assert set(nyse_early_closes(2025)) == {date(2025, 7, 3), date(2025, 11, 28), date(2025, 12, 24)}
    assert set(nyse_early_closes(2026)) == {date(2026, 11, 27), date(2026, 12, 24)}   # 3 Jul 2026 is the holiday


def test_easter():
    assert easter(2024) == date(2024, 3, 31)
    assert easter(2026) == date(2026, 4, 5)
    assert easter(2027) == date(2027, 3, 28)


def test_nyse_session_status():
    cal = MarketCalendar()
    thanksgiving = cal.status("nyse", datetime(2026, 11, 26, 16, 0, tzinfo=UTC))
    assert not thanksgiving.is_open and "Thanksgiving" in thanksgiving.reason
    assert thanksgiving.opens_at == datetime(2026, 11, 27, 14, 30, tzinfo=UTC)
    early = cal.status("nyse", datetime(2026, 11, 27, 17, 59, tzinfo=UTC))
    assert early.is_open and early.early_close and early.closes_at == datetime(2026, 11, 27, 18, 0, tzinfo=UTC)
    assert not cal.status("nyse", datetime(2026, 11, 27, 18, 0, tzinfo=UTC)).is_open
    # DST: 9:30 New York is 13:30 UTC in summer
    assert cal.status("nyse", datetime(2026, 7, 15, 13, 31, tzinfo=UTC)).is_open
    assert not cal.status("nyse", datetime(2026, 7, 15, 13, 29, tzinfo=UTC)).is_open


def test_fx_and_metal_weekend_and_daily_break():
    cal = MarketCalendar()
    sat = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
    assert not cal.status("fx", sat).is_open
    assert cal.status("fx", sat).opens_at == datetime(2026, 11, 29, 22, 0, tzinfo=UTC)   # Sun 17:00 NY (EST)
    assert cal.status("fx", datetime(2026, 11, 29, 22, 1, tzinfo=UTC)).is_open
    brk = cal.status("metal", datetime(2026, 11, 25, 22, 30, tzinfo=UTC))   # Wed 17:30 NY
    assert not brk.is_open and "maintenance" in brk.reason
    assert cal.status("fx", datetime(2026, 11, 25, 22, 30, tzinfo=UTC)).is_open
    assert not cal.status("fx", datetime(2026, 12, 25, 15, 0, tzinfo=UTC)).is_open
    assert cal.status("crypto", sat).is_open


def test_fx_sessions_report_local_business_hours():
    s = {x["name"]: x for x in fx_sessions(datetime(2026, 11, 25, 14, 0, tzinfo=UTC))}
    assert s["London"]["active"] and s["New York"]["active"] and not s["Tokyo"]["active"]
