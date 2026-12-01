"""
One source of truth for "now".

The models have no idea what day it is. Left to themselves they will read a
rent agreement running to 30 April 2025 and cheerfully call it active, because
nothing in the prompt says otherwise. Every LLM call therefore carries the
current date (see `LLMClient._with_today`), and anything that reasons about
"today" — expiry alerts, days remaining — uses `today()` from here rather than
`date.today()`, so the answer matches the user's calendar, not the server's.

The app serves India, so the default zone is Asia/Kolkata; override with
`APP_TIMEZONE` if that ever changes. Stored timestamps stay UTC.
"""
from __future__ import annotations

import logging
import os
from datetime import date, datetime, timedelta, timezone
from typing import Optional

logger = logging.getLogger(__name__)

DEFAULT_TZ = "Asia/Kolkata"
_FALLBACK_OFFSET = timedelta(hours=5, minutes=30)   # IST, if tzdata is missing


def _tzname() -> str:
    return os.getenv("APP_TIMEZONE", DEFAULT_TZ)


def tzinfo() -> timezone:
    """The app's timezone, falling back to a fixed IST offset if the system has
    no tz database (some slim containers ship without one)."""
    name = _tzname()
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)                       # type: ignore[return-value]
    except Exception:
        logger.warning("Timezone %r unavailable — falling back to UTC+05:30", name)
        return timezone(_FALLBACK_OFFSET, "IST")


def now() -> datetime:
    """Timezone-aware current time in the app's zone."""
    return datetime.now(tzinfo())


def today() -> date:
    """The current date as the user experiences it, not as the server's UTC
    clock sees it. Between 00:00 and 05:30 IST those differ by a day."""
    return now().date()


def today_human() -> str:
    """'Saturday, 23 August 2026' — no platform-specific strftime padding."""
    n = now()
    return f"{n:%A}, {n.day} {n:%B %Y}"


def today_iso() -> str:
    return today().isoformat()


def today_context(*, with_time: bool = False) -> str:
    """The block prepended to every system prompt.

    Deliberately explicit about the failure it exists to prevent: a model that
    knows the date will still call an expired agreement "active" unless it is
    told to actually compare the document's dates against today.
    """
    n = now()
    clock = f" {n:%H:%M}" if with_time else ""
    return (
        f"CURRENT DATE: {today_iso()}{clock} ({today_human()}), {_tzname()}.\n"
        "Quote that date exactly as given if you are asked what day it is — do "
        "not recalculate the weekday yourself, it is already correct.\n"
        "Use it as today whenever time matters. Before describing anything as "
        "active, current, valid, ongoing, upcoming or expired, compare the dates "
        "in the document against today's date and say which it is. A document "
        "existing does not make it current — an agreement whose end date has "
        "passed is EXPIRED, and you must say so plainly, with the date. "
        "Treat your training cut-off as irrelevant; the date above is correct."
    )


def describe_period(start: Optional[str], end: Optional[str]) -> str:
    """'expired 1 year 4 months ago' / 'ends in 27 days' — for UI badges."""
    t = today()
    try:
        e = date.fromisoformat(end) if end else None
    except ValueError:
        e = None
    if e is None:
        return ""
    days = (e - t).days
    if days < 0:
        return f"expired {_span(-days)} ago"
    if days == 0:
        return "expires today"
    return f"expires in {_span(days)}"


def _span(days: int) -> str:
    if days < 31:
        return f"{days} day" + ("" if days == 1 else "s")
    months = days // 30
    if months < 12:
        return f"{months} month" + ("" if months == 1 else "s")
    years, rem = divmod(months, 12)
    out = f"{years} year" + ("" if years == 1 else "s")
    if rem:
        out += f" {rem} month" + ("" if rem == 1 else "s")
    return out
