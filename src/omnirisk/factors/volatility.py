"""Strictly causal volatility structure, Garman-Klass squeeze, semi-variance jump & tail skew factors."""

from __future__ import annotations

import numpy as np
import pandas as pd

from omnirisk.factors.registry import FactorContext, register_factor


def _garman_klass_variance(bars: pd.DataFrame) -> pd.Series:
    open_ = bars["open"].astype(float).clip(lower=1e-8)
    high = bars["high"].astype(float).clip(lower=1e-8)
    low = bars["low"].astype(float).clip(lower=1e-8)
    close = bars["close"].astype(float).clip(lower=1e-8)

    log_hl = np.log(high / low)
    log_co = np.log(close / open_)
    gk = 0.5 * (log_hl**2) - (2.0 * np.log(2.0) - 1.0) * (log_co**2)
    return gk.clip(lower=1e-12)


@register_factor(
    name="gk_vol_squeeze",
    category="volatility",
    directionality=0,
    min_bars=30,
    description_zh="Garman-Klass 高效区间波动率压缩比（短/长窗对数比：极负值=低波蓄势待爆，极正值=波动率扩张冲击）",
)
def factor_gk_vol_squeeze(ctx: FactorContext) -> pd.Series:
    gk_var = _garman_klass_variance(ctx.bars)
    vol_short = np.sqrt(gk_var.rolling(10, min_periods=6).mean())
    vol_long = np.sqrt(gk_var.rolling(60, min_periods=20).mean())
    return np.log((vol_short + 1e-8) / (vol_long + 1e-8))


@register_factor(
    name="signed_jump_variation",
    category="volatility",
    directionality=1,
    min_bars=20,
    description_zh="已实现半方差符号跳跃变差 SJ = (RV+ - RV-) / (RV+ + RV-)（区分主力放量推升跳跃 vs 恐慌砸盘跳跃）",
)
def factor_signed_jump_variation(ctx: FactorContext) -> pd.Series:
    close = ctx.bars["close"].astype(float)
    r = np.log(close / close.shift(1))
    rv_pos = (r.clip(lower=0.0) ** 2).rolling(20, min_periods=10).sum()
    rv_neg = (r.clip(upper=0.0) ** 2).rolling(20, min_periods=10).sum()
    return (rv_pos - rv_neg) / (rv_pos + rv_neg + 1e-12)


@register_factor(
    name="downside_vol_skew",
    category="volatility",
    directionality=-1,
    min_bars=20,
    description_zh="下行波动占比与期权隐波压力（高值代表左尾下行波动主导或 Deribit DVOL/25Δ 偏度恶化）",
)
def factor_downside_vol_skew(ctx: FactorContext) -> pd.Series:
    close = ctx.bars["close"].astype(float)
    r = np.log(close / close.shift(1))
    rv_neg = (r.clip(upper=0.0) ** 2).rolling(20, min_periods=10).sum()
    rv_tot = (r**2).rolling(20, min_periods=10).sum()
    down_ratio = rv_neg / (rv_tot + 1e-12)  # in [0, 1], >0.5 means downside dominance

    out = (down_ratio - 0.5) * 2.0
    if ctx.derivatives is not None and not ctx.derivatives.empty:
        deriv = ctx.derivatives.reindex(ctx.bars.index, method="ffill")
        if "iv_dvol" in deriv.columns:
            dvol = pd.to_numeric(deriv["iv_dvol"], errors="coerce")
            dvol_chg = np.log((dvol + 1e-6) / (dvol.shift(8) + 1e-6))
            out = out + 0.5 * dvol_chg.fillna(0.0)
        if "skew_25d" in deriv.columns:
            skew = pd.to_numeric(deriv["skew_25d"], errors="coerce")
            # More negative 25d risk reversal => puts richer => higher left-tail fear
            out = out + (-0.08 * skew).fillna(0.0)
    return out
