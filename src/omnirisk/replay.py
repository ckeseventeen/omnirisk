"""Future-information post-hoc replay engine, Brier calibration, and Blind-Case Time-Machine."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from omnirisk.schema import AttributionQuadrant, CaseState, DecisionAction, DecisionRecord


def evaluate_decision_with_future_data(
    decision: DecisionRecord,
    future_ohlc: pd.DataFrame,
    logic_was_sound: bool,
    thesis_outcome_bool: bool | None = None,
) -> dict[str, Any]:
    """Replay a frozen T0 decision against realized future OHLC path.

    Works for BUY, SELL, HOLD, and PASS (counterfactual avoidance tracking).
    """
    if future_ohlc.empty:
        raise ValueError("future_ohlc must contain at least 1 bar after T0.")

    entry = decision.entry_price
    end_close = float(future_ohlc["close"].iloc[-1])
    max_high = float(future_ohlc["high"].max())
    min_low = float(future_ohlc["low"].min())

    raw_return = (end_close / entry) - 1.0
    mfe = (max_high / entry) - 1.0
    mae = (min_low / entry) - 1.0

    stop_hit_intraday = False
    if decision.stop_loss_pct is not None and mae <= decision.stop_loss_pct:
        stop_hit_intraday = True

    # Interpret "good outcome" based on action (for PASS/SELL, avoiding a drop is a win!)
    if decision.action in (DecisionAction.BUY, DecisionAction.HOLD):
        outcome_favorable = raw_return > 0.0 and not stop_hit_intraday
    else:
        outcome_favorable = raw_return <= 0.0

    actual_bool = outcome_favorable if thesis_outcome_bool is None else thesis_outcome_bool
    brier = float((decision.subjective_prob - (1.0 if actual_bool else 0.0)) ** 2)

    if logic_was_sound and actual_bool:
        quadrant = AttributionQuadrant.GOOD_LOGIC_GOOD_OUTCOME
    elif (not logic_was_sound) and actual_bool:
        quadrant = AttributionQuadrant.BAD_LOGIC_GOOD_OUTCOME
    elif logic_was_sound and (not actual_bool):
        quadrant = AttributionQuadrant.GOOD_LOGIC_BAD_OUTCOME
    else:
        quadrant = AttributionQuadrant.BAD_LOGIC_BAD_OUTCOME

    return {
        "decision_id": decision.decision_id,
        "action": decision.action.value,
        "horizon_days": int(len(future_ohlc)),
        "entry_price": entry,
        "end_close": round(end_close, 4),
        "realized_return": round(raw_return, 4),
        "mfe_return": round(mfe, 4),
        "mae_return": round(mae, 4),
        "stop_hit_intraday": stop_hit_intraday,
        "thesis_outcome_bool": actual_bool,
        "logic_was_sound": logic_was_sound,
        "quadrant": quadrant,
        "brier_score": round(brier, 4),
    }


def compute_calibration_summary(reviews: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate personal Brier Score, 2x2 quadrant counts, and red-team override penalty."""
    if not reviews:
        return {"n_reviews": 0}

    briers = [float(r["brier_score"]) for r in reviews]
    quad_counts: dict[str, int] = {}
    for r in reviews:
        q = str(r["quadrant"])
        quad_counts[q] = quad_counts.get(q, 0) + 1

    overridden = [r for r in reviews if int(r.get("redteam_overridden", 0)) == 1]
    followed = [r for r in reviews if int(r.get("redteam_overridden", 0)) == 0]
    pass_reviews = [r for r in reviews if str(r.get("action")) == DecisionAction.PASS.value]

    return {
        "n_reviews": len(reviews),
        "mean_brier_score": round(float(np.mean(briers)), 4),
        "quadrant_counts": quad_counts,
        "redteam_overridden_win_rate": round(
            float(np.mean([int(r["thesis_outcome_bool"]) for r in overridden])), 4
        )
        if overridden
        else None,
        "redteam_followed_win_rate": round(
            float(np.mean([int(r["thesis_outcome_bool"]) for r in followed])), 4
        )
        if followed
        else None,
        "pass_decisions_count": len(pass_reviews),
        "pass_avoided_drawdown_count": sum(
            1 for r in pass_reviews if float(r["realized_return"]) < 0.0
        ),
    }


def build_blind_t0_dossier(case: CaseState) -> dict[str, Any]:
    """Slice a historical master case at T0, hiding identity and future outcome for blind training."""
    return {
        "case_id_token": case.case_id,
        "t0_scenario_prompt": case.blind_prompt_hint,
        "market": case.asset.market.value,
        "industry_stage": case.state_at_entry.industry_penetration.stage,
        "industry_note": case.state_at_entry.industry_penetration.note,
        "macro_regime_status": case.state_at_entry.macro_regime.status,
        "macro_context": case.state_at_entry.macro_regime.summary,
        "forced_sellers": case.state_at_entry.forced_sellers,
        "market_priced_in": case.consensus_vs_variant.market_priced_in,
        "t0_micro_facts": {
            k: {
                "value": v.value,
                "unit": v.unit,
                "tier": v.tier.value,
                "alternatives": v.alternatives,
            }
            for k, v in case.state_at_entry.micro_facts.items()
        },
        "capital_constraint": case.meta.capital_constraint,
    }


def reveal_blind_case(case: CaseState) -> dict[str, Any]:
    """Reveal the real future outcome, payoff structure, failure taxonomy, and reusable checks."""
    return {
        "case_id": case.case_id,
        "title": case.title,
        "investor": case.investor,
        "asset": case.asset.model_dump(),
        "outcome_class": case.meta.outcome_class.value,
        "non_consensus_thesis": case.consensus_vs_variant.non_consensus_thesis,
        "ground_truth_check": case.consensus_vs_variant.ground_truth_check,
        "payoff_structure": case.payoff_structure.model_dump(),
        "outcome_and_failure": case.outcome_and_failure.model_dump(),
        "reusable_checks": [c.model_dump() for c in case.reusable_checks],
        "relations": [r.model_dump() for r in case.relations],
        "unverified_notes": case.unverified_notes,
    }
