"""Microstructure rules for CN A-shares, US equities, and Crypto perpetual/spot markets."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MarketRule:
    market: str
    trading_days_per_year: int
    commission_bps: float
    slippage_bps: float
    t_plus_one: bool
    daily_limit_down_pct: float | None  # e.g. -0.098 for CN 10% limit-down detection
    check_intraday_wick_stop: bool
    has_funding_carry: bool


MARKET_RULES: dict[str, MarketRule] = {
    "CN": MarketRule(
        market="CN",
        trading_days_per_year=242,
        commission_bps=3.0,
        slippage_bps=5.0,
        t_plus_one=True,
        daily_limit_down_pct=-0.098,
        check_intraday_wick_stop=False,
        has_funding_carry=False,
    ),
    "US": MarketRule(
        market="US",
        trading_days_per_year=252,
        commission_bps=1.0,
        slippage_bps=3.0,
        t_plus_one=False,
        daily_limit_down_pct=None,
        check_intraday_wick_stop=True,
        has_funding_carry=False,
    ),
    "CRYPTO": MarketRule(
        market="CRYPTO",
        trading_days_per_year=365,
        commission_bps=5.0,
        slippage_bps=8.0,
        t_plus_one=False,
        daily_limit_down_pct=None,
        check_intraday_wick_stop=True,
        has_funding_carry=True,
    ),
}


def get_market_rule(market: str) -> MarketRule:
    key = market.upper()
    if key not in MARKET_RULES:
        raise ValueError(f"Unsupported market '{market}'. Expected one of {sorted(MARKET_RULES)}.")
    return MARKET_RULES[key]
