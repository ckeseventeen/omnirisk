"""Live Factor IC, ICIR, Net Expectancy & Decay Telemetry engine backed by DuckDBFeatureStore."""

from __future__ import annotations

import json
from typing import Any

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from omnirisk.control.market_rules import MARKET_RULES
from omnirisk.factors.registry import list_factors
from omnirisk.store.feature_store import DuckDBFeatureStore


def settle_pending_signals(
    store: DuckDBFeatureStore,
    horizons: tuple[int, ...] = (1, 5, 20),
    benchmark_symbols: dict[str, str] | None = None,
) -> dict[str, int]:
    """Match logged signals against subsequent bars in DuckDB and record realized return, MFE/MAE & excess return."""
    signals = store.list_signals(limit=1000)
    if signals.empty:
        return {"checked_signals": 0, "newly_settled": 0}

    bench_map = benchmark_symbols or {"CN": "510300.SH", "US": "QQQ", "CRYPTO": "BTCUSDT"}
    newly_settled = 0

    for _, sig in signals.iterrows():
        sig_id = str(sig["signal_id"])
        sym = str(sig["symbol"])
        mkt = str(sig["market"]).upper()
        tf = str(sig["timeframe"])
        sig_ts = pd.to_datetime(sig["ts"])
        entry_close = float(sig["entry_close"])
        direction = str(sig["direction"])
        sign = -1.0 if direction == "RISK_OFF_OR_SHORT" else 1.0

        bars = store.load_bars(sym, mkt, tf)
        if bars.empty:
            continue
        future = bars.loc[bars.index > sig_ts]
        if future.empty:
            continue

        rule = MARKET_RULES.get(mkt, MARKET_RULES["US"])
        rt_cost = 2.0 * (rule.commission_bps + rule.slippage_bps) / 10_000.0

        bench_sym = bench_map.get(mkt)
        bench_bars = store.load_bars(bench_sym, mkt, tf) if bench_sym else pd.DataFrame()

        for h in horizons:
            if len(future) < h:
                continue
            existing = store.conn.execute(
                "SELECT 1 FROM signal_outcomes WHERE signal_id = ? AND horizon_bars = ?",
                [sig_id, int(h)],
            ).fetchone()
            if existing is not None:
                continue

            window = future.iloc[:h]
            exit_ts = window.index[-1]
            exit_close = float(window["close"].iloc[-1])
            raw_ret = (exit_close / entry_close) - 1.0
            dir_net = sign * raw_ret - rt_cost
            mfe = (float(window["high"].max()) / entry_close) - 1.0
            mae = (float(window["low"].min()) / entry_close) - 1.0

            bench_ret: float | None = None
            excess_ret: float | None = None
            if not bench_bars.empty:
                b_entry_slice = bench_bars.loc[bench_bars.index <= sig_ts]
                b_exit_slice = bench_bars.loc[bench_bars.index <= exit_ts]
                if not b_entry_slice.empty and not b_exit_slice.empty:
                    b0 = float(b_entry_slice["close"].iloc[-1])
                    b1 = float(b_exit_slice["close"].iloc[-1])
                    if b0 > 0:
                        bench_ret = (b1 / b0) - 1.0
                        excess_ret = raw_ret - bench_ret

            store.save_signal_outcome(
                signal_id=sig_id,
                horizon_bars=h,
                exit_ts=exit_ts,
                realized_return=raw_ret,
                net_return=dir_net,
                mfe_return=mfe,
                mae_return=mae,
                benchmark_return=bench_ret,
                excess_return=excess_ret,
            )
            newly_settled += 1

    return {"checked_signals": int(len(signals)), "newly_settled": newly_settled}


