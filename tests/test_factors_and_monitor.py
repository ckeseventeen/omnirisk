"""Tests for Route C: 14 causal orthogonal factors (<1e-12 truncation invariance), DuckDB Feature Store, Meta-Labeling, Live IC & MCP."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from omnirisk.factors import (
    FactorContext,
    compute_factor_orthogonality_diagnostics,
    evaluate_factor_panel,
    list_factors,
)
from omnirisk.feeds.base import generate_offline_three_market_dataset
from omnirisk.mcp_server import (
    evaluate_factor_panel_from_ohlc,
    get_factor_ic_telemetry,
    run_watchlist_monitor_scan,
)
from omnirisk.monitor.notifier import sign_dingtalk_webhook_url
from omnirisk.monitor.runner import run_scan_once
from omnirisk.monitor.synthesis import synthesize_signal_packet
from omnirisk.monitor.telemetry import compute_factor_ic_report, settle_pending_signals
from omnirisk.store.feature_store import DuckDBFeatureStore


def test_all_14_registered_factors_strictly_causal_under_1e_12() -> None:
    """Every single registered factor (raw AND MAD z-score) MUST be strictly prefix-truncation invariant (<1e-12)."""
    all_specs = list_factors()
    assert len(all_specs) == 14

    data = generate_offline_three_market_dataset(seed=23)
    cut = 165

    # Test across all 3 markets (Crypto covers funding_oi_crowding + taker CVD + DVOL; CN covers etf_premium_crowding)
    test_cases = [
        ("BTCUSDT", "CRYPTO", data["intraday_bars"]["BTCUSDT"], data["benchmarks_intraday"]["CRYPTO"], data["benchmarks_intraday"]["US"], data["derivatives"]["BTCUSDT"]),
        ("510300.SH", "CN", data["intraday_bars"]["510300.SH"], data["benchmarks_intraday"]["CN"], data["benchmarks_intraday"]["US"], data["derivatives"]["510300.SH"]),
        ("NVDA", "US", data["intraday_bars"]["NVDA"], data["benchmarks_intraday"]["US"], data["benchmarks_intraday"]["CRYPTO"], None),
    ]

    verified_factors: set[str] = set()
    for sym, mkt, bars, bench, leader, deriv in test_cases:
        ctx_full = FactorContext(
            symbol=sym, market=mkt, timeframe="15m",
            bars=bars, benchmark_bars=bench, leader_bars=leader, derivatives=deriv,
        )
        ctx_trunc = FactorContext(
            symbol=sym, market=mkt, timeframe="15m",
            bars=bars.iloc[:cut],
            benchmark_bars=bench.iloc[:cut],
            leader_bars=leader.iloc[:cut],
            derivatives=deriv.iloc[:cut] if deriv is not None else None,
        )
        raw_full, z_full, specs = evaluate_factor_panel(ctx_full)
        raw_trunc, z_trunc, _ = evaluate_factor_panel(ctx_trunc)

        for spec in specs:
            verified_factors.add(spec.name)
            for label, df_f, df_t in [("raw", raw_full, raw_trunc), ("z", z_full, z_trunc)]:
                s_f = df_f[spec.name].iloc[:cut]
                s_t = df_t[spec.name]
                # Exact NaN mask match
                assert (s_f.isna() == s_t.isna()).all(), f"{sym} {spec.name} ({label}) NaN mask mismatch on truncation"
                valid = s_f.notna()
                if valid.any():
                    max_diff = float((s_f[valid] - s_t[valid]).abs().max())
                    assert max_diff < 1e-12, f"LOOKAHEAD LEAK in {spec.name} ({label}) on {sym}: diff={max_diff}"

    assert verified_factors == {s.name for s in all_specs}


def test_factor_orthogonality_and_duckdb_feature_store_dedup(tmp_path: Path) -> None:
    data = generate_offline_three_market_dataset(seed=7)
    bars = data["intraday_bars"]["BTCUSDT"]
    ctx = FactorContext(
        symbol="BTCUSDT",
        market="CRYPTO",
        timeframe="15m",
        bars=bars,
        benchmark_bars=data["benchmarks_intraday"]["CRYPTO"],
        leader_bars=data["benchmarks_intraday"]["US"],
        derivatives=data["derivatives"]["BTCUSDT"],
    )
    _, z_df, _ = evaluate_factor_panel(ctx)
    ortho = compute_factor_orthogonality_diagnostics(z_df)
    assert ortho["n_active_factors"] >= 10
    assert ortho["effective_independent_factors"] >= 4.0

    # DuckDB persistence & cooldown dedup state machine
    db_file = tmp_path / "features.duckdb"
    store = DuckDBFeatureStore(db_file)
    try:
        n1 = store.upsert_bars("BTCUSDT", "CRYPTO", "15m", bars)
        n2 = store.upsert_bars("BTCUSDT", "CRYPTO", "15m", bars)  # idempotent
        assert n1 == len(bars) and n2 == len(bars)
        loaded = store.load_bars("BTCUSDT", "CRYPTO", "15m")
        assert len(loaded) == len(bars)
        assert abs(float(loaded["close"].iloc[-1]) - float(bars["close"].iloc[-1])) < 1e-9

        t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
        assert store.should_emit_alert("BTCUSDT:CRYPTO:15m", "LONG_BIAS", 1.6, cooldown_minutes=60, now=t0) is True
        # Same direction within cooldown -> suppressed
        assert store.should_emit_alert("BTCUSDT:CRYPTO:15m", "LONG_BIAS", 1.7, cooldown_minutes=60, now=t0 + timedelta(minutes=20)) is False
        # Direction flip -> immediately allowed
        assert store.should_emit_alert("BTCUSDT:CRYPTO:15m", "RISK_OFF_OR_SHORT", -1.6, cooldown_minutes=60, now=t0 + timedelta(minutes=25)) is True
        # After cooldown -> allowed again
        assert store.should_emit_alert("BTCUSDT:CRYPTO:15m", "RISK_OFF_OR_SHORT", -1.8, cooldown_minutes=60, now=t0 + timedelta(minutes=90)) is True
    finally:
        store.close()


def test_offline_scan_once_and_live_ic_settlement_pipeline(tmp_path: Path) -> None:
    db_file = tmp_path / "scan_test.duckdb"
    res = run_scan_once(
        offline_demo=True,
        send_notifications=False,
        db_path_override=db_file,
        seed=17,
    )
    assert res["scanned_count"] == 7
    assert Path(res["db_path"]).exists()

    # Now replay historical rolling signals across bars into DuckDB to verify Live Factor IC & Decay telemetry
    data = generate_offline_three_market_dataset(seed=31)
    bars = data["intraday_bars"]["300308.SZ"]
    bench = data["benchmarks_intraday"]["CN"]
    leader = data["benchmarks_intraday"]["US"]

    store = DuckDBFeatureStore(db_file)
    try:
        store.upsert_bars("300308.SZ", "CN", "15m", bars)
        store.upsert_bars("510300.SH", "CN", "15m", bench)
        # Emit 25 historical signals at spaced timestamps so horizon=5 bars are all realized
        for idx_end in range(80, 210, 5):
            sub_ctx = FactorContext(
                symbol="300308.SZ",
                market="CN",
                timeframe="15m",
                bars=bars.iloc[:idx_end],
                benchmark_bars=bench.iloc[:idx_end],
                leader_bars=leader.iloc[:idx_end],
            )
            pkt = synthesize_signal_packet(sub_ctx, game_mode="growth_momentum")
            store.log_signal(pkt)

        settle = settle_pending_signals(store, horizons=(1, 5))
        assert settle["newly_settled"] >= 40

        ic_rep = compute_factor_ic_report(store, horizon_bars=5, min_samples=10)
        assert ic_rep["n_settled_signals"] >= 20
        assert ic_rep["meta_brier_score"] is not None
        assert 0.0 <= ic_rep["meta_brier_score"] <= 1.0
        assert len(ic_rep["factors"]) >= 10
        assert all(f["status"] in ("HEALTHY", "WATCH", "DECAYED", "WARMING_UP") for f in ic_rep["factors"])
    finally:
        store.close()

    # Verify new MCP tools end-to-end
    bar_dicts = [
        {
            "date": ts.isoformat(),
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
            "volume": float(r["volume"]),
        }
        for ts, r in bars.iterrows()
    ]
    bench_dicts = [
        {
            "date": ts.isoformat(),
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
            "volume": float(r["volume"]),
        }
        for ts, r in bench.iterrows()
    ]
    mcp_pkt = json.loads(
        evaluate_factor_panel_from_ohlc(
            symbol="300308.SZ",
            market="CN",
            bars=bar_dicts,
            game_mode="growth_momentum",
            timeframe="15m",
            benchmark_bars=bench_dicts,
        )
    )
    assert mcp_pkt["symbol"] == "300308.SZ"
    assert mcp_pkt["orthogonality"]["n_active_factors"] >= 10
    assert 0.0 < mcp_pkt["meta_prob"] < 1.0

    mcp_ic = json.loads(get_factor_ic_telemetry(horizon_bars=5, min_samples=10, feature_db_path=str(db_file)))
    assert mcp_ic["ic_report"]["n_settled_signals"] >= 20


def test_dingtalk_hmac_signature_url_and_mcp_watchlist_scan(tmp_path: Path) -> None:
    base = "https://oapi.dingtalk.com/robot/send?access_token=test_tok"
    signed = sign_dingtalk_webhook_url(base, "SEC_demo_secret", timestamp_ms=1700000000000)
    assert "access_token=test_tok&timestamp=1700000000000&sign=" in signed
    assert len(signed.split("sign=")[1]) > 20

    scan_json = json.loads(
        run_watchlist_monitor_scan(
            offline_demo=True,
            send_notifications=False,
            feature_db_path=str(tmp_path / "mcp_scan.duckdb"),
        )
    )
    assert scan_json["scanned_count"] == 7
    assert len(scan_json["radar"]) == 7
    assert "composite_score" in scan_json["radar"][0]
