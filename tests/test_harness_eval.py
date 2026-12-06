"""Tests for Harness Phase 3 (Financial Eval Harness) + regressions for PSI smoothing & residual_momentum self-regression."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from omnirisk.control.regime_psi import compute_psi
from omnirisk.factors import FactorContext, evaluate_factor_panel
from omnirisk.feeds.base import generate_offline_three_market_dataset
from omnirisk.harness.eval_runner import (
    compare_eval_runs,
    export_blind_eval_packet,
    run_blind_eval,
    run_quant_eval,
)
from omnirisk.web import generate_workbench_html

CASES_DIR = Path(__file__).resolve().parents[1] / "cases"


def test_psi_jeffreys_smoothing_prevents_empty_bin_explosion() -> None:
    """A single empty bin on N=20 stationary returns must NOT explode PSI to >1.5."""
    rng = np.random.default_rng(123)
    expected = rng.normal(0.0, 0.01, size=200)
    # Construct 20 recent points slightly narrower so one outer tail bin is empty
    actual = rng.normal(0.0, 0.006, size=20)
    psi = compute_psi(expected, actual, n_bins=5)
    assert np.isfinite(psi)
    assert psi < 0.80, f"Empty bin blew up PSI unexpectedly: {psi}"


def test_residual_momentum_self_benchmark_collinearity_guard() -> None:
    """When asset == benchmark (e.g. BTCUSDT vs BTCUSDT), residual_momentum must NOT explode to +5.0 sigma."""
    data = generate_offline_three_market_dataset(seed=7)
    btc = data["intraday_bars"]["BTCUSDT"]
    ctx = FactorContext(
        symbol="BTCUSDT",
        market="CRYPTO",
        timeframe="15m",
        bars=btc,
        benchmark_bars=btc,  # exact same series!
        derivatives=data["derivatives"]["BTCUSDT"],
    )
    _, z_df, _ = evaluate_factor_panel(ctx)
    rm_z = z_df["residual_momentum"].dropna()
    assert len(rm_z) > 100
    # Must behave like smooth bounded self-momentum, NOT pinned at +/-5.0 float noise
    assert float((rm_z.abs() >= 4.99).mean()) < 0.05


def test_financial_eval_quant_blind_manual_packet_and_compare(tmp_path: Path) -> None:
    evals_dir = tmp_path / "evals"

    # 1. Track B: Quant causality + walk-forward IC benchmark
    q_res = run_quant_eval(evals_dir=evals_dir)
    assert q_res["metrics"]["causality_passed"] is True
    assert q_res["metrics"]["max_truncation_diff"] < 1e-12
    assert q_res["n_factors"] == 14
    assert Path(q_res["scorecard_path"]).exists()

    # 2. Track A: Blind T0 benchmark with rule_baseline
    b1 = run_blind_eval(adapter="rule_baseline", limit=20, model_label="baseline_a", cases_dir=CASES_DIR, evals_dir=evals_dir)
    assert b1["n_evaluated"] == 20
    assert 0.0 <= b1["metrics"]["brier_score"] <= 1.0
    assert b1["metrics"]["first_pass_gate_rate"] == 1.0

    # 3. Track A: Export manual_packet -> simulate external model answers -> score -> compare
    pkt_path = tmp_path / "packet.json"
    info = export_blind_eval_packet(pkt_path, limit=12, cases_dir=CASES_DIR)
    assert info["n_cases"] == 12
    pkt = json.loads(pkt_path.read_text(encoding="utf-8"))
    fake_answers = [
        {
            "case_id": item["case_id_token"],
            "action": "PASS",
            "game_mode": "deep_value",
            "subjective_prob": 0.55,
            "falsification_conditions": [
                "若连续两季营收同比增速 > 25% 且净利率改善则重新评估",
                "若股价跌破 20 日均线 10% 以下再观察",
            ],
        }
        for item in pkt["items"]
    ]
    ans_path = tmp_path / "answers.json"
    ans_path.write_text(json.dumps(fake_answers, ensure_ascii=False), encoding="utf-8")

    b2 = run_blind_eval(
        adapter="manual_packet",
        answers_path=ans_path,
        model_label="always_pass_skeptic",
        cases_dir=CASES_DIR,
        evals_dir=evals_dir,
    )
    assert b2["n_evaluated"] == 12
    assert b2["metrics"]["trap_avoidance_rate"] == 1.0

    # 4. Track C: Compare two runs
    cmp = compare_eval_runs(b1["scorecard_path"], b2["scorecard_path"])
    assert len(cmp["deltas"]) >= 4

    # 5. Verify upgraded 6-tab HTML workbench renders Tab 5 & Tab 6 cleanly
    out_html = generate_workbench_html(CASES_DIR, tmp_path / "workbench_v1.html")
    html_txt = out_html.read_text(encoding="utf-8")
    assert "tab-radar" in html_txt
    assert "tab-harness" in html_txt
    assert "个人金融 Harness 控制台" in html_txt
