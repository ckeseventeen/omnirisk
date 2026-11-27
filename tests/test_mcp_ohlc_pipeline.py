"""End-to-end tests for all 11 data-agnostic MCP tools receiving upstream OHLC bars."""

from __future__ import annotations

import json
from pathlib import Path

from omnirisk.backtest.engine import generate_synthetic_three_market_panel
from omnirisk.mcp_server import (
    audit_case_graph_gaps,
    commit_t0_decision,
    evaluate_regime_psi_from_ohlc,
    evaluate_risk_ruler_from_ohlc,
    get_blind_case_dossier,
    get_game_mode_rubric,
    get_ledger_calibration_summary,
    mcp,
    query_case_graph,
    replay_decision_with_future_ohlc,
    reveal_blind_case_outcome,
    run_backtest_from_ohlc,
)


def _df_to_bars(df) -> list[dict]:
    bars = []
    for dt, row in df.iterrows():
        item = {
            "date": dt.strftime("%Y-%m-%d"),
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
        }
        if "funding_rate" in df.columns:
            item["funding_rate"] = float(row["funding_rate"])
        bars.append(item)
    return bars


def test_mcp_ohlc_risk_regime_and_backtest_pipeline(tmp_path: Path) -> None:
    panel = generate_synthetic_three_market_panel(n_days=350, seed=42)
    assets_bars = [
        {"symbol": a.symbol, "market": a.market, "label_zh": a.symbol, "bars": _df_to_bars(a.ohlc)}
        for a in panel
    ]

    # 1. Risk ruler from upstream OHLC bars
    ruler_res = json.loads(
        evaluate_risk_ruler_from_ohlc(
            symbol="crypto:perp:BTCUSDT",
            market="CRYPTO",
            bars=assets_bars[2]["bars"],
            stop_loss_pct=-0.15,
        )
    )
    assert ruler_res["n_bars"] == 350
    assert 0.0 <= ruler_res["risk_ruler"]["stop_touch_prob"] <= 1.0
    assert 0.0 < ruler_res["risk_ruler"]["equal_risk_position_cap"] <= 1.0

    # 2. Causal regime + PSI + stress correlation from upstream OHLC bars
    reg_res = json.loads(evaluate_regime_psi_from_ohlc(assets_bars))
    assert len(reg_res["assets"]) == 3
    assert reg_res["stress_correlations"] is not None
    assert reg_res["stress_correlations"]["n_total_days"] > 300

    # 3. Real-OHLC counterfactual backtest + live workbench refresh
    html_out = tmp_path / "workbench_real.html"
    snap_out = tmp_path / "latest_backtest.json"
    bt_res = json.loads(
        run_backtest_from_ohlc(
            assets_bars,
            refresh_workbench=True,
            workbench_output_path=str(html_out),
            snapshot_output_path=str(snap_out),
        )
    )
    assert bt_res["status"] == "ok"
    assert bt_res["data_source_mode"] == "real_market_ohlc"
    assert html_out.exists()
    html_text = html_out.read_text(encoding="utf-8")
    assert "real_market_ohlc" in html_text


def test_mcp_t0_commit_and_future_ohlc_replay(tmp_path: Path) -> None:
    db_path = str(tmp_path / "test_ledger.db")

    # Commit T0 decision
    commit_res = json.loads(
        commit_t0_decision(
            decision_id="dec_mcp_20261126_01",
            asset_urn="us:equity:NVDA",
            action="BUY",
            entry_price=100.0,
            planned_weight=0.12,
            thesis="Ecosystem moat intact",
            market_priced_in="Slowing capex",
            falsification_conditions=["Data center growth < 15%"],
            subjective_prob=0.75,
            game_mode="growth_momentum",
            stop_loss_pct=-0.15,
            referenced_case_ids=["buffett_2016_apple", "buffett_2011_ibm"],
            redteam_warnings=["PSI YELLOW"],
            redteam_overridden=False,
            ledger_db_path=db_path,
        )
    )
    assert commit_res["status"] == "committed"
    assert Path(commit_res["markdown_export"]).exists()

    # Settle against realized future OHLC bars
    future_bars = [
        {"date": "2026-12-01", "open": 101.0, "high": 108.0, "low": 98.0, "close": 106.0},
        {"date": "2026-12-15", "open": 106.0, "high": 118.0, "low": 104.0, "close": 115.0},
    ]
    rep_res = json.loads(
        replay_decision_with_future_ohlc(
            decision_id="dec_mcp_20261126_01",
            future_bars=future_bars,
            logic_was_sound=True,
            notes="Verified earnings beat",
            ledger_db_path=db_path,
        )
    )
    assert rep_res["evaluation"]["realized_return"] == 0.15
    assert rep_res["evaluation"]["stop_hit_intraday"] is False
    assert rep_res["evaluation"]["quadrant"] == "good_logic_good_outcome"
    assert rep_res["calibration_summary"]["mean_brier_score"] == 0.0625

    summary = json.loads(get_ledger_calibration_summary(ledger_db_path=db_path))
    assert summary["n_decisions"] == 1
    assert summary["calibration_summary"]["n_reviews"] == 1


def test_mcp_graph_game_mode_and_blind_tools_registered() -> None:
    rubric_all = json.loads(get_game_mode_rubric())
    assert len(rubric_all["available_modes"]) == 4

    rubric_gm = json.loads(get_game_mode_rubric("growth_momentum"))
    assert rubric_gm["game_mode"] == "growth_momentum"
    assert len(rubric_gm["mandatory_redteam_questions"]) >= 4

    q = json.loads(query_case_graph(game_mode="growth_momentum", limit=4))
    assert len(q["hop1_matches"]) == 4
    assert q["game_mode_rubric"]["game_mode"] == "growth_momentum"

    audit = json.loads(audit_case_graph_gaps())
    assert audit["total_cases"] == 104
    blind = json.loads(get_blind_case_dossier("ashare_2023_2024_innolight_ai_optical"))
    assert "t0_scenario_prompt" in blind
    rev = json.loads(reveal_blind_case_outcome("ashare_2023_2024_innolight_ai_optical"))
    assert rev["investor"] == "ashare_cycle_case"
    assert mcp.name == "omnirisk"
