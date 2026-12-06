"""Regime-conditioned factor synthesis, orthogonal weighting, and strictly causal Walk-Forward Meta-Labeling."""

from __future__ import annotations

import hashlib
from typing import Any

import numpy as np
import pandas as pd

from omnirisk.control.market_rules import MARKET_RULES
from omnirisk.factors.registry import (
    FactorContext,
    FactorSpec,
    compute_factor_orthogonality_diagnostics,
    evaluate_factor_panel,
)

# Category weights conditioned on (causal_regime, game_mode)
# Prevents blind equal-weighting across incompatible regimes.
CATEGORY_WEIGHTS: dict[tuple[str, str], dict[str, float]] = {
    ("UP", "growth_momentum"): {
        "microstructure": 0.30,
        "volatility": 0.20,
        "positioning": 0.15,
        "cross_asset": 0.35,
    },
    ("UP", "trend_swing"): {
        "microstructure": 0.25,
        "volatility": 0.25,
        "positioning": 0.15,
        "cross_asset": 0.35,
    },
    ("UP", "deep_value"): {
        "microstructure": 0.25,
        "volatility": 0.20,
        "positioning": 0.30,
        "cross_asset": 0.25,
    },
    ("RANGE", "growth_momentum"): {
        "microstructure": 0.30,
        "volatility": 0.25,
        "positioning": 0.25,
        "cross_asset": 0.20,
    },
    ("RANGE", "deep_value"): {
        "microstructure": 0.25,
        "volatility": 0.20,
        "positioning": 0.35,
        "cross_asset": 0.20,
    },
    ("DOWN", "growth_momentum"): {
        "microstructure": 0.20,
        "volatility": 0.35,
        "positioning": 0.25,
        "cross_asset": 0.20,
    },
    ("DOWN", "deep_value"): {
        "microstructure": 0.25,
        "volatility": 0.25,
        "positioning": 0.35,
        "cross_asset": 0.15,
    },
}

DEFAULT_CATEGORY_WEIGHTS: dict[str, float] = {
    "microstructure": 0.28,
    "volatility": 0.22,
    "positioning": 0.25,
    "cross_asset": 0.25,
}


def _normalize_regime_key(regime: str) -> str:
    r = regime.strip().lower()
    if r in ("up", "uptrend", "bull"):
        return "UP"
    if r in ("down", "downtrend", "bear"):
        return "DOWN"
    return "RANGE"


def compute_composite_series(
    z_df: pd.DataFrame,
    specs: list[FactorSpec],
    regime: str,
    game_mode: str,
    redundancy_weights: dict[str, float] | None = None,
    factor_decay_weights: dict[str, float] | None = None,
) -> pd.Series:
    """Synthesize directional composite factor score series conditioned on regime, game_mode, orthogonality & live IC decay."""
    cat_w = CATEGORY_WEIGHTS.get((_normalize_regime_key(regime), game_mode.lower()), DEFAULT_CATEGORY_WEIGHTS)
    red_w = redundancy_weights or {}
    dec_w = factor_decay_weights or {}

    weighted_sum = pd.Series(0.0, index=z_df.index)
    total_abs_w = pd.Series(0.0, index=z_df.index)

    for spec in specs:
        if spec.directionality == 0 or spec.name not in z_df.columns:
            continue
        s = z_df[spec.name]
        w = (
            cat_w.get(spec.category, 0.25)
            * float(red_w.get(spec.name, 1.0))
            * float(dec_w.get(spec.name, 1.0))
        )
        valid = s.notna()
        weighted_sum = weighted_sum + (s.fillna(0.0) * float(spec.directionality) * w)
        total_abs_w = total_abs_w + valid.astype(float) * w

    comp = weighted_sum / total_abs_w.where(total_abs_w > 1e-8, np.nan)

    # Volatility Squeeze + Volume Burst conviction booster (non-directional context factors)
    if "gk_vol_squeeze" in z_df.columns and "diurnal_volume_z" in z_df.columns:
        sq = z_df["gk_vol_squeeze"].fillna(0.0)
        vz = z_df["diurnal_volume_z"].fillna(0.0)
        # Coiled spring (sq < -0.5) releasing with abnormal diurnal volume (vz > 1.0) amplifies signal
        booster = np.where((sq < -0.4) & (vz > 0.8), 1.18, 1.0)
        comp = comp * booster

    return comp.clip(-5.0, 5.0)


