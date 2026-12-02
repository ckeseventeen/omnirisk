"""Strictly causal positioning, derivatives crowding, ETF premium & parabolic exhaustion factors."""

from __future__ import annotations

import numpy as np
import pandas as pd

from omnirisk.factors.registry import FactorContext, causal_robust_zscore, register_factor


@register_factor(
    name="funding_oi_crowding",
    category="positioning",
    directionality=-1,
    min_bars=15,
    markets=("CRYPTO",),
    description_zh="Crypto 永续资金费率 × 未平仓合约(OI) × 盘口深度拥挤度（正极值=杠杆多头拥挤防多杀多；负极值=空头拥挤逼空燃料）",
)
def factor_funding_oi_crowding(ctx: FactorContext) -> pd.Series:
    idx = ctx.bars.index
    if ctx.derivatives is None or ctx.derivatives.empty:
        return pd.Series(np.nan, index=idx)

    deriv = ctx.derivatives.reindex(idx, method="ffill")
    close = ctx.bars["close"].astype(float)
    ret_4 = np.log(close / close.shift(4))

    parts: list[pd.Series] = []
    if "funding_rate" in deriv.columns:
        fr = pd.to_numeric(deriv["funding_rate"], errors="coerce")
        parts.append(causal_robust_zscore(fr, window=40, min_periods=6))
    if "open_interest" in deriv.columns:
        oi = pd.to_numeric(deriv["open_interest"], errors="coerce")
        oi_chg = np.log((oi + 1e-8) / (oi.shift(4) + 1e-8))
        signed_oi = oi_chg * np.sign(ret_4.fillna(0.0))
        parts.append(0.75 * causal_robust_zscore(signed_oi, window=40, min_periods=8))
    if "orderbook_imbalance" in deriv.columns:
        obi = pd.to_numeric(deriv["orderbook_imbalance"], errors="coerce")
        parts.append(0.4 * obi.clip(-1.0, 1.0))

    if not parts:
        return pd.Series(np.nan, index=idx)
    combined = pd.concat(parts, axis=1).mean(axis=1, skipna=True)
    return combined


@register_factor(
    name="etf_premium_crowding",
    category="positioning",
    directionality=-1,
    min_bars=20,
    markets=("CN", "US"),
    description_zh="场内 ETF 实时折溢价 / 成交额拥挤加速因子（捕捉 A股/美股热门标的筹码拥挤与情绪过热）",
)
def factor_etf_premium_crowding(ctx: FactorContext) -> pd.Series:
    bars = ctx.bars
    idx = bars.index
    close = bars["close"].astype(float)
    qvol = (
        bars["quote_volume"].astype(float)
        if "quote_volume" in bars.columns
        else close * bars["volume"].astype(float)
    )
    ret_5 = np.log(close / close.shift(5))

    # Universal causal turnover-surge crowding component
    med_qv = qvol.rolling(40, min_periods=12).median().clip(lower=1.0)
    turnover_accel = np.log1p((qvol / med_qv).clip(lower=0.0)) * np.sign(ret_5.fillna(0.0))

    if ctx.derivatives is not None and not ctx.derivatives.empty:
        deriv = ctx.derivatives.reindex(idx, method="ffill")
        if "etf_iopv" in deriv.columns:
            iopv = pd.to_numeric(deriv["etf_iopv"], errors="coerce")
            prem = (close - iopv) / (iopv + 1e-8)
            prem_z = causal_robust_zscore(prem, window=40, min_periods=8)
            turnover_accel = turnover_accel + prem_z.fillna(0.0)
        if "crowding_share" in deriv.columns:
            cs = pd.to_numeric(deriv["crowding_share"], errors="coerce")
            cs_z = causal_robust_zscore(cs, window=40, min_periods=8)
            turnover_accel = turnover_accel + 0.5 * cs_z.fillna(0.0) * np.sign(ret_5.fillna(0.0))

    return turnover_accel


@register_factor(
    name="parabolic_exhaustion",
    category="positioning",
    directionality=-1,
    min_bars=25,
    description_zh="抛物线极值衰竭因子（结合 20 期收益峰度 + 上下影线拒绝比 + 短线偏离，识别 FOMO 见顶与恐慌踩踏底）",
)
def factor_parabolic_exhaustion(ctx: FactorContext) -> pd.Series:
    bars = ctx.bars
    open_ = bars["open"].astype(float)
    high = bars["high"].astype(float)
    low = bars["low"].astype(float)
    close = bars["close"].astype(float)

    r = np.log(close / close.shift(1))
    r_5 = np.log(close / close.shift(5))
    vol_20 = r.rolling(20, min_periods=10).std(ddof=0).clip(lower=1e-6)
    move_z = r_5 / (vol_20 * np.sqrt(5.0))

    # Causal rolling excess kurtosis captures fat-tail parabolic acceleration
    kurt = r.rolling(20, min_periods=12).kurt().clip(lower=0.0, upper=12.0).fillna(0.0)
    body_top = np.maximum(open_, close)
    body_bot = np.minimum(open_, close)
    rng = (high - low).clip(lower=1e-8)
    upper_wick = (high - body_top) / rng
    lower_wick = (body_bot - low) / rng
    wick_reject = upper_wick - lower_wick  # >0 = upside rejection, <0 = downside absorption

    return move_z * (1.0 + 0.15 * kurt) + 1.2 * wick_reject
