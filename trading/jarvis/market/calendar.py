"""Trading calendars and session status.

* ``crypto`` — 24/7.
* ``fx``     — Sunday 17:00 → Friday 17:00 America/New_York; closed 25 Dec and 1 Jan.
* ``metal``  — like FX, plus the daily 17:00–18:00 New York maintenance break.
* ``nyse``   — 09:30–16:00 New York on trading days; 13:00 early closes. Holidays are computed from NYSE rules
  (observance shifts, Good Friday via the Gregorian computus). Ad-hoc closures (e.g. national mourning days) are
  not predictable by rule; when an Alpaca account is configured its calendar endpoint is used to override.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
UTC = ZoneInfo("UTC")


def easter(year: int) -> date:
    """Anonymous Gregorian algorithm (Meeus/Jones/Butcher)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    offset = (weekday - d.weekday()) % 7
    return d + timedelta(days=offset + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    d = date(year + (month == 12), (month % 12) + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: date) -> date | None:
    if d.weekday() == 5:      # Saturday -> Friday
        return d - timedelta(days=1)
    if d.weekday() == 6:      # Sunday -> Monday
        return d + timedelta(days=1)
    return d


def nyse_holidays(year: int) -> dict[date, str]:
    h: dict[date, str] = {}
    ny = date(year, 1, 1)
    if ny.weekday() == 6:
        h[ny + timedelta(days=1)] = "New Year's Day (observed)"
    elif ny.weekday() != 5:          # NYSE does not observe on Friday 31 Dec when 1 Jan is a Saturday
        h[ny] = "New Year's Day"
    h[_nth_weekday(year, 1, 0, 3)] = "Martin Luther King Jr. Day"
    h[_nth_weekday(year, 2, 0, 3)] = "Washington's Birthday"
    h[easter(year) - timedelta(days=2)] = "Good Friday"
    h[_last_weekday(year, 5, 0)] = "Memorial Day"
    if year >= 2022:
        h[_observed(date(year, 6, 19))] = "Juneteenth"
    h[_observed(date(year, 7, 4))] = "Independence Day"
    h[_nth_weekday(year, 9, 0, 1)] = "Labor Day"
    h[_nth_weekday(year, 11, 3, 4)] = "Thanksgiving Day"
    h[_observed(date(year, 12, 25))] = "Christmas Day"
    return h


def nyse_early_closes(year: int) -> dict[date, str]:
    out: dict[date, str] = {}
    jul3 = date(year, 7, 3)
    if jul3.weekday() <= 3:                       # Mon–Thu (if Friday, it is the observed holiday)
        out[jul3] = "Day before Independence Day"
    out[_nth_weekday(year, 11, 3, 4) + timedelta(days=1)] = "Day after Thanksgiving"
    dec24 = date(year, 12, 24)
    if dec24.weekday() <= 3:
        out[dec24] = "Christmas Eve"
    return out


@dataclass
class SessionStatus:
    calendar: str
    is_open: bool
    reason: str
    opens_at: datetime | None = None      # next open (UTC) when closed
    closes_at: datetime | None = None     # next close (UTC) when open
    early_close: bool = False

    def to_dict(self) -> dict:
        return {"calendar": self.calendar, "is_open": self.is_open, "reason": self.reason,
                "opens_at": self.opens_at.isoformat() if self.opens_at else None,
                "closes_at": self.closes_at.isoformat() if self.closes_at else None,
                "early_close": self.early_close}


class MarketCalendar:
    def __init__(self, overrides: dict[date, tuple[time, time] | None] | None = None):
        # overrides: date -> (open, close) NY local, or None for closed (from the broker's calendar)
        self.overrides = overrides or {}

    # ------------------------------------------------------------------ NYSE
    def nyse_hours(self, d: date) -> tuple[time, time, str] | None:
        if d in self.overrides:
            v = self.overrides[d]
            return None if v is None else (v[0], v[1], "broker calendar")
        if d.weekday() >= 5:
            return None
        if d in nyse_holidays(d.year):
            return None
        early = nyse_early_closes(d.year).get(d)
        return (time(9, 30), time(13, 0) if early else time(16, 0), early or "regular session")

    def _nyse(self, now: datetime) -> SessionStatus:
        local = now.astimezone(NY)
        today = local.date()
        hours = self.nyse_hours(today)
        if hours:
            o = datetime.combine(today, hours[0], NY)
            c = datetime.combine(today, hours[1], NY)
            if o <= local < c:
                return SessionStatus("nyse", True, hours[2], closes_at=c.astimezone(UTC),
                                     early_close=hours[1] != time(16, 0))
        # find next open
        d = today
        for _ in range(15):
            h = self.nyse_hours(d)
            if h:
                o = datetime.combine(d, h[0], NY)
                if o > local:
                    reason = self._closed_reason(today, local, hours)
                    return SessionStatus("nyse", False, reason, opens_at=o.astimezone(UTC))
            d += timedelta(days=1)
        return SessionStatus("nyse", False, "closed")

    def _closed_reason(self, today: date, local: datetime, hours) -> str:
        hol = nyse_holidays(today.year).get(today)
        if hol:
            return f"closed: {hol}"
        if today.weekday() >= 5:
            return "closed: weekend"
        if hours and local.time() < hours[0]:
            return "pre-market"
        return "after hours"

    # ------------------------------------------------------------------ FX / metals
    def _fx(self, now: datetime, calendar: str) -> SessionStatus:
        local = now.astimezone(NY)
        wd, t = local.weekday(), local.time()
        five = time(17, 0)
        reopen = time(18, 0) if calendar == "metal" else five
        md = (local.month, local.day)
        if md in ((12, 25), (1, 1)):
            nxt = datetime.combine(local.date() + timedelta(days=1), reopen, NY)
            return SessionStatus(calendar, False, "closed: holiday", opens_at=nxt.astimezone(UTC))
        weekend = (wd == 4 and t >= five) or wd == 5 or (wd == 6 and t < reopen)
        if weekend:
            days_to_sun = (6 - wd) % 7
            nxt = datetime.combine(local.date() + timedelta(days=days_to_sun), reopen, NY)
            return SessionStatus(calendar, False, "closed: weekend", opens_at=nxt.astimezone(UTC))
        if calendar == "metal" and five <= t < reopen:
            nxt = datetime.combine(local.date(), reopen, NY)
            return SessionStatus(calendar, False, "daily maintenance break", opens_at=nxt.astimezone(UTC))
        # open: next close is Friday 17:00 (or today's 17:00 break for metals)
        if calendar == "metal" and t < five:
            close = datetime.combine(local.date(), five, NY)
        elif calendar == "metal":
            close = datetime.combine(local.date() + timedelta(days=1), five, NY)
        else:
            close = datetime.combine(local.date() + timedelta(days=(4 - wd) % 7), five, NY)
        return SessionStatus(calendar, True, "open", closes_at=close.astimezone(UTC))

    def status(self, calendar: str, now: datetime) -> SessionStatus:
        if calendar == "crypto":
            return SessionStatus("crypto", True, "24/7 market")
        if calendar in ("fx", "metal"):
            return self._fx(now, calendar)
        if calendar == "nyse":
            return self._nyse(now)
        raise ValueError(f"unknown calendar '{calendar}'")


FX_SESSIONS = [
    ("Sydney", "Australia/Sydney", time(7, 0), time(16, 0)),
    ("Tokyo", "Asia/Tokyo", time(9, 0), time(18, 0)),
    ("London", "Europe/London", time(8, 0), time(17, 0)),
    ("New York", "America/New_York", time(8, 0), time(17, 0)),
]


def fx_sessions(now: datetime) -> list[dict]:
    """Major FX trading centres and whether each is in its local business hours (weekdays)."""
    out = []
    for name, tz, start, end in FX_SESSIONS:
        z = ZoneInfo(tz)
        local = now.astimezone(z)
        active = local.weekday() < 5 and start <= local.time() < end
        out.append({"name": name, "timezone": tz, "local_time": local.strftime("%H:%M"), "active": active,
                    "hours": f"{start.strftime('%H:%M')}–{end.strftime('%H:%M')}"})
    return out