def _fit_l2_logistic(X: np.ndarray, y: np.ndarray, l2: float = 2.0, n_iter: int = 12) -> np.ndarray:
    """Zero-dependency L2-regularized logistic regression via damped Newton-IRLS."""
    n, d = X.shape
    Xb = np.column_stack([np.ones(n), X])
    w = np.zeros(d + 1, dtype=float)
    reg = np.diag([0.0] + [l2] * d)

    for _ in range(n_iter):
        logits = np.clip(Xb @ w, -20.0, 20.0)
        p = 1.0 / (1.0 + np.exp(-logits))
        grad = Xb.T @ (p - y) + reg @ w
        W = np.clip(p * (1.0 - p), 1e-6, 0.25)
        H = (Xb.T * W) @ Xb + reg + np.eye(d + 1) * 1e-6
        try:
            step = np.linalg.solve(H, grad)
        except np.linalg.LinAlgError:
            break
        w -= step
        if float(np.max(np.abs(step))) < 1e-5:
            break
    return w


def compute_walkforward_meta_filter(
    bars: pd.DataFrame,
    z_df: pd.DataFrame,
    composite: pd.Series,
    market: str,
    horizon_bars: int = 5,
) -> dict[str, Any]:
    """Strictly causal Lopez-de-Prado style Meta-Labeling filter.

    Trains ONLY on past bars whose `horizon_bars` outcome is already realized strictly before the latest bar.
    Predicts calibrated P(fee-adjusted directional win) & expected net return for the current bar.
    """
    close = bars["close"].astype(float)
    rule = MARKET_RULES.get(market.upper(), MARKET_RULES["US"])
    rt_cost = 2.0 * (rule.commission_bps + rule.slippage_bps) / 10_000.0

    # Realized forward return over horizon_bars (ONLY used on rows i <= n - 1 - horizon_bars!)
    fwd_ret = (close.shift(-horizon_bars) / close) - 1.0
    dir_sign = np.sign(composite).replace(0.0, np.nan)
    dir_net_ret = dir_sign * fwd_ret - rt_cost

    # Meta-features describing signal quality & microstructure health
    abs_comp = composite.abs().fillna(0.0)
    sq = z_df["gk_vol_squeeze"].fillna(0.0) if "gk_vol_squeeze" in z_df.columns else pd.Series(0.0, index=bars.index)
    illiq = z_df["amihud_illiq_z"].fillna(0.0) if "amihud_illiq_z" in z_df.columns else pd.Series(0.0, index=bars.index)
    stress = z_df["stress_corr_jump"].fillna(0.0) if "stress_corr_jump" in z_df.columns else pd.Series(0.0, index=bars.index)
    vol_z = z_df["diurnal_volume_z"].fillna(0.0) if "diurnal_volume_z" in z_df.columns else pd.Series(0.0, index=bars.index)

    feat_df = pd.DataFrame(
        {
            "abs_comp": abs_comp,
            "sq_coiled": (-sq).clip(-3.0, 3.0),
            "illiq_pen": (-illiq).clip(-3.0, 3.0),
            "stress_pen": (-stress).clip(-3.0, 3.0),
            "vol_confirm": vol_z.clip(-3.0, 3.0),
        },
        index=bars.index,
    )

    n = len(bars)
    latest_comp = float(composite.iloc[-1]) if pd.notna(composite.iloc[-1]) else 0.0
    if n <= horizon_bars + 25:
        # Cold-start conservative shrinkage prior when history is short
        base_prob = float(np.clip(0.50 + 0.06 * min(abs(latest_comp), 2.5), 0.35, 0.72))
        return {
            "meta_prob": round(base_prob, 4),
            "expected_net_return": round((base_prob - 0.5) * 0.02 - rt_cost, 5),
            "train_samples": 0,
            "model_mode": "cold_start_prior",
            "roundtrip_cost_bps": round(rt_cost * 10_000.0, 1),
        }

    # Strict causal training slice: only indices up to n - 1 - horizon_bars
    train_end = n - horizon_bars
    train_mask = (
        composite.iloc[:train_end].abs() >= 0.45
    ) & dir_net_ret.iloc[:train_end].notna()

    X_train = feat_df.iloc[:train_end].loc[train_mask].to_numpy(dtype=float)
    y_ret = dir_net_ret.iloc[:train_end].loc[train_mask].to_numpy(dtype=float)
    y_bin = (y_ret > 0.0).astype(float)

    x_now = feat_df.iloc[-1].to_numpy(dtype=float)

    if len(y_bin) < 20 or len(np.unique(y_bin)) < 2:
        hit_rate = float(np.mean(y_bin)) if len(y_bin) >= 5 else 0.50
        # Shrink toward 0.50 to prevent small-sample overconfidence
        shrink = len(y_bin) / (len(y_bin) + 15.0)
        prob = shrink * hit_rate + (1.0 - shrink) * 0.50
        exp_ret = float(np.mean(y_ret)) * shrink if len(y_ret) >= 5 else -rt_cost
        return {
            "meta_prob": round(float(np.clip(prob, 0.15, 0.85)), 4),
            "expected_net_return": round(float(exp_ret), 5),
            "train_samples": int(len(y_bin)),
            "model_mode": "empirical_shrinkage",
            "roundtrip_cost_bps": round(rt_cost * 10_000.0, 1),
        }

    # Standardize training features strictly on X_train (no leakage from x_now!)
    mu = X_train.mean(axis=0)
    sd = np.where(X_train.std(axis=0) > 1e-8, X_train.std(axis=0), 1.0)
    X_train_std = (X_train - mu) / sd
    x_now_std = np.clip((x_now - mu) / sd, -4.0, 4.0)

    w = _fit_l2_logistic(X_train_std, y_bin, l2=3.0)
    logit_now = float(np.clip(w[0] + float(x_now_std @ w[1:]), -4.0, 4.0))
    raw_prob = 1.0 / (1.0 + np.exp(-logit_now))
    # Conservative calibration shrinkage toward base rate (fights overfitting)
    base_rate = float(y_bin.mean())
    shrink = len(y_bin) / (len(y_bin) + 20.0)
    cal_prob = float(np.clip(shrink * raw_prob + (1.0 - shrink) * base_rate, 0.10, 0.90))

    avg_win = float(np.mean(y_ret[y_ret > 0.0])) if np.any(y_ret > 0.0) else 0.005
    avg_loss = float(np.mean(y_ret[y_ret <= 0.0])) if np.any(y_ret <= 0.0) else -0.005
    exp_net = cal_prob * avg_win + (1.0 - cal_prob) * avg_loss

    return {
        "meta_prob": round(cal_prob, 4),
        "expected_net_return": round(float(exp_net), 5),
        "train_samples": int(len(y_bin)),
        "model_mode": "walkforward_l2_logistic",
        "roundtrip_cost_bps": round(rt_cost * 10_000.0, 1),
    }


