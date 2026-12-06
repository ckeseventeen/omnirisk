"""Strictly causal cross-asset alpha factors: beta-stripped residual momentum, lead-lag spillover & stress corr jump."""

from __future__ import annotations

import numpy as np
import pandas as pd

from omnirisk.factors.registry import FactorContext, register_factor


@register_factor(
    name="residual_momentum",
    category="cross_asset",
    directionality=1,
    min_bars=30,
    description_zh="剥离大盘 Beta 后的纯残差动量（滚动 OLS 剥离基准涨跌；若标的即基准或高度共线则自动退化为波动率标准化自身动量）",
)
def factor_residual_momentum(ctx: FactorContext) -> pd.Series:
    close = ctx.bars["close"].astype(float)
    r_i = np.log(close / close.shift(1))
    self_vol = r_i.rolling(20, min_periods=10).std(ddof=0).clip(lower=1e-6)
    self_mom = r_i.rolling(10, min_periods=5).sum() / (self_vol * np.sqrt(10.0))

    if ctx.benchmark_bars is None or ctx.benchmark_bars.empty:
        return self_mom

    b_close = ctx.benchmark_bars["close"].astype(float).reindex(ctx.bars.index, method="ffill")
    r_b = np.log(b_close / b_close.shift(1))

    # Strictly causal rolling OLS: beta_t = Cov(r_i, r_b) / Var(r_b)
    cov_ib = r_i.rolling(40, min_periods=15).cov(r_b)
    var_b = r_b.rolling(40, min_periods=15).var()
    beta = (cov_ib / (var_b + 1e-12)).clip(-3.0, 3.0).fillna(0.0)
    alpha = (r_i.rolling(40, min_periods=15).mean() - beta * r_b.rolling(40, min_periods=15).mean()).fillna(0.0)

    resid = r_i - (alpha + beta * r_b.fillna(0.0))
    resid_vol = resid.rolling(20, min_periods=10).std(ddof=0)
    resid_mom = resid.rolling(10, min_periods=5).sum() / (resid_vol.clip(lower=1e-6) * np.sqrt(10.0))

    # Row-by-row strictly causal self-regression / near-collinearity guard:
    # Prevents magnifying 1e-16 floating-point residual noise into +5.0 sigma when asset == benchmark (e.g. BTCUSDT / 510300).
    roll_corr = r_i.rolling(40, min_periods=15).corr(r_b).abs().fillna(0.0)
    collinear = (roll_corr > 0.985) | (resid_vol < 0.08 * self_vol)
    return self_mom.where(collinear, resid_mom)


@register_factor(
    name="lead_lag_spillover",
    category="cross_asset",
    directionality=1,
    min_bars=25,
    description_zh="跨市场领先滞后传导因子（用滞后 1 期上游领先资产如美股/BTC 动量乘以动态交叉相关，捕捉跨市场传导信号）",
)
def factor_lead_lag_spillover(ctx: FactorContext) -> pd.Series:
    idx = ctx.bars.index
    leader = ctx.leader_bars if ctx.leader_bars is not None and not ctx.leader_bars.empty else ctx.benchmark_bars
    if leader is None or leader.empty:
        return pd.Series(np.nan, index=idx)

    close = ctx.bars["close"].astype(float)
    r_i = np.log(close / close.shift(1))

    l_close = leader["close"].astype(float).reindex(idx, method="ffill")
    # Strict 1-bar lag on leader to ensure zero contemporaneous leakage
    r_lead_lag = np.log(l_close / l_close.shift(1)).shift(1)
    lead_vol = r_lead_lag.rolling(20, min_periods=10).std(ddof=0).clip(lower=1e-6)
    lead_z = r_lead_lag.rolling(4, min_periods=2).sum() / (lead_vol * 2.0)

    xcorr = r_i.rolling(40, min_periods=15).corr(r_lead_lag).clip(-1.0, 1.0).fillna(0.0)
    return lead_z * xcorr


@register_factor(
    name="stress_corr_jump",
    category="cross_asset",
    directionality=-1,
    min_bars=30,
    description_zh="跨市场大跌日动态相关性跳变（短窗相关性相对基线骤升且伴随基准下跌，触发流动性休克/假分散系统警报）",
)
def factor_stress_corr_jump(ctx: FactorContext) -> pd.Series:
    idx = ctx.bars.index
    ref = ctx.leader_bars if ctx.leader_bars is not None and not ctx.leader_bars.empty else ctx.benchmark_bars
    if ref is None or ref.empty:
        return pd.Series(np.nan, index=idx)

    close = ctx.bars["close"].astype(float)
    r_i = np.log(close / close.shift(1))

    b_close = ref["close"].astype(float).reindex(idx, method="ffill")
    r_b = np.log(b_close / b_close.shift(1))

    corr_short = r_i.rolling(20, min_periods=10).corr(r_b)
    corr_long = r_i.rolling(60, min_periods=20).corr(r_b)
    corr_jump = (corr_short - corr_long).clip(-1.5, 1.5)

    # Amplify during downside market stress (systemic correlation -> 1 risk)
    downside_gate = pd.Series(
        np.where(r_b.rolling(5, min_periods=1).sum() < 0.0, 1.0, 0.25),
        index=idx,
    )
    return corr_jump * downside_gate
