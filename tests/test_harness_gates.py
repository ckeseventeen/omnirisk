"""Tests for Harness Phase 1: Context Compiler, all 7 Hard Policy Gates, Accountable Override & 3-step MCP state machine."""

from __future__ import annotations

import json
from pathlib import Path

from omnirisk.feeds.base import generate_offline_three_market_dataset
from omnirisk.harness.policy_gate import DecisionDraft, EvidenceItem, evaluate_policy_gates, load_policy_config
from omnirisk.harness.workflow import HarnessSessionStore
from omnirisk.ledger import DecisionLedger
from omnirisk.mcp_server import harness_commit_session, harness_start_audit, harness_submit_proposal
from omnirisk.schema import DecisionAction, EvidenceTier, GameMode


def _base_context(equal_risk_cap: float = 0.10, psi_light: str = "GREEN", total_active: float = 0.20) -> dict:
    return {
        "left_brain": {
            "regime": "uptrend",
            "psi_light": psi_light,
            "equal_risk_cap": equal_risk_cap,
            "p10_return": -0.20,
        },
        "factor_signal": {"factor_z_scores": {"stress_corr_jump": 0.3}},
        "portfolio_exposure": {"total_active_weight": total_active, "current_symbol_weight": 0.0},
        "event_flags": [{"event": "FOMC", "warning": "距 FOMC 仅剩 2 天"}],
    }


def _good_draft(**overrides) -> DecisionDraft:
    base = dict(
        symbol="002050.SZ",
        asset_urn="cn:equity:002050.SZ",
        market="CN",
        action=DecisionAction.BUY,
        game_mode=GameMode.GROWTH_MOMENTUM,
        entry_price=34.5,
        planned_weight=0.08,
        thesis="近两季业绩拐点跟踪，轻仓博弈主业修复与执行器订单兑现",
        market_priced_in="市场担忧 Q3 归母净利同比下滑与估值偏贵",
        falsification_conditions=[
            "若 2026Q4 与 2027Q1 归母净利同比连续为负且毛利率跌破 28% 则证伪离场",
            "若 20 个交易日内收盘价跌破 24.42 元且连续 3 日无法收回则触发止损复核",
        ],
        subjective_prob=0.65,
        stop_loss_pct=-0.15,
        evidence_claims=[
            EvidenceItem(statement="2026Q3 营收 83.74 亿元（+7.82%）", tier=EvidenceTier.PRIMARY, source="三季报")
        ],
        referenced_case_ids=["ashare_2023_2024_innolight_ai_optical", "ashare_2023_hongbo_ai_theme_fade"],
    )
    base.update(overrides)
    return DecisionDraft(**base)


def test_policy_gates_pass_block_and_accountable_override() -> None:
    pol = load_policy_config()
    ctx = _base_context(equal_risk_cap=0.10, psi_light="GREEN")

    # 1. Clean draft passes all hard gates (only SOFT_WARN for FOMC event window)
    v_ok = evaluate_policy_gates(_good_draft(), ctx, pol)
    assert v_ok.status == "WARN"
    assert v_ok.hard_blocks == []
    assert any("event_window_gate" in w for w in v_ok.warnings)

    # 2. Oversized + vague falsification + unverified-only evidence -> HARD_BLOCK
    bad_draft = _good_draft(
        planned_weight=0.18,
        falsification_conditions=["基本面变差"],
        evidence_claims=[EvidenceItem(statement="网传机器人大单", tier=EvidenceTier.UNVERIFIED)],
    )
    v_bad = evaluate_policy_gates(bad_draft, ctx, pol)
    assert v_bad.status == "BLOCKED"
    assert "sizing_cap_gate" in v_bad.hard_blocks
    assert "falsification_rigor_gate" in v_bad.hard_blocks
    assert "provenance_tier_gate" in v_bad.hard_blocks

    # 3. PSI RED light halves allowed cap from 10% to 5% -> 8% gets BLOCKED
    v_psi = evaluate_policy_gates(_good_draft(planned_weight=0.08), _base_context(equal_risk_cap=0.10, psi_light="RED"), pol)
    assert v_psi.status == "BLOCKED"
    assert v_psi.effective_weight_cap == 0.05
    assert "psi_stress_damper_gate" in v_psi.hard_blocks

    # 4. Explicit override with rationale turns BLOCKED into OVERRIDDEN
    v_ovr = evaluate_policy_gates(
        _good_draft(
            planned_weight=0.08,
            override_ack=True,
            override_rationale="已核实基本面拐点，愿意承担 PSI 红灯波动并分两批介入",
        ),
        _base_context(equal_risk_cap=0.10, psi_light="RED"),
        pol,
    )
    assert v_ovr.status == "OVERRIDDEN"
    assert v_ovr.override_applied is True

    # 5. Prohibited unlicensed advisory language can NEVER be overridden
    v_comp = evaluate_policy_gates(
        _good_draft(
            thesis="强烈推荐买入，目标价 60 元稳赚",
            override_ack=True,
            override_rationale="我坚持要覆盖合规条款",
        ),
        ctx,
        pol,
    )
    assert v_comp.status == "BLOCKED"
    assert "compliance_text_gate" in v_comp.hard_blocks


