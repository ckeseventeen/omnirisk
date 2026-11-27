"""Tests for immutable T0 decision ledger, future-info replay (MFE/MAE/Brier), and blind dossiers."""

from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from omnirisk.graph import load_cases
from omnirisk.ledger import DecisionLedger
from omnirisk.replay import (
    build_blind_t0_dossier,
    compute_calibration_summary,
    evaluate_decision_with_future_data,
)
from omnirisk.schema import AttributionQuadrant, DecisionAction, DecisionRecord

CASES_DIR = Path(__file__).resolve().parents[1] / "cases"


def test_immutable_ledger_and_intraday_wick_stop_replay() -> None:
    ledger = DecisionLedger(":memory:")
    try:
        rec = DecisionRecord(
            decision_id="dec_20261126_btc_01",
            created_at=datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc),
            asset_urn="crypto:perp:BTCUSDT",
            action=DecisionAction.BUY,
            entry_price=100.0,
            planned_weight=0.10,
            thesis="Test thesis",
            market_priced_in="High funding optimism",
            falsification_conditions=["Funding > 0.05% for 7d"],
            subjective_prob=0.80,
            stop_loss_pct=-0.20,
            referenced_case_ids=["buffett_2011_ibm"],
            redteam_warnings=["PSI RED"],
            redteam_overridden=True,
        )
        ledger.commit_decision(rec)
        # Immutability: duplicate decision_id must fail
        with pytest.raises(Exception):
            ledger.commit_decision(rec)

        # Future path finishes UP +10%, BUT wicks down to 78.0 (-22%) mid-way -> stop WAS hit!
        future = pd.DataFrame(
            {
                "open": [100.0, 92.0, 84.0, 105.0],
                "high": [103.0, 95.0, 90.0, 115.0],
                "low": [95.0, 78.0, 82.0, 102.0],
                "close": [96.0, 85.0, 89.0, 110.0],
            }
        )
        ev = evaluate_decision_with_future_data(rec, future, logic_was_sound=True)
        assert ev["stop_hit_intraday"] is True
        assert ev["mae_return"] == pytest.approx(-0.22, abs=1e-4)
        assert ev["mfe_return"] == pytest.approx(0.15, abs=1e-4)
        assert ev["thesis_outcome_bool"] is False
        assert ev["quadrant"] == AttributionQuadrant.GOOD_LOGIC_BAD_OUTCOME
        assert ev["brier_score"] == pytest.approx(0.64, abs=1e-4)

        ledger.record_review(
            decision_id=rec.decision_id,
            horizon_days=ev["horizon_days"],
            realized_return=ev["realized_return"],
            mfe_return=ev["mfe_return"],
            mae_return=ev["mae_return"],
            stop_hit_intraday=ev["stop_hit_intraday"],
            thesis_outcome_bool=ev["thesis_outcome_bool"],
            logic_was_sound=ev["logic_was_sound"],
            quadrant=ev["quadrant"],
            brier_score=ev["brier_score"],
        )

        # Also commit a PASS decision that avoided a -15% drop
        pass_rec = DecisionRecord(
            decision_id="dec_20261126_pass_02",
            created_at=datetime(2026, 11, 26, 13, 0, tzinfo=timezone.utc),
            asset_urn="us:equity:NVDA",
            action=DecisionAction.PASS,
            entry_price=100.0,
            planned_weight=0.0,
            thesis="Too much front-running priced in",
            market_priced_in="Perfection",
            falsification_conditions=["Guidance beat > 30%"],
            subjective_prob=0.70,
            redteam_overridden=False,
        )
        ledger.commit_decision(pass_rec)
        drop_future = pd.DataFrame({"open": [99.0], "high": [100.0], "low": [82.0], "close": [85.0]})
        ev2 = evaluate_decision_with_future_data(pass_rec, drop_future, logic_was_sound=True)
        assert ev2["thesis_outcome_bool"] is True
        assert ev2["quadrant"] == AttributionQuadrant.GOOD_LOGIC_GOOD_OUTCOME
        ledger.record_review(
            decision_id=pass_rec.decision_id,
            horizon_days=ev2["horizon_days"],
            realized_return=ev2["realized_return"],
            mfe_return=ev2["mfe_return"],
            mae_return=ev2["mae_return"],
            stop_hit_intraday=ev2["stop_hit_intraday"],
            thesis_outcome_bool=ev2["thesis_outcome_bool"],
            logic_was_sound=ev2["logic_was_sound"],
            quadrant=ev2["quadrant"],
            brier_score=ev2["brier_score"],
        )

        summary = compute_calibration_summary(ledger.list_reviews())
        assert summary["n_reviews"] == 2
        assert summary["redteam_overridden_win_rate"] == 0.0
        assert summary["redteam_followed_win_rate"] == 1.0
        assert summary["pass_avoided_drawdown_count"] == 1
    finally:
        ledger.close()


def test_blind_dossier_hides_future_outcome() -> None:
    cases = {c.case_id: c for c in load_cases(CASES_DIR)}
    dossier = build_blind_t0_dossier(cases["buffett_2011_ibm"])
    assert "outcome_and_failure" not in dossier
    assert "return_summary" not in dossier
    assert "title" not in dossier
    assert "IBM" not in dossier["t0_scenario_prompt"]