def synthesize_signal_packet(
    ctx: FactorContext,
    game_mode: str,
    daily_context: dict[str, Any] | None = None,
    event_flags: list[dict[str, Any]] | None = None,
    position_cost: float | None = None,
    falsification_price: float | None = None,
    stop_loss_pct: float = -0.15,
    composite_threshold: float = 1.25,
    meta_prob_threshold: float = 0.56,
    factor_decay_weights: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Run full 14-factor panel -> orthogonality check -> regime synthesis -> meta-filter -> decision packet."""
    raw_df, z_df, specs = evaluate_factor_panel(ctx)
    ortho = compute_factor_orthogonality_diagnostics(z_df)

    dctx = daily_context or {}
    regime = str(dctx.get("regime", "RANGE"))
    psi_light = str(dctx.get("psi_light", "GREEN"))

    comp_series = compute_composite_series(
        z_df=z_df,
        specs=specs,
        regime=regime,
        game_mode=game_mode,
        redundancy_weights=ortho["redundancy_weights"],  # type: ignore[arg-type]
        factor_decay_weights=factor_decay_weights,
    )
    meta = compute_walkforward_meta_filter(
        bars=ctx.bars,
        z_df=z_df,
        composite=comp_series,
        market=ctx.market,
        horizon_bars=5,
    )

    latest_ts = ctx.bars.index[-1]
    latest_close = float(ctx.bars["close"].iloc[-1])
    latest_low = float(ctx.bars["low"].iloc[-1])
    latest_comp = float(comp_series.iloc[-1]) if pd.notna(comp_series.iloc[-1]) else 0.0

    # PSI Red Light automatically damps statistical factor conviction
    warnings: list[str] = []
    if psi_light == "RED":
        latest_comp *= 0.55
        warnings.append("PSI 红灯（特征分布显著漂移）：已自动衰减统计因子置信度 45%，禁止重仓")
    elif psi_light == "YELLOW":
        latest_comp *= 0.85
        warnings.append("PSI 黄灯（分布轻度漂移）：建议按保守仓位上限操作")

    if event_flags:
        for ef in event_flags:
            warnings.append(str(ef["warning"]))

    # Position / falsification price monitor
    position_alerts: list[str] = []
    if falsification_price is not None and latest_close <= float(falsification_price):
        position_alerts.append(
            f"🚨 收盘价 {latest_close:.2f} 已跌破预设证伪红线 {float(falsification_price):.2f}！"
        )
    elif falsification_price is not None and latest_low <= float(falsification_price):
        position_alerts.append(
            f"⚠️ 盘中插针低点 {latest_low:.2f} 触及证伪线 {float(falsification_price):.2f}（实体收盘尚未跌破）"
        )
    if position_cost is not None and position_cost > 0:
        pnl = (latest_close / float(position_cost)) - 1.0
        if pnl <= stop_loss_pct:
            position_alerts.append(
                f"🚨 持仓浮亏 {pnl:.1%} 已击穿止损阈值 {stop_loss_pct:.0%}（成本 {position_cost:.2f}）"
            )

    if latest_comp >= composite_threshold:
        direction = "LONG_BIAS"
    elif latest_comp <= -composite_threshold:
        direction = "RISK_OFF_OR_SHORT"
    else:
        direction = "NEUTRAL"

    factor_rows: list[dict[str, Any]] = []
    factor_z_map: dict[str, float] = {}
    for spec in specs:
        rv = raw_df[spec.name].iloc[-1] if spec.name in raw_df.columns else np.nan
        zv = z_df[spec.name].iloc[-1] if spec.name in z_df.columns else np.nan
        raw_val = None if pd.isna(rv) else round(float(rv), 6)
        z_val = None if pd.isna(zv) else round(float(zv), 3)
        if z_val is not None:
            factor_z_map[spec.name] = z_val
        factor_rows.append(
            {
                "factor_name": spec.name,
                "category": spec.category,
                "directionality": spec.directionality,
                "raw_value": raw_val,
                "z_score": z_val,
                "description_zh": spec.description_zh,
            }
        )

    # Top drivers sorted by |z_score|
    top_drivers = sorted(
        [r for r in factor_rows if r["z_score"] is not None],
        key=lambda r: -abs(float(r["z_score"])),
    )[:5]

    should_alert = bool(position_alerts) or (
        direction != "NEUTRAL" and float(meta["meta_prob"]) >= meta_prob_threshold
    )

    sig_key = f"{ctx.symbol}|{ctx.market}|{ctx.timeframe}|{latest_ts.isoformat()}"
    signal_id = f"sig_{hashlib.sha1(sig_key.encode()).hexdigest()[:12]}"

    return {
        "signal_id": signal_id,
        "symbol": ctx.symbol,
        "market": ctx.market.upper(),
        "timeframe": ctx.timeframe,
        "ts": latest_ts.isoformat(),
        "game_mode": game_mode,
        "regime": regime,
        "psi_light": psi_light,
        "entry_close": round(latest_close, 4),
        "composite_score": round(latest_comp, 3),
        "direction": direction,
        "meta_prob": meta["meta_prob"],
        "expected_net_return": meta["expected_net_return"],
        "meta_model_mode": meta["model_mode"],
        "meta_train_samples": meta["train_samples"],
        "equal_risk_cap": dctx.get("equal_risk_cap"),
        "p10_return": dctx.get("p10_return"),
        "stop_touch_prob": dctx.get("stop_touch_prob"),
        "orthogonality": {
            "n_active_factors": ortho["n_active_factors"],
            "effective_independent_factors": ortho["effective_independent_factors"],
            "high_corr_pairs": ortho["high_corr_pairs"],
        },
        "factor_z_scores": factor_z_map,
        "factor_rows": factor_rows,
        "top_drivers": top_drivers,
        "event_flags": event_flags or [],
        "position_alerts": position_alerts,
        "warnings": warnings,
        "should_alert": should_alert,
        "disclaimer": "Deterministic quantitative factor & risk telemetry only; not investment advice.",
    }