def test_mcp_three_step_harness_state_machine_and_audit_log(tmp_path: Path) -> None:
    data = generate_offline_three_market_dataset(seed=7)
    bars_df = data["daily_bars"]["002050.SZ"]
    bar_dicts = [
        {"date": ts.strftime("%Y-%m-%d"), "open": float(r["open"]), "high": float(r["high"]), "low": float(r["low"]), "close": float(r["close"]), "volume": float(r["volume"])}
        for ts, r in bars_df.iterrows()
    ]

    h_db = str(tmp_path / "harness.db")
    l_db = str(tmp_path / "ledger.db")
    f_db = str(tmp_path / "features.duckdb")

    # Stage 1->2: Start audit & compile DecisionContext
    started = json.loads(
        harness_start_audit(
            symbol="002050.SZ",
            market="CN",
            game_mode="growth_momentum",
            bars=bar_dicts,
            harness_db_path=h_db,
            ledger_db_path=l_db,
            feature_db_path=f_db,
        )
    )
    sid = started["session_id"]
    assert started["stage"] == "CONTEXT_COMPILED"
    assert "briefing_markdown" in started["context"]
    assert started["context"]["left_brain"]["equal_risk_cap"] > 0

    # Stage 3->4: Submit oversized proposal -> BLOCKED
    blocked = json.loads(
        harness_submit_proposal(
            session_id=sid,
            symbol="002050.SZ",
            asset_urn="cn:equity:002050.SZ",
            market="CN",
            action="BUY",
            game_mode="growth_momentum",
            entry_price=34.5,
            planned_weight=0.35,  # violates single-asset 20% and equal-risk cap
            thesis="业绩拐点跟踪",
            market_priced_in="市场担忧估值",
            falsification_conditions=["2026Q4 净利同比 < 0 则证伪", "收盘跌破 24.42 元且 3 日不收回"],
            subjective_prob=0.65,
            evidence_claims=[{"statement": "三季报营收 83.74 亿", "tier": "primary"}],
            harness_db_path=h_db,
        )
    )
    assert blocked["can_commit"] is False
    assert blocked["verdict"]["status"] == "BLOCKED"

    # Attempting to commit while BLOCKED without override_ack must fail cleanly
    refused = json.loads(harness_commit_session(session_id=sid, harness_db_path=h_db, ledger_db_path=l_db))
    assert refused["status"] == "BLOCKED"

    # Re-submit properly sized proposal -> PASS/WARN -> commit succeeds
    eff_cap = blocked["verdict"]["effective_weight_cap"]
    safe_w = round(max(0.01, eff_cap * 0.8), 4)
    passed = json.loads(
        harness_submit_proposal(
            session_id=sid,
            symbol="002050.SZ",
            asset_urn="cn:equity:002050.SZ",
            market="CN",
            action="BUY",
            game_mode="growth_momentum",
            entry_price=34.5,
            planned_weight=safe_w,
            thesis="业绩拐点轻仓跟踪",
            market_priced_in="市场担忧估值",
            falsification_conditions=["2026Q4 净利同比 < 0 则证伪", "收盘跌破 24.42 元且 3 日不收回"],
            subjective_prob=0.65,
            evidence_claims=[{"statement": "三季报营收 83.74 亿", "tier": "primary"}],
            referenced_case_ids=["ashare_2023_2024_innolight_ai_optical"],
            harness_db_path=h_db,
        )
    )
    assert passed["can_commit"] is True

    committed = json.loads(
        harness_commit_session(
            session_id=sid,
            decision_id="dec_harness_e2e_01",
            harness_db_path=h_db,
            ledger_db_path=l_db,
        )
    )
    assert committed["status"] == "committed"
    assert Path(committed["markdown_export"]).exists()

    # Verify audit log recorded both blocked & approved attempts
    hs = HarnessSessionStore(h_db)
    try:
        audits = hs.list_gate_audits()
        assert len(audits) >= 2
    finally:
        hs.close()

    ld = DecisionLedger(l_db)
    try:
        rec = ld.get_decision("dec_harness_e2e_01")
        assert rec is not None and rec.planned_weight == safe_w
    finally:
        ld.close()
