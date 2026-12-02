"""Declarative, strictly causal factor registry with robust MAD z-scoring and collinearity diagnostics."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Literal

import numpy as np
import pandas as pd

FactorCategory = Literal["microstructure", "volatility", "positioning", "cross_asset"]


@dataclass(frozen=True)
class FactorContext:
    """Point-in-time market context passed to every registered factor function."""

    symbol: str
    market: str
    timeframe: str
    bars: pd.DataFrame
    benchmark_bars: pd.DataFrame | None = None
    leader_bars: pd.DataFrame | None = None
    derivatives: pd.DataFrame | None = None


@dataclass(frozen=True)
class FactorSpec:
    """Metadata + pure causal callable for a pluggable factor."""

    name: str
    category: FactorCategory
    directionality: int  # +1 bullish when high, -1 risk/contrarian warning when high, 0 regime context
    min_bars: int
    markets: tuple[str, ...]
    description_zh: str
    fn: Callable[[FactorContext], pd.Series] = field(repr=False)


_FACTOR_REGISTRY: dict[str, FactorSpec] = {}


def register_factor(
    *,
    name: str,
    category: FactorCategory,
    directionality: int,
    min_bars: int = 20,
    markets: tuple[str, ...] = ("CN", "US", "CRYPTO"),
    description_zh: str = "",
) -> Callable[[Callable[[FactorContext], pd.Series]], Callable[[FactorContext], pd.Series]]:
    """Decorator registering a pure causal factor into the global OmniRisk Factor Registry."""

    def decorator(fn: Callable[[FactorContext], pd.Series]) -> Callable[[FactorContext], pd.Series]:
        _FACTOR_REGISTRY[name] = FactorSpec(
            name=name,
            category=category,
            directionality=int(directionality),
            min_bars=int(min_bars),
            markets=tuple(m.upper() for m in markets),
            description_zh=description_zh,
            fn=fn,
        )
        return fn

    return decorator


def list_factors(market: str | None = None) -> list[FactorSpec]:
    """List all registered factors (optionally filtered by market)."""
    _ensure_builtin_factors_loaded()
    specs = list(_FACTOR_REGISTRY.values())
    if market:
        mkt = market.upper()
        specs = [s for s in specs if mkt in s.markets]
    return sorted(specs, key=lambda s: (s.category, s.name))


def get_factor(name: str) -> FactorSpec:
    _ensure_builtin_factors_loaded()
    if name not in _FACTOR_REGISTRY:
        raise KeyError(f"Unknown factor '{name}'. Available: {sorted(_FACTOR_REGISTRY)}")
    return _FACTOR_REGISTRY[name]


def causal_robust_zscore(
    series: pd.Series,
    window: int = 60,
    min_periods: int = 15,
    clip: float = 5.0,
) -> pd.Series:
    """Strictly causal rolling MAD-winsorized z-score (zero lookahead, falls back to rolling std if MAD=0)."""
    s = pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan)
    med = s.rolling(window=window, min_periods=min_periods).median()
    abs_dev = (s - med).abs()
    mad = abs_dev.rolling(window=window, min_periods=min_periods).median() * 1.4826
    std = s.rolling(window=window, min_periods=min_periods).std(ddof=0)
    scale = mad.where(mad > 1e-10, std)
    z = (s - med) / scale.where(scale > 1e-10, np.nan)
    return z.clip(-clip, clip)


def evaluate_factor_panel(
    ctx: FactorContext,
    factor_names: list[str] | None = None,
    z_window: int = 60,
) -> tuple[pd.DataFrame, pd.DataFrame, list[FactorSpec]]:
    """Compute raw and causally standardized z-score DataFrames for all applicable factors.

    Returns (raw_df, z_df, specs_used). Every column is strictly causal under prefix truncation.
    """
    _ensure_builtin_factors_loaded()
    if factor_names is not None:
        specs = [get_factor(n) for n in factor_names]
    else:
        specs = list_factors(market=ctx.market)

    raw_cols: dict[str, pd.Series] = {}
    z_cols: dict[str, pd.Series] = {}
    idx = ctx.bars.index

    for spec in specs:
        raw_s = spec.fn(ctx).reindex(idx)
        raw_s = pd.to_numeric(raw_s, errors="coerce").replace([np.inf, -np.inf], np.nan)
        raw_cols[spec.name] = raw_s
        z_cols[spec.name] = causal_robust_zscore(
            raw_s,
            window=z_window,
            min_periods=min(15, max(5, spec.min_bars // 2)),
        )

    raw_df = pd.DataFrame(raw_cols, index=idx)
    z_df = pd.DataFrame(z_cols, index=idx)
    return raw_df, z_df, specs


def compute_factor_orthogonality_diagnostics(
    z_df: pd.DataFrame,
    corr_threshold: float = 0.70,
) -> dict[str, object]:
    """Measure pairwise collinearity across factors and compute inverse-redundancy weights."""
    valid_cols = [c for c in z_df.columns if z_df[c].notna().sum() >= 15]
    if len(valid_cols) < 2:
        return {
            "n_active_factors": len(valid_cols),
            "high_corr_pairs": [],
            "effective_independent_factors": float(len(valid_cols)),
            "redundancy_weights": {c: 1.0 for c in z_df.columns},
        }

    corr = z_df[valid_cols].corr().fillna(0.0)
    high_pairs: list[dict[str, object]] = []
    for i, c1 in enumerate(valid_cols):
        for c2 in valid_cols[i + 1 :]:
            val = float(corr.loc[c1, c2])
            if abs(val) >= corr_threshold:
                high_pairs.append({"factor_a": c1, "factor_b": c2, "corr": round(val, 3)})

    # Effective number of orthogonal dimensions via participation ratio of correlation eigenvalues
    eigvals = np.linalg.eigvalsh(corr.to_numpy(dtype=float))
    eigvals = np.clip(eigvals, 0.0, None)
    eff_n = float((eigvals.sum() ** 2) / max(1e-12, float(np.sum(eigvals**2))))

    # Down-weight redundant factors proportionally to average |corr| with peers
    redundancy_weights: dict[str, float] = {}
    for c in z_df.columns:
        if c not in valid_cols:
            redundancy_weights[c] = 1.0
            continue
        peer_abs_corr = float(corr.loc[c].abs().sum() - 1.0)
        redundancy_weights[c] = round(1.0 / (1.0 + 0.5 * max(0.0, peer_abs_corr)), 4)

    return {
        "n_active_factors": len(valid_cols),
        "high_corr_pairs": sorted(high_pairs, key=lambda x: -abs(float(x["corr"]))),
        "effective_independent_factors": round(eff_n, 2),
        "redundancy_weights": redundancy_weights,
    }


def _ensure_builtin_factors_loaded() -> None:
    if _FACTOR_REGISTRY:
        return
    # Import factor modules to populate @register_factor entries
    from omnirisk.factors import cross_asset, microstructure, positioning, volatility  # noqa: F401
