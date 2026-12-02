"""Abstract market data adapter contract and deterministic offline 3-market dataset generator."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import numpy as np
import pandas as pd


class MarketFeedAdapter(ABC):
    """Hot-swappable interface so free public feeds can be upgraded to QMT/LongPort/IBKR without touching factors."""

    market: str

    @abstractmethod
    def fetch_bars(
        self,
        feed_symbol: str,
        timeframe: str = "15m",
        limit: int = 240,
    ) -> pd.DataFrame:
        """Return DatetimeIndex OHLCV DataFrame with columns [open, high, low, close, volume, quote_volume, taker_buy_volume?]."""

    def fetch_derivatives(self, feed_symbol: str, limit: int = 60) -> pd.DataFrame:
        """Return optional DatetimeIndex DataFrame of funding/OI/OBI/DVOL/IOPV positioning snapshots."""
        return pd.DataFrame()


def _sim_ohlcv(
    index: pd.DatetimeIndex,
    base_price: float,
    returns: np.ndarray,
    base_vol: float,
    rng: np.random.Generator,
    include_taker: bool = False,
) -> pd.DataFrame:
    n = len(index)
    close = np.empty(n, dtype=float)
    open_ = np.empty(n, dtype=float)
    high = np.empty(n, dtype=float)
    low = np.empty(n, dtype=float)
    volume = np.empty(n, dtype=float)

    price = base_price
    for i in range(n):
        gap = rng.normal(0.0, 0.0015)
        o = price * (1.0 + gap)
        c = max(0.5, price * (1.0 + returns[i]))
        spread = abs(returns[i]) + abs(rng.normal(0.0, 0.004))
        h = max(o, c) * (1.0 + spread * 0.55)
        lo = max(0.1, min(o, c) * (1.0 - spread * 0.55))
        # Diurnal U-shape volume profile for intraday timestamps
        tod_mult = 1.0
        if index[i].hour in (9, 14, 15, 21):
            tod_mult = 1.85
        vol_shock = 1.0 + 18.0 * abs(returns[i])
        v = max(100.0, base_vol * tod_mult * vol_shock * np.exp(rng.normal(0.0, 0.25)))
        open_[i], high[i], low[i], close[i], volume[i] = o, h, lo, c, v
        price = c

    df = pd.DataFrame(
        {
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quote_volume": close * volume,
        },
        index=index,
    )
    df.index.name = "ts"
    if include_taker:
        # Taker buy ratio correlates positively with bar return + realistic noise
        buy_frac = np.clip(0.50 + 8.0 * returns + rng.normal(0.0, 0.06, size=n), 0.12, 0.88)
        df["taker_buy_volume"] = df["volume"] * buy_frac
    return df


def generate_offline_three_market_dataset(seed: int = 17) -> dict[str, Any]:
    """Generate realistic correlated CN/US/CRYPTO daily + 15m + derivatives panel for offline verification & tests."""
    rng = np.random.default_rng(seed)
    n_daily = 320
    daily_idx = pd.bdate_range("2025-08-01", periods=n_daily)
    # 15m intraday window (240 bars ~ several sessions)
    intra_idx = pd.date_range("2026-11-28 09:30:00", periods=240, freq="15min")

    # Shared macro factor with a late-window stress pulse + risk-on surge
    macro_d = rng.normal(0.0002, 0.006, size=n_daily)
    macro_d[180:200] -= 0.014  # mini shock
    macro_i = rng.normal(0.0001, 0.0018, size=len(intra_idx))
    macro_i[-12:-6] -= 0.0045
    macro_i[-5:] += 0.0055

    specs = [
        ("510300.SH", "CN", 4.10, 0.65, 0.008, 2_000_000.0, False),
        ("002050.SZ", "CN", 31.0, 0.85, 0.017, 650_000.0, False),
        ("300308.SZ", "CN", 135.0, 0.95, 0.022, 420_000.0, False),
        ("QQQ", "US", 505.0, 0.90, 0.011, 3_500_000.0, False),
        ("NVDA", "US", 142.0, 1.25, 0.024, 5_000_000.0, False),
        ("BTCUSDT", "CRYPTO", 92000.0, 1.15, 0.026, 1_500.0, True),
        ("ETHUSDT", "CRYPTO", 3400.0, 1.35, 0.032, 18_000.0, True),
    ]

    daily_bars: dict[str, pd.DataFrame] = {}
    intraday_bars: dict[str, pd.DataFrame] = {}
    derivatives: dict[str, pd.DataFrame] = {}

    for sym, mkt, p0, beta, idio_vol, vol_base, has_taker in specs:
        r_d = beta * macro_d + rng.normal(0.0003, idio_vol, size=n_daily)
        r_i = beta * macro_i + rng.normal(0.00005, idio_vol * 0.25, size=len(intra_idx))
        # Give 300308.SZ and BTCUSDT distinctive late-window microstructure signatures
        if sym == "300308.SZ":
            r_i[-8:] += 0.0065  # strong idiosyncratic residual momentum breakout
        if sym == "BTCUSDT":
            r_i[-6:] += 0.0050

        daily_bars[sym] = _sim_ohlcv(daily_idx, p0, r_d, vol_base * 16.0, rng, include_taker=has_taker)
        intraday_bars[sym] = _sim_ohlcv(intra_idx, float(daily_bars[sym]["close"].iloc[-1]), r_i, vol_base, rng, include_taker=has_taker)

        if mkt == "CRYPTO":
            n_i = len(intra_idx)
            oi = 100_000.0 * np.exp(np.cumsum(rng.normal(0.0004, 0.008, size=n_i)))
            oi[-8:] *= np.linspace(1.0, 1.18, 8)
            funding = np.clip(0.0001 + 0.006 * pd.Series(r_i).rolling(12, min_periods=1).mean().to_numpy() + rng.normal(0, 0.00008, n_i), -0.001, 0.002)
            obi = np.clip(4.0 * r_i + rng.normal(0, 0.15, n_i), -0.9, 0.9)
            dvol = 58.0 + np.cumsum(rng.normal(0.0, 0.35, n_i))
            skew = rng.normal(-2.0, 1.5, n_i)
            derivatives[sym] = pd.DataFrame(
                {
                    "funding_rate": funding,
                    "open_interest": oi,
                    "orderbook_imbalance": obi,
                    "iv_dvol": dvol,
                    "skew_25d": skew,
                },
                index=intra_idx,
            )
            derivatives[sym].index.name = "ts"
        elif sym == "510300.SH":
            c = intraday_bars[sym]["close"].to_numpy()
            iopv = c * (1.0 - rng.normal(0.0002, 0.0015, size=len(c)))
            derivatives[sym] = pd.DataFrame(
                {"etf_iopv": iopv, "crowding_share": rng.uniform(0.03, 0.09, size=len(c))},
                index=intra_idx,
            )
            derivatives[sym].index.name = "ts"

    # Benchmark mapping
    benchmarks_daily = {
        "CN": daily_bars["510300.SH"],
        "US": daily_bars["QQQ"],
        "CRYPTO": daily_bars["BTCUSDT"],
    }
    benchmarks_intraday = {
        "CN": intraday_bars["510300.SH"],
        "US": intraday_bars["QQQ"],
        "CRYPTO": intraday_bars["BTCUSDT"],
    }

    return {
        "daily_bars": daily_bars,
        "intraday_bars": intraday_bars,
        "derivatives": derivatives,
        "benchmarks_daily": benchmarks_daily,
        "benchmarks_intraday": benchmarks_intraday,
    }
