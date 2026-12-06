"""Tests for Harness Phase 2: Personal Failure Memory distillation, top recall priority & adaptive IC decay damping."""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from omnirisk.factors import FactorContext, evaluate_factor_panel
from omnirisk.feeds.base import generate_offline_three_market_dataset
from omnirisk.graph import CaseGraphIndex, load_cases
from omnirisk.harness.memory import distill_personal_failure_case
from omnirisk.monitor.synthesis import compute_composite_series
from omnirisk.schema import AttributionQuadrant, DecisionAction, DecisionRecord, GameMode

CASES_DIR = Path(__file__).resolve().parents[1] / "cases"


def test_personal_failure_distillation_validates_and_gets_top_recall_priority(tmp_path: Path) -> None:
    # Copy a minimal valid subset of cases into tmp_path so we never pollute the real repo cases/
    tmp_cases = tmp_path / "cases"
    shutil.copytree(CASES_DIR / "masters" / "growth_momentum", tmp_cases / "growth_momentum")
    shutil.copytree(CASES_DIR / "buffett", tmp_cases / "buffett")
    shutil.copytree(CASES_DIR / "masters" / "duan", tmp_cases / "duan")
    shutil.copytree(CASES_DIR / "masters" / "munger", tmp_cases / "munger")
    shutil.copytree(CASES_DIR / "masters" / "taleb", tmp_cases / "taleb")
    shutil.copytree(CASES_DIR / "masters" / "other_masters", tmp_cases / "other_masters")
    shutil.copytree(CASES_DIR / "masters" / "buffett_extra", tmp_cases / "buffett_extra")
    shutil.copytree(CASES_DIR / "masters" / "lynch", tmp_cases / "lynch")

    rec = DecisionRecord(
        decision_id="dec_20261206_fomo_test",
        created_at=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc),
        asset_urn="cn:equity:002050.SZ",
        action=DecisionAction.BUY,
        game_mode=GameMode.GROWTH_MOMENTUM,
        entry_price=35.0,
        planned_weight=0.16,
        thesis="听研报说机器人执行器放量，追高重仓买入",
        market_priced_in="估值偏高但情绪火热",
        falsification_conditions=["2026Q4 净利同比为负则离场"],
        subjective_prob=0.80,
        stop_loss_pct=-0.15,
        referenced_case_ids=["ashare_2023_2024_innolight_ai_optical"],
        redteam_overridden=True,
        violated_gates=["sizing_cap_gate"],
        override_rationale="怕踏空强行加仓",
    )
    eval_res = {
        "horizon_days": 15,
        "realized_return": -0.18,
        "mfe_return": 0.02,
        "mae_return": -0.21,
        "quadrant": AttributionQuadrant.BAD_LOGIC_BAD_OUTCOME,
        "brier_score": 0.64,
    }

    yaml_path = distill_personal_failure_case(rec, eval_res, notes="情绪追高被套", cases_dir=tmp_cases)
    assert yaml_path is not None and yaml_path.exists()

    # Must strictly pass load_cases() Pydantic + referential integrity validation!
    all_cases = load_cases(tmp_cases)
    idx = CaseGraphIndex(":memory:")
    try:
        idx.rebuild_from_cases(all_cases)
        res = idx.query_with_counterexamples(
            game_mode="growth_momentum",
            tags=["growth_momentum", "personal_mistake"],
            limit=5,
        )
        top_hit = res["hop1_matches"][0]
        assert top_hit["investor"] == "personal_self"
        assert "personal_failure_priority" in top_hit["match_reasons"]
    finally:
        idx.close()


def test_adaptive_ic_decay_weights_damp_decayed_factors() -> None:
    data = generate_offline_three_market_dataset(seed=11)
    ctx = FactorContext(
        symbol="300308.SZ",
        market="CN",
        timeframe="15m",
        bars=data["intraday_bars"]["300308.SZ"],
        benchmark_bars=data["benchmarks_intraday"]["CN"],
        leader_bars=data["benchmarks_intraday"]["US"],
    )
    _, z_df, specs = evaluate_factor_panel(ctx)
    comp_normal = compute_composite_series(z_df, specs, regime="uptrend", game_mode="growth_momentum")
    comp_damped = compute_composite_series(
        z_df,
        specs,
        regime="uptrend",
        game_mode="growth_momentum",
        factor_decay_weights={"residual_momentum": 0.05, "vwap_deviation_slope": 0.05},
    )
    # Heavily damping key bullish/momentum factors must materially alter composite series
    diff = float((comp_normal.dropna() - comp_damped.dropna()).abs().mean())
    assert diff > 0.01
