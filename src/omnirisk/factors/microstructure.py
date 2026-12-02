"""Strictly causal intraday & OHLCV microstructure factors (diurnal volume, Amihud, Roll spread, CVD/CLV, VWAP)."""

from __future__ import annotations

import numpy as np
import pandas as pd

from omnirisk.factors.registry import FactorContext, register_factor


@register_factor(
    name="diurnal_volume_z",
    category="microstructure",
    directionality=0,
    min_bars=15,
    description_zh="分时段去噪成交量异常（按同一小时分钟槽位因果对比历史，消除开盘/尾盘 U 型量能假象）",
)
def factor_diurnal_volume_z(ctx: FactorContext) -> pd.Series:
    bars = ctx.bars
    vol = pd.to_numeric(bars["volume"], errors="coerce").fillna(0.0).clip(lower=0.0)
    log_v = np.log1p(vol)

    # Purely point-in-time check: intraday timestamps carry non-midnight (hour, minute)
    idx = bars.index
    tod = pd.Series(idx.hour * 60 + idx.minute, index=idx)
    is_intraday = (idx.hour != 0) | (idx.minute != 0)

    # Strictly causal expanding stats within each (hour, minute) bucket
    slot_count = log_v.groupby(tod).cumcount() + 1
    slot_mean = log_v.groupby(tod).expanding(min_periods=3).mean().droplevel(0).reindex(idx)
    slot_std = log_v.groupby(tod).expanding(min_periods=3).std(ddof=0).droplevel(0).reindex(idx)
    diurnal_z = (log_v - slot_mean) / slot_std.where(slot_std > 1e-8, np.nan)

    # Causal rolling fallback when slot history < 4 or daily bars
    roll_mean = log_v.rolling(20, min_periods=8).mean()
    roll_std = log_v.rolling(20, min_periods=8).std(ddof=0)
    roll_z = (log_v - roll_mean) / roll_std.where(roll_std > 1e-8, np.nan)

    use_diurnal = pd.Series(is_intraday, index=idx) & (slot_count >= 4) & diurnal_z.notna()
    return diurnal_z.where(use_diurnal, roll_z).clip(-5.0, 5.0)


@register_factor(
    name="amihud_illiq_z",
    category="microstructure",
    directionality=-1,
    min_bars=20,
    description_zh="Amihud 非流动性冲击因子（单位成交额引发的绝对收益冲击，飙升预警盘中流动性干涸/插针风险）",
)
def factor_amihud_illiq_z(ctx: FactorContext) -> pd.Series:
    bars = ctx.bars
    close = bars["close"].astype(float)
    qvol = (
        bars["quote_volume"].astype(float)
        if "quote_volume" in bars.columns
        else close * bars["volume"].astype(float)
    )
    abs_ret = np.log(close / close.shift(1)).abs()
    raw_illiq = abs_ret / (qvol.clip(lower=1.0))
    # Log-scale ratio against causal 20-bar median baseline
    log_illiq = np.log(raw_illiq.replace(0.0, np.nan))
    base = log_illiq.rolling(20, min_periods=8).median()
    return (log_illiq - base).fillna(0.0)


@register_factor(
    name="roll_spread_z",
    category="microstructure",
    directionality=-1,
    min_bars=20,
    description_zh="Roll 隐含买卖价差估计（基于价格变动一阶负自协方差，捕捉隐性冲击成本扩张与微结构压力）",
)
def factor_roll_spread_z(ctx: FactorContext) -> pd.Series:
    close = ctx.bars["close"].astype(float)
    dp = close.diff()
    dp_lag = dp.shift(1)
    # Causal rolling autocovariance Cov(ΔP_t, ΔP_{t-1})
    cov = dp.rolling(20, min_periods=10).cov(dp_lag)
    roll_spread = 2.0 * np.sqrt((-cov).clip(lower=0.0)) / close.clip(lower=1e-8)
    return roll_spread


@register_factor(
    name="clv_orderflow_imbal",
    category="microstructure",
    directionality=1,
    min_bars=15,
    description_zh="主动买盘订单流失衡（Crypto 直接用逐笔 Taker 净主动买量 CVD；A股/美股用 CLV 成交量加权净买压）",
)
def factor_clv_orderflow_imbal(ctx: FactorContext) -> pd.Series:
    bars = ctx.bars
    high = bars["high"].astype(float)
    low = bars["low"].astype(float)
    close = bars["close"].astype(float)
    vol = bars["volume"].astype(float).clip(lower=0.0)

    clv = ((2.0 * close - high - low) / (high - low + 1e-10)).clip(-1.0, 1.0)
    if "taker_buy_volume" in bars.columns:
        tb = pd.to_numeric(bars["taker_buy_volume"], errors="coerce")
        taker_imbal = ((2.0 * tb - vol) / (vol + 1e-10)).clip(-1.0, 1.0)
        # Strictly row-by-row causal blend
        imbal = taker_imbal.where(tb.notna(), clv)
    else:
        imbal = clv

    # Volume-weighted 10-bar rolling net orderflow pressure
    w = np.log1p(vol)
    num = (imbal * w).rolling(10, min_periods=5).sum()
    den = w.rolling(10, min_periods=5).sum().clip(lower=1e-8)
    return num / den


@register_factor(
    name="vwap_deviation_slope",
    category="microstructure",
    directionality=1,
    min_bars=20,
    description_zh="波动率标准化 VWAP 偏离与斜率（衡量机构成交均价支撑力度与趋势持续性）",
)
def factor_vwap_deviation_slope(ctx: FactorContext) -> pd.Series:
    bars = ctx.bars
    high = bars["high"].astype(float)
    low = bars["low"].astype(float)
    close = bars["close"].astype(float)
    vol = bars["volume"].astype(float).clip(lower=1e-8)

    typical = (high + low + close) / 3.0
    vwap = (typical * vol).rolling(20, min_periods=8).sum() / vol.rolling(20, min_periods=8).sum()

    # Causal rolling volatility denominator
    ret = np.log(close / close.shift(1))
    vol_denom = ret.rolling(20, min_periods=8).std(ddof=0).clip(lower=1e-5)

    dev = (close - vwap) / (vwap * vol_denom)
    slope = np.log(vwap / vwap.shift(5)) / (vol_denom * np.sqrt(5.0))
    return 0.65 * dev + 0.35 * slope