def compute_factor_ic_report(
    store: DuckDBFeatureStore,
    horizon_bars: int = 5,
    min_samples: int = 10,
) -> dict[str, Any]:
    """Compute per-factor Spearman Rank IC, ICIR, hit-rate, decay status, and Meta-Labeling Brier Score."""
    df = store.load_settled_signals(horizon_bars=horizon_bars)
    if df.empty:
        return {
            "horizon_bars": horizon_bars,
            "n_settled_signals": 0,
            "meta_brier_score": None,
            "composite_rank_ic": None,
            "factors": [],
            "message": "暂无已结算的未来信号样本；持续运行 scan-once / watch 积累后续 K 线后会自动回填 IC。",
        }

    # Meta-labeling Brier calibration score
    actual_win = (df["net_return"].astype(float) > 0.0).astype(float)
    meta_prob = df["meta_prob"].astype(float)
    brier = float(np.mean((meta_prob - actual_win) ** 2))

    # Composite Rank IC against realized return (or excess return if available)
    target_ret = df["excess_return"].where(df["excess_return"].notna(), df["realized_return"]).astype(float)
    comp_ic = None
    if len(df) >= 5 and df["composite_score"].nunique() > 1 and target_ret.nunique() > 1:
        ic_val, _ = spearmanr(df["composite_score"].astype(float), target_ret)
        if np.isfinite(ic_val):
            comp_ic = round(float(ic_val), 4)

    # Expand per-factor z-scores across settled signals
    factor_records: dict[str, list[tuple[float, float]]] = {}
    for _, row in df.iterrows():
        try:
            fmap = json.loads(str(row["factors_json"]))
        except Exception:
            continue
        r_val = float(row["excess_return"]) if pd.notna(row["excess_return"]) else float(row["realized_return"])
        for fname, zval in fmap.items():
            if zval is not None and np.isfinite(float(zval)):
                factor_records.setdefault(fname, []).append((float(zval), r_val))

    spec_map = {s.name: s for s in list_factors()}
    factor_reports: list[dict[str, Any]] = []
    for fname, pairs in sorted(factor_records.items()):
        spec = spec_map.get(fname)
        direction = spec.directionality if spec else 1
        n = len(pairs)
        xs = np.array([p[0] for p in pairs], dtype=float)
        ys = np.array([p[1] for p in pairs], dtype=float)

        if n < min_samples or np.std(xs) < 1e-10 or np.std(ys) < 1e-10:
            factor_reports.append(
                {
                    "factor_name": fname,
                    "category": spec.category if spec else "custom",
                    "n_samples": n,
                    "rank_ic": None,
                    "effective_ic": None,
                    "icir": None,
                    "hit_rate": None,
                    "status": "WARMING_UP",
                }
            )
            continue

        raw_ic, _ = spearmanr(xs, ys)
        eff_ic = float(raw_ic * (direction if direction != 0 else 1))

        # Split chronologically into 4 chunks for ICIR & recent-decay check
        chunks = np.array_split(np.arange(n), min(4, max(2, n // 5)))
        chunk_ics: list[float] = []
        for idx_arr in chunks:
            if len(idx_arr) >= 4 and np.std(xs[idx_arr]) > 1e-10 and np.std(ys[idx_arr]) > 1e-10:
                c_ic, _ = spearmanr(xs[idx_arr], ys[idx_arr])
                if np.isfinite(c_ic):
                    chunk_ics.append(float(c_ic * (direction if direction != 0 else 1)))

        icir = (
            float(np.mean(chunk_ics) / (np.std(chunk_ics, ddof=0) + 1e-6))
            if len(chunk_ics) >= 2
            else None
        )
        recent_ic = chunk_ics[-1] if chunk_ics else eff_ic

        eff_sign = np.sign(xs * (direction if direction != 0 else 1))
        hit_rate = float(np.mean((eff_sign * ys) > 0.0))

        if eff_ic >= 0.03 and recent_ic >= 0.0:
            status = "HEALTHY"
        elif recent_ic < -0.04 or eff_ic < -0.02:
            status = "DECAYED"
        else:
            status = "WATCH"

        factor_reports.append(
            {
                "factor_name": fname,
                "category": spec.category if spec else "custom",
                "n_samples": n,
                "rank_ic": round(float(raw_ic), 4),
                "effective_ic": round(eff_ic, 4),
                "recent_ic": round(float(recent_ic), 4),
                "icir": None if icir is None else round(icir, 3),
                "hit_rate": round(hit_rate, 4),
                "status": status,
            }
        )

    factor_reports.sort(
        key=lambda x: (-1 if x["effective_ic"] is None else 0, -(x["effective_ic"] or -99.0))
    )

    return {
        "horizon_bars": horizon_bars,
        "n_settled_signals": int(len(df)),
        "meta_brier_score": round(brier, 4),
        "composite_rank_ic": comp_ic,
        "mean_net_return": round(float(df["net_return"].mean()), 5),
        "factors": factor_reports,
    }
