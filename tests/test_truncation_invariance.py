"""Hard anti-lookahead gate: Truncation Invariance (< 1e-12) and microstructure checks."""

import numpy as np
import pandas as pd

from omnirisk.backtest.engine import (
    AssetInput,
    _simulate_equity_curve,
    compute_causal_control_weights,
    generate_synthetic_three_market_panel,
    run_counterfactual_backtest,
)
from omnirisk.control.regime_psi import compute_causal_psi_series, compute_causal_regime


def test_truncation_invariance_under_1e_12() -> None:
    """Truncating input history at T=550 must yield identical regime, PSI, and weights on [0..549]."""
    full_panel = generate_synthetic_three_market_panel(n_days=900, seed=11)
    cutoff = 550
    trunc_panel = [
        AssetInput(symbol=a.symbol, market=a.market, ohlc=a.ohlc.iloc[:cutoff].copy())
        for a in full_panel
    ]

    # 1. Regime invariance
    for full_a, trunc_a in zip(full_panel, trunc_panel, strict=True):
        reg_full = compute_causal_regime(full_a.ohlc["close"]).iloc[:cutoff]
        reg_trunc = compute_causal_regime(trunc_a.ohlc["close"])
        for col in ("p_up", "p_range", "p_down", "vol_rank", "trend_z"):
            diff = np.nanmax(
                np.abs(reg_full[col].fillna(0.0).to_numpy() - reg_trunc[col].fillna(0.0).to_numpy())
            )
            assert diff < 1e-12, f"Lookahead detected in regime.{col}: max diff={diff}"
        assert (reg_full["regime"].to_numpy() == reg_trunc["regime"].to_numpy()).all()

    # 2. PSI invariance
    for full_a, trunc_a in zip(full_panel, trunc_panel, strict=True):
        psi_full = compute_causal_psi_series(full_a.ohlc["close"]).iloc[:cutoff]
        psi_trunc = compute_causal_psi_series(trunc_a.ohlc["close"])
        diff = np.nanmax(
            np.abs(psi_full["psi"].fillna(0.0).to_numpy() - psi_trunc["psi"].fillna(0.0).to_numpy())
        )
        assert diff < 1e-12, f"Lookahead detected in PSI: max diff={diff}"

    # 3. Full multi-asset control-law target weight invariance
    w_full = compute_causal_control_weights(full_panel).iloc[:cutoff]
    w_trunc = compute_causal_control_weights(trunc_panel)
    max_w_diff = float(np.max(np.abs(w_full.to_numpy() - w_trunc.to_numpy())))
    assert max_w_diff < 1e-12, f"Lookahead detected in control weights: max diff={max_w_diff}"


def test_ashare_limit_down_defers_sell_execution() -> None:
    """When an A-share opens at limit-down (-10%), a sell order must be deferred rather than magically filled."""
    dates = pd.bdate_range("2025-01-02", periods=5)
    df = pd.DataFrame(
        {
            "open": [10.0, 10.0, 9.0, 8.9, 9.0],
            "high": [10.1, 10.1, 9.0, 9.1, 9.2],
            "low": [9.9, 9.9, 9.0, 8.8, 8.9],
            "close": [10.0, 10.0, 9.0, 9.0, 9.1],
        },
        index=dates,
    )
    asset = AssetInput(symbol="cn:etf:test", market="CN", ohlc=df)
    # Hold 1.0 on day 0-1, try to sell to 0.0 at day 2 open when stock gaps -10% limit down
    weights = pd.DataFrame({"cn:etf:test": [1.0, 0.0, 0.0, 0.0, 0.0]}, index=dates)
    res = _simulate_equity_curve([asset], weights, use_next_open_fill=True, apply_costs_and_rules=True)
    assert res["metrics"]["limit_down_deferrals"] == 1


def test_counterfactual_backtest_exposes_cheating_inflation() -> None:
    panel = generate_synthetic_three_market_panel(n_days=900, seed=7)
    bt = run_counterfactual_backtest(panel)
    # Cheating lookahead must have absurdly higher Sharpe than causal control law
    assert bt["cheating_lookahead"]["metrics"]["sharpe"] > bt["control_law"]["metrics"]["sharpe"] + 1.0
    # Control law should meaningfully reduce max drawdown compared to naive equal-weight
    assert abs(bt["control_law"]["metrics"]["max_drawdown"]) < abs(
        bt["naive_equal_weight"]["metrics"]["max_drawdown"]
    )
