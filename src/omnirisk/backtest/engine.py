"""Strictly causal, microstructure-aware backtest engine for FSD control-law verification."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from omnirisk.control.market_rules import get_market_rule
from omnirisk.control.regime_psi import compute_causal_psi_series, compute_causal_regime


@dataclass
class AssetInput:
    symbol: str
    market: str  # "CN" | "US" | "CRYPTO"
    ohlc: pd.DataFrame  # DatetimeIndex; columns: open, high, low, close; optional funding_rate


def compute_causal_control_weights(
    assets: list[AssetInput],
    target_daily_vol: float = 0.008,
    vol_lookback: int = 20,
    psi_baseline: int = 120,
    psi_recent: int = 20,
) -> pd.DataFrame:
    """Compute strictly causal target weights at close of day t using ONLY data up to t.

    Guarantee: truncating inputs at any index T produces identical weights on [0..T] (< 1e-12 diff).
    """
    common_index = assets[0].ohlc.index
    for a in assets[1:]:
        common_index = common_index.intersection(a.ohlc.index)
    common_index = common_index.sort_values()

    raw_weights = pd.DataFrame(0.0, index=common_index, columns=[a.symbol for a in assets])

    for a in assets:
        close = a.ohlc.loc[common_index, "close"]
        rets = close.pct_change()
        rolling_vol = rets.rolling(vol_lookback, min_periods=vol_lookback).std()
        regime_df = compute_causal_regime(close)
        psi_df = compute_causal_psi_series(
            close, baseline_window=psi_baseline, recent_window=psi_recent
        )

        # Base inverse-volatility (equal-risk) sizing, strictly causal
        inv_vol_w = (target_daily_vol / rolling_vol.replace(0.0, np.nan)).clip(lower=0.0, upper=0.5)

        # Regime throttle: full in uptrend, 0.65 in range, 0.25 in downtrend
        regime_mult = pd.Series(0.0, index=common_index, dtype=float)
        regime_mult.loc[regime_df["regime"] == "uptrend"] = 1.0
        regime_mult.loc[regime_df["regime"] == "range"] = 0.65
        regime_mult.loc[regime_df["regime"] == "downtrend"] = 0.25

        # PSI drift deceleration: GREEN=1.0, YELLOW=0.8, RED=0.5
        psi_mult = pd.Series(1.0, index=common_index, dtype=float)
        psi_mult.loc[psi_df["psi_light"] == "YELLOW"] = 0.80
        psi_mult.loc[psi_df["psi_light"] == "RED"] = 0.50

        w = (inv_vol_w * regime_mult * psi_mult).fillna(0.0)
        raw_weights[a.symbol] = w

    # Cap total gross leverage <= 1.0 (remaining stays in safe cash)
    gross = raw_weights.sum(axis=1)
    scale = np.where(gross > 1.0, 1.0 / gross.replace(0.0, np.nan), 1.0)
    return raw_weights.mul(scale, axis=0).fillna(0.0)


def _simulate_equity_curve(
    assets: list[AssetInput],
    target_weights: pd.DataFrame,
    use_next_open_fill: bool = True,
    apply_costs_and_rules: bool = True,
) -> dict[str, Any]:
    """Simulate portfolio equity with explicit T->T+1 open execution, fees, limit-down & funding."""
    idx = target_weights.index
    symbols = [a.symbol for a in assets]
    asset_map = {a.symbol: a for a in assets}
    rules = {a.symbol: get_market_rule(a.market) for a in assets}

    closes = pd.DataFrame({s: asset_map[s].ohlc.loc[idx, "close"] for s in symbols})
    opens = pd.DataFrame({s: asset_map[s].ohlc.loc[idx, "open"] for s in symbols})
    fundings = pd.DataFrame(
        {
            s: asset_map[s].ohlc.loc[idx, "funding_rate"]
            if "funding_rate" in asset_map[s].ohlc.columns
            else pd.Series(0.0, index=idx)
            for s in symbols
        }
    )

    n = len(idx)
    equity = np.ones(n, dtype=float)
    daily_rets = np.zeros(n, dtype=float)
    held_w = np.zeros(len(symbols), dtype=float)
    total_turnover = 0.0
    limit_down_deferrals = 0

    for t in range(1, n):
        # Signal decided at close[t-1] (strict causal) or close[t] (cheating lookahead if disabled)
        desired_w = (
            target_weights.iloc[t - 1].to_numpy(dtype=float)
            if use_next_open_fill
            else target_weights.iloc[t].to_numpy(dtype=float)
        )

        # Asset returns
        prev_c = closes.iloc[t - 1].to_numpy(dtype=float)
        curr_o = opens.iloc[t].to_numpy(dtype=float)
        curr_c = closes.iloc[t].to_numpy(dtype=float)

        overnight_ret = (curr_o / prev_c) - 1.0
        intraday_ret = (curr_c / curr_o) - 1.0
        c2c_ret = (curr_c / prev_c) - 1.0

        # Execute rebalance at open[t]
        exec_w = desired_w.copy()
        trade_cost = 0.0

        if apply_costs_and_rules:
            for j, sym in enumerate(symbols):
                rule = rules[sym]
                # A-share limit-down lock: cannot reduce position if opening at limit-down
                if (
                    rule.daily_limit_down_pct is not None
                    and exec_w[j] < held_w[j]
                    and overnight_ret[j] <= rule.daily_limit_down_pct
                ):
                    exec_w[j] = held_w[j]
                    limit_down_deferrals += 1

                delta = abs(exec_w[j] - held_w[j])
                total_turnover += delta
                fee_rate = (rule.commission_bps + rule.slippage_bps) / 10000.0
                trade_cost += delta * fee_rate
        else:
            total_turnover += float(np.sum(np.abs(exec_w - held_w)))

        if use_next_open_fill:
            # Old weights bear overnight gap [close[t-1] -> open[t]]; new weights bear intraday [open[t] -> close[t]]
            port_ret = float(np.dot(held_w, overnight_ret) + np.dot(exec_w, intraday_ret))
        else:
            # Cheating lookahead fills instantly at close[t-1] knowing close[t]
            port_ret = float(np.dot(exec_w, c2c_ret))

        # Deduct crypto funding carry on held notional
        if apply_costs_and_rules:
            carry = 0.0
            for j, sym in enumerate(symbols):
                if rules[sym].has_funding_carry:
                    carry += exec_w[j] * float(fundings.iloc[t, j])
            port_ret -= carry

        port_ret -= trade_cost
        daily_rets[t] = port_ret
        equity[t] = equity[t - 1] * max(0.01, 1.0 + port_ret)
        held_w = exec_w

    eq_series = pd.Series(equity, index=idx)
    ret_series = pd.Series(daily_rets, index=idx)
    metrics = compute_backtest_metrics(eq_series, ret_series, total_turnover)
    metrics["limit_down_deferrals"] = limit_down_deferrals
    return {"equity": eq_series, "returns": ret_series, "metrics": metrics}


def compute_backtest_metrics(
    equity: pd.Series,
    returns: pd.Series,
    total_turnover: float,
    ann_factor: int = 252,
) -> dict[str, Any]:
    """Compute honest survival & statistical metrics including underwater duration and N_eff."""
    n = len(equity)
    years = max(n / ann_factor, 1e-6)
    cagr = float(equity.iloc[-1] ** (1.0 / years) - 1.0)
    vol = float(returns.std() * np.sqrt(ann_factor))
    sharpe = float((returns.mean() * ann_factor) / vol) if vol > 1e-9 else 0.0

    running_max = equity.cummax()
    dd = (equity / running_max) - 1.0
    max_dd = float(dd.min())

    # Longest consecutive underwater days
    longest_uw = 0
    curr_uw = 0
    for is_uw in (dd < 0.0).to_numpy():
        if is_uw:
            curr_uw += 1
            longest_uw = max(longest_uw, curr_uw)
        else:
            curr_uw = 0

    q05 = float(np.quantile(returns, 0.05))
    tail_losses = returns[returns <= q05]
    cvar_5 = float(tail_losses.mean()) if len(tail_losses) > 0 else q05

    return {
        "final_equity": round(float(equity.iloc[-1]), 4),
        "cagr": round(cagr, 4),
        "ann_vol": round(vol, 4),
        "sharpe": round(sharpe, 3),
        "max_drawdown": round(max_dd, 4),
        "longest_underwater_days": int(longest_uw),
        "daily_cvar_5pct": round(cvar_5, 4),
        "annualized_turnover": round(float(total_turnover / years), 3),
        "n_days": int(n),
        "n_eff_independent_20d": int(n // 20),
    }


def run_counterfactual_backtest(assets: list[AssetInput]) -> dict[str, Any]:
    """Run 3-way counterfactual comparison: FSD Control Law vs Naive Equal-Weight vs Cheating Lookahead."""
    control_w = compute_causal_control_weights(assets)
    idx = control_w.index
    n_assets = len(assets)

    naive_w = pd.DataFrame(1.0 / n_assets, index=idx, columns=[a.symbol for a in assets])

    # Deliberately flawed cheating strategy: classic retail bug — computes signal using close[t]
    # (missing .shift(1)) and fills at close[t-1] with zero fees/slippage/limit-down rules.
    cheat_w = control_w.copy()
    for a in assets:
        close = a.ohlc.loc[idx, "close"]
        same_day_ret = close.pct_change().fillna(0.0)
        # Uses today's close[t] return to decide whether to hold today's bar (missing .shift(1))
        cheat_w[a.symbol] = np.where(same_day_ret > 0.0, np.maximum(cheat_w[a.symbol], 1.0 / n_assets), 0.0)

    res_control = _simulate_equity_curve(assets, control_w, use_next_open_fill=True, apply_costs_and_rules=True)
    res_naive = _simulate_equity_curve(assets, naive_w, use_next_open_fill=True, apply_costs_and_rules=True)
    res_cheat = _simulate_equity_curve(assets, cheat_w, use_next_open_fill=False, apply_costs_and_rules=False)

    return {
        "control_law": res_control,
        "naive_equal_weight": res_naive,
        "cheating_lookahead": res_cheat,
        "control_weights": control_w,
    }


def generate_synthetic_three_market_panel(n_days: int = 900, seed: int = 7) -> list[AssetInput]:
    """Deterministic 3-market panel (CN ETF + US Tech + Crypto) with an embedded liquidity crash week."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2022-01-03", periods=n_days)

    # Shared global liquidity factor with embedded Dash-for-Cash crash shocks where all risk assets sell off together
    macro = rng.normal(0.0004, 0.008, size=n_days)
    for start, end, mu, sd in [
        (220, 240, -0.022, 0.018),
        (420, 445, -0.025, 0.020),
        (610, 625, -0.020, 0.016),
        (650, 760, 0.0028, 0.006),
    ]:
        if n_days >= end:
            macro[start:end] = rng.normal(mu, sd, size=end - start)

    specs = [
        ("cn:etf:510300", "CN", 0.60, 0.007, 0.0001, 0.0),
        ("us:equity:NVDA", "US", 1.35, 0.014, 0.0005, 0.0),
        ("crypto:perp:BTCUSDT", "CRYPTO", 1.65, 0.018, 0.0005, 0.0002),
    ]
    assets: list[AssetInput] = []
    for sym, mkt, beta, idio_vol, drift, funding in specs:
        idio = rng.normal(drift, idio_vol, size=n_days)
        rets = np.clip(beta * macro + idio, -0.25, 0.25)
        if mkt == "CN":
            rets = np.clip(rets, -0.10, 0.10)
        close = 100.0 * np.cumprod(1.0 + rets)
        open_gap = rng.normal(0.0, idio_vol * 0.35, size=n_days)
        open_px = np.concatenate([[100.0], close[:-1] * (1.0 + open_gap[1:])])
        high_px = np.maximum(open_px, close) * (1.0 + np.abs(rng.normal(0.0, idio_vol * 0.4, size=n_days)))
        low_px = np.minimum(open_px, close) * (1.0 - np.abs(rng.normal(0.0, idio_vol * 0.4, size=n_days)))
        df = pd.DataFrame(
            {
                "open": open_px,
                "high": high_px,
                "low": low_px,
                "close": close,
                "funding_rate": np.full(n_days, funding, dtype=float),
            },
            index=dates,
        )
        assets.append(AssetInput(symbol=sym, market=mkt, ohlc=df))
    return assets
