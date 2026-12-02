"""Pluggable strictly causal factor library for CN, US, and CRYPTO markets."""

from omnirisk.factors import cross_asset, microstructure, positioning, volatility  # noqa: F401
from omnirisk.factors.registry import (
    FactorContext,
    FactorSpec,
    causal_robust_zscore,
    compute_factor_orthogonality_diagnostics,
    evaluate_factor_panel,
    get_factor,
    list_factors,
    register_factor,
)

__all__ = [
    "FactorContext",
    "FactorSpec",
    "register_factor",
    "list_factors",
    "get_factor",
    "causal_robust_zscore",
    "evaluate_factor_panel",
    "compute_factor_orthogonality_diagnostics",
]
