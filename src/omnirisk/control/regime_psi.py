"""Strictly causal regime classifier, PSI drift monitor, stress correlation, and risk ruler."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def compute_causal_regime(
    close: pd.Series,
    vol_window: int = 20,
    vol_history: int = 120,
    short_ma: int = 20,
    long_ma: int = 60,
) -> pd.DataFrame:
    """Deterministic, strictly causal 3-state market regime classifier (zero lookahead).

    Every row t depends ONLY on close.iloc[:t+1].
    Outputs columns: ['p_up', 'p_range', 'p_down', 'regime', 'vol_rank', 'trend_z'].
    """
    rets = close.pct_change()
    vol = rets.rolling(vol_window, min_periods=vol_window).std()
    ma_s = close.rolling(short_ma, min_periods=short_ma).mean()
    ma_l = close.rolling(long_ma, min_periods=long_ma).mean()

    trend_raw = (ma_s - ma_l) / (ma_l.replace(0.0, np.nan))
    trend_vol = vol * np.sqrt(long_ma)
    trend_z = trend_raw / trend_vol.replace(0.0, np.nan)

    # Strictly causal trailing volatility percentile rank at each t
    vol_vals = vol.to_numpy(dtype=float)
    vol_rank = np.full(len(close), np.nan, dtype=float)
    for t in range(len(close)):
        if np.isnan(vol_vals[t]):
            continue
        start = max(0, t - vol_history + 1)
        window = vol_vals[start : t + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 20:
            vol_rank[t] = float(np.mean(valid <= vol_vals[t]))

    p_up = np.full(len(close), np.nan, dtype=float)
    p_range = np.full(len(close), np.nan, dtype=float)
    p_down = np.full(len(close), np.nan, dtype=float)
    regimes: list[str] = ["warmup"] * len(close)

    tz_vals = trend_z.to_numpy(dtype=float)
    for t in range(len(close)):
        if np.isnan(tz_vals[t]) or np.isnan(vol_rank[t]):
            continue
        # Softmax over deterministic trend/volatility scores (strictly causal)
        s_up = 1.8 * tz_vals[t] - 0.8 * max(0.0, vol_rank[t] - 0.7)
        s_down = -1.8 * tz_vals[t] + 1.0 * max(0.0, vol_rank[t] - 0.7)
        s_range = 0.6 - 1.4 * abs(tz_vals[t]) - 0.5 * max(0.0, vol_rank[t] - 0.75)
        logits = np.array([s_up, s_range, s_down], dtype=float)
        logits -= np.max(logits)
        probs = np.exp(logits)
        probs /= np.sum(probs)
        p_up[t], p_range[t], p_down[t] = float(probs[0]), float(probs[1]), float(probs[2])
        idx = int(np.argmax(probs))
        regimes[t] = ("uptrend", "range", "downtrend")[idx]

    return pd.DataFrame(
        {
            "p_up": p_up,
            "p_range": p_range,
            "p_down": p_down,
            "regime": regimes,
            "vol_rank": vol_rank,
            "trend_z": trend_z,
        },
        index=close.index,
    )


def compute_psi(
    expected: np.ndarray,
    actual: np.ndarray,
    n_bins: int = 5,
    laplace_alpha: float = 0.5,
) -> float:
    """Compute Population Stability Index using bin edges from expected baseline with Jeffreys smoothing.

    Jeffreys smoothing (`alpha=0.5`) prevents small-sample empty bins (e.g. N=20-30 days) from
    exploding PSI via hard `1e-4` clipping while still flagging genuine distributional shifts.
    """
    exp = expected[~np.isnan(expected)]
    act = actual[~np.isnan(actual)]
    if len(exp) < 30 or len(act) < 10:
        return float("nan")

    quantiles = np.linspace(0.0, 1.0, n_bins + 1)
    edges = np.quantile(exp, quantiles)
    edges[0] = -np.inf
    edges[-1] = np.inf
    # Deduplicate edges safely if distribution has ties
    edges = np.unique(edges)
    if len(edges) < 3:
        return 0.0

    exp_counts, _ = np.histogram(exp, bins=edges)
    act_counts, _ = np.histogram(act, bins=edges)
    k = len(exp_counts)

    exp_pct = (exp_counts + laplace_alpha) / (len(exp) + k * laplace_alpha)
    act_pct = (act_counts + laplace_alpha) / (len(act) + k * laplace_alpha)

    return float(np.sum((act_pct - exp_pct) * np.log(act_pct / exp_pct)))


def compute_causal_psi_series(
    close: pd.Series,
    baseline_window: int = 200,
    recent_window: int = 30,
    n_bins: int = 5,
) -> pd.DataFrame:
    """Strictly causal rolling PSI series on daily returns (baseline=[t-B-R, t-R), recent=[t-R, t])."""
    rets = close.pct_change().to_numpy(dtype=float)
    psi_vals = np.full(len(close), np.nan, dtype=float)
    lights: list[str] = ["warmup"] * len(close)

    min_t = baseline_window + recent_window
    for t in range(min_t, len(close)):
        baseline = rets[t - recent_window - baseline_window + 1 : t - recent_window + 1]
        recent = rets[t - recent_window + 1 : t + 1]
        val = compute_psi(baseline, recent, n_bins=n_bins)
        psi_vals[t] = val
        if np.isnan(val):
            lights[t] = "warmup"
        elif val < 0.10:
            lights[t] = "GREEN"
        elif val < 0.25:
            lights[t] = "YELLOW"
        else:
            lights[t] = "RED"

    return pd.DataFrame({"psi": psi_vals, "psi_light": lights}, index=close.index)


def compute_stress_correlations(
    returns_df: pd.DataFrame,
    stress_sigma: float = 1.0,
) -> dict[str, Any]:
    """Compare normal-day vs crash-stress-day (equal-weight portfolio < -stress_sigma) correlations."""
    clean = returns_df.dropna()
    if len(clean) < 30:
        return {"error": "insufficient_overlap_rows", "n_rows": len(clean)}

    ew_ret = clean.mean(axis=1)
    threshold = float(ew_ret.mean() - stress_sigma * ew_ret.std())
    stress_mask = ew_ret <= threshold

    normal_corr = clean.corr()
    stress_corr = clean.loc[stress_mask].corr() if int(stress_mask.sum()) >= 10 else normal_corr

    return {
        "n_total_days": int(len(clean)),
        "n_stress_days": int(stress_mask.sum()),
        "stress_threshold_daily_return": threshold,
        "normal_corr": normal_corr.round(3).to_dict(),
        "stress_corr": stress_corr.round(3).to_dict(),
    }


def compute_risk_ruler(
    close: pd.Series,
    horizon_days: int = 20,
    stop_loss_pct: float = -0.15,
    max_portfolio_tail_loss_pct: float = 0.02,
    low: pd.Series | None = None,
    lookback_days: int = 250,
    n_bootstrap: int = 1000,
    seed: int = 42,
) -> dict[str, Any]:
    """Deterministic Vol-Scaled Block Bootstrap risk ruler + rolling conformal coverage (PICP).

    Computes:
    - [P10, P50, P90] forward return distribution over horizon_days
    - First-passage stop-loss touch probability (incorporating intraday low wicks if supplied)
    - Equal-risk position cap so that |P10| * weight <= max_portfolio_tail_loss_pct
    - Empirical out-of-sample 80% interval coverage (PICP) over trailing window
    """
    rets = close.pct_change().dropna()
    if len(rets) < max(80, horizon_days * 3):
        raise ValueError(f"Need at least {max(80, horizon_days * 3)} return observations.")

    tail = rets.iloc[-lookback_days:]
    vol_recent = float(tail.iloc[-20:].std())
    vol_hist = float(tail.std())
    vol_scale = float(np.clip(vol_recent / max(vol_hist, 1e-8), 0.6, 2.2))

    # Intraday wick multiplier if low prices are supplied
    wick_extra_drop = 0.0
    if low is not None and len(low) == len(close):
        aligned_low = low.loc[tail.index]
        aligned_prev_close = close.shift(1).loc[tail.index]
        intraday_draw = ((aligned_low / aligned_prev_close) - 1.0) - tail
        wick_extra_drop = float(np.nanquantile(intraday_draw.dropna(), 0.15))
        wick_extra_drop = min(0.0, wick_extra_drop)

    rng = np.random.default_rng(seed)
    arr = tail.to_numpy(dtype=float)
    block_len = 5
    n_blocks = int(np.ceil(horizon_days / block_len))
    max_start = len(arr) - block_len

    terminal_returns = np.empty(n_bootstrap, dtype=float)
    touched_stop = 0
    for i in range(n_bootstrap):
        starts = rng.integers(0, max_start + 1, size=n_blocks)
        path_rets = np.concatenate([arr[s : s + block_len] for s in starts])[:horizon_days]
        scaled_rets = np.clip(path_rets * vol_scale, -0.95, 2.0)
        cum_curve = np.cumprod(1.0 + scaled_rets) - 1.0
        terminal_returns[i] = float(cum_curve[-1])
        # Intraday worst point includes wick shock on worst day
        worst_path_dd = float(np.min(cum_curve)) + wick_extra_drop
        if worst_path_dd <= stop_loss_pct:
            touched_stop += 1

    # Empirical trailing out-of-sample PICP audit for an 80% [P10, P90] interval
    hits = 0
    trials = 0
    full_close = close.to_numpy(dtype=float)
    full_rets = close.pct_change().to_numpy(dtype=float)
    audit_start = max(120, len(full_close) - 250 - horizon_days)
    for t in range(audit_start, len(full_close) - horizon_days, 5):
        hist_r = full_rets[max(1, t - 120) : t + 1]
        hist_r = hist_r[~np.isnan(hist_r)]
        if len(hist_r) < 60:
            continue
        # Rolling horizon return approximation via empirical non-overlapping/step quantiles
        fwd_hist = (
            full_close[max(horizon_days, t - 120) : t + 1]
            / full_close[max(0, t - 120 - horizon_days) : t + 1 - horizon_days]
            - 1.0
        )
        if len(fwd_hist) < 20:
            continue
        q10, q90 = np.quantile(fwd_hist, [0.10, 0.90])
        realized = full_close[t + horizon_days] / full_close[t] - 1.0
        if q10 <= realized <= q90:
            hits += 1
        trials += 1

    picp_80 = float(hits / trials) if trials > 0 else float("nan")
    p10, p50, p90 = [float(x) for x in np.quantile(terminal_returns, [0.10, 0.50, 0.90])]
    downside_p10 = abs(min(p10, -0.01))
    equal_risk_weight = float(np.clip(max_portfolio_tail_loss_pct / downside_p10, 0.0, 1.0))

    return {
        "horizon_days": horizon_days,
        "vol_scale_factor": round(vol_scale, 3),
        "p10_return": round(p10, 4),
        "p50_return": round(p50, 4),
        "p90_return": round(p90, 4),
        "stop_loss_pct": stop_loss_pct,
        "stop_touch_prob": round(touched_stop / n_bootstrap, 4),
        "equal_risk_position_cap": round(equal_risk_weight, 4),
        "max_portfolio_tail_loss_pct": max_portfolio_tail_loss_pct,
        "empirical_picp_80": round(picp_80, 4) if not np.isnan(picp_80) else None,
        "picp_trials": trials,
    }
