"""Multi-market trading-session calendar (CN / US DST-aware / CRYPTO 24x7) and event-window risk flags."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from typing import Any
from zoneinfo import ZoneInfo

TZ_CN = ZoneInfo("Asia/Shanghai")
TZ_US = ZoneInfo("America/New_York")


def is_market_open(
    market: str,
    now_utc: datetime | None = None,
    include_us_extended: bool = False,
) -> tuple[bool, str]:
    """Return (is_open, session_label) for CN, US (DST-aware), or CRYPTO."""
    mkt = market.upper()
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    if mkt == "CRYPTO":
        return True, "24x7"

    if mkt == "CN":
        local = now.astimezone(TZ_CN)
        if local.weekday() >= 5:
            return False, "cn_weekend"
        t = local.time()
        if time(9, 25) <= t <= time(11, 32):
            return True, "cn_morning"
        if time(13, 0) <= t <= time(15, 2):
            return True, "cn_afternoon"
        return False, "cn_closed"

    if mkt == "US":
        local = now.astimezone(TZ_US)
        if local.weekday() >= 5:
            return False, "us_weekend"
        t = local.time()
        if time(9, 30) <= t <= time(16, 5):
            return True, "us_regular"
        if include_us_extended and (time(4, 0) <= t < time(9, 30) or time(16, 5) < t <= time(20, 0)):
            return True, "us_extended"
        return False, "us_closed"

    return True, "always"


def check_event_risk_flags(
    market: str,
    events: list[dict[str, Any]] | None,
    as_of: date | None = None,
) -> list[dict[str, Any]]:
    """Flag upcoming macro / earnings / unlock event windows within warn_days_before."""
    if not events:
        return []
    mkt = market.upper()
    today = as_of or datetime.now(timezone.utc).date()
    flags: list[dict[str, Any]] = []
    for ev in events:
        ev_markets = [str(m).upper() for m in ev.get("markets", [])]
        if ev_markets and mkt not in ev_markets:
            continue
        try:
            ev_date = date.fromisoformat(str(ev["date"]))
        except Exception:
            continue
        warn_days = int(ev.get("warn_days_before", 3))
        delta = (ev_date - today).days
        if 0 <= delta <= warn_days:
            flags.append(
                {
                    "event": str(ev["name"]),
                    "date": str(ev["date"]),
                    "days_until": delta,
                    "warning": f"距【{ev['name']}】仅剩 {delta} 天，注意跳空与事件波动风险",
                }
            )
    return flags
