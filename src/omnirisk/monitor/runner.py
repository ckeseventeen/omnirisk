"""Dual-frequency multi-market monitoring runner: daily slow context + intraday fast factor scan."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from omnirisk.control.regime_psi import (
    compute_causal_psi_series,
    compute_causal_regime,
    compute_risk_ruler,
)
from omnirisk.factors.registry import FactorContext
from omnirisk.feeds.base import MarketFeedAdapter, generate_offline_three_market_dataset
from omnirisk.feeds.cn_feed import CNPublicFeed
from omnirisk.feeds.crypto_feed import CryptoPublicFeed
from omnirisk.feeds.us_feed import USPublicFeed
from omnirisk.monitor.calendar import check_event_risk_flags, is_market_open
from omnirisk.monitor.notifier import dispatch_alert_webhooks
from omnirisk.monitor.synthesis import synthesize_signal_packet
from omnirisk.monitor.telemetry import compute_factor_ic_report, settle_pending_signals
from omnirisk.store.feature_store import DuckDBFeatureStore

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_WATCHLIST_PATH = PROJECT_ROOT / "config" / "watchlist.yaml"


def load_watchlist_config(config_path: Path | str | None = None) -> dict[str, Any]:
    path = Path(config_path).expanduser().resolve() if config_path else DEFAULT_WATCHLIST_PATH
    if not path.exists():
        raise FileNotFoundError(f"Watchlist config not found: {path}")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _build_default_feeds() -> dict[str, MarketFeedAdapter]:
    return {
        "CN": CNPublicFeed(),
        "US": USPublicFeed(),
        "CRYPTO": CryptoPublicFeed(),
    }


def compute_daily_battlefield_context(
    symbol: str,
    market: str,
    daily_df: pd.DataFrame,
    stop_loss_pct: float = -0.15,
    max_tail_loss_pct: float = 0.02,
) -> dict[str, Any]:
    """Slow-loop daily left-brain computation (causal regime, PSI drift light, risk ruler & equal-risk cap)."""
    close = daily_df["close"].astype(float)
    low = daily_df["low"].astype(float) if "low" in daily_df.columns else None

    reg_df = compute_causal_regime(close)
    psi_df = compute_causal_psi_series(
        close,
        baseline_window=min(200, max(60, len(close) - 30)),
    )
    ruler = compute_risk_ruler(
        close=close,
        low=low,
        horizon_days=20,
        stop_loss_pct=stop_loss_pct,
        max_portfolio_tail_loss_pct=max_tail_loss_pct,
    )
    last_reg = reg_df.iloc[-1]
    last_psi = psi_df.iloc[-1]

    return {
        "symbol": symbol,
        "market": market.upper(),
        "as_of_date": daily_df.index[-1].strftime("%Y-%m-%d"),
        "regime": str(last_reg["regime"]),
        "p_up": None if pd.isna(last_reg["p_up"]) else round(float(last_reg["p_up"]), 4),
        "p_range": None if pd.isna(last_reg["p_range"]) else round(float(last_reg["p_range"]), 4),
        "p_down": None if pd.isna(last_reg["p_down"]) else round(float(last_reg["p_down"]), 4),
        "psi": None if pd.isna(last_psi["psi"]) else round(float(last_psi["psi"]), 4),
        "psi_light": str(last_psi["psi_light"]),
        "p10_return": ruler["p10_return"],
        "p50_return": ruler["p50_return"],
        "p90_return": ruler["p90_return"],
        "stop_touch_prob": ruler["stop_touch_prob"],
        "equal_risk_cap": ruler["equal_risk_cap"] if "equal_risk_cap" in ruler else ruler["equal_risk_position_cap"],
    }


def run_scan_once(
    config_path: Path | str | None = None,
    offline_demo: bool = False,
    respect_market_hours: bool = False,
    send_notifications: bool = True,
    db_path_override: Path | str | None = None,
    seed: int = 17,
) -> dict[str, Any]:
    """Execute one full dual-frequency 3-market scan, persist into DuckDB, settle past signals & dispatch alerts."""
    cfg = load_watchlist_config(config_path)
    rb = cfg.get("risk_budget", {})
    max_tail_loss = float(rb.get("max_portfolio_tail_loss_pct", 0.02))
    default_stop = float(rb.get("default_stop_loss_pct", -0.15))
    comp_thr = float(rb.get("alert_composite_threshold", 1.25))
    meta_thr = float(rb.get("alert_meta_prob_threshold", 0.56))
    cooldown_min = int(rb.get("cooldown_minutes", 60))

    raw_db = db_path_override or cfg.get("db_path", ".omnirisk/features.duckdb")
    db_file = Path(raw_db)
    if str(raw_db) != ":memory:" and not db_file.is_absolute():
        db_file = PROJECT_ROOT / db_file

    store = DuckDBFeatureStore(db_file)
    offline_data = generate_offline_three_market_dataset(seed=seed) if offline_demo else None
    feeds = {} if offline_demo else _build_default_feeds()

    # Load / fetch cross-market benchmarks first (for residual momentum & lead-lag spillover)
    bench_cfg = cfg.get("benchmarks", {})
    bench_intra: dict[str, pd.DataFrame] = {}
    if offline_demo and offline_data is not None:
        bench_intra = offline_data["benchmarks_intraday"]
        for mkt, bdf in bench_intra.items():
            bsym = {"CN": "510300.SH", "US": "QQQ", "CRYPTO": "BTCUSDT"}[mkt]
            store.upsert_bars(bsym, mkt, "15m", bdf)
    else:
        for mkt, binfo in bench_cfg.items():
            feed = feeds.get(mkt.upper())
            if feed is None:
                continue
            bsym = str(binfo["symbol"])
            bdf = feed.fetch_bars(bsym, timeframe="15m", limit=240)
            if bdf.empty:
                bdf = feed.fetch_bars(bsym, timeframe="1d", limit=240)
            if not bdf.empty:
                bench_intra[mkt.upper()] = bdf
                store.upsert_bars(bsym, mkt.upper(), "15m", bdf)

    # Cross-market upstream leader map (US QQQ / Crypto BTC lead CN; BTC & QQQ cross-monitor)
    leader_map: dict[str, pd.DataFrame | None] = {
        "CN": bench_intra.get("US") if "US" in bench_intra else bench_intra.get("CRYPTO"),
        "US": bench_intra.get("CRYPTO"),
        "CRYPTO": bench_intra.get("US"),
    }

    packets: list[dict[str, Any]] = []
    alerts_emitted: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    now_utc = datetime.now(timezone.utc)

    try:
        # Adaptive IC decay loop: auto-damp factors marked DECAYED with >= 20 settled samples
        ic_decay_weights: dict[str, float] = {}
        try:
            ic_snap = compute_factor_ic_report(store, horizon_bars=5, min_samples=20)
            for f_item in ic_snap.get("factors", []):
                if f_item.get("status") == "DECAYED" and int(f_item.get("n_samples", 0)) >= 20:
                    ic_decay_weights[str(f_item["factor_name"])] = 0.25
        except Exception:
            pass

        for item in cfg.get("watchlist", []):
            sym = str(item["symbol"])
            feed_sym = str(item.get("feed_symbol") or sym)
            mkt = str(item["market"]).upper()
            tf = str(item.get("timeframe", "15m"))
            game_mode = str(item.get("game_mode", "growth_momentum"))
            stop_pct = float(item.get("stop_loss_pct", default_stop))
            pos_cost = item.get("position_cost")
            falsify_px = item.get("falsification_price")

            if respect_market_hours and not offline_demo:
                is_open, session = is_market_open(mkt, now_utc=now_utc)
                if not is_open:
                    skipped.append({"symbol": sym, "reason": f"market_closed ({session})"})
                    continue

            # 1. Fetch & persist daily + intraday + derivatives
            if offline_demo and offline_data is not None:
                daily_df = offline_data["daily_bars"].get(sym, pd.DataFrame())
                intra_df = offline_data["intraday_bars"].get(sym, pd.DataFrame())
                deriv_df = offline_data["derivatives"].get(sym, pd.DataFrame())
            else:
                feed = feeds.get(mkt)
                if feed is None:
                    skipped.append({"symbol": sym, "reason": f"no_feed_for_{mkt}"})
                    continue
                daily_df = feed.fetch_bars(feed_sym, timeframe="1d", limit=260)
                intra_df = feed.fetch_bars(feed_sym, timeframe=tf, limit=240)
                deriv_df = feed.fetch_derivatives(feed_sym)

            if not daily_df.empty:
                store.upsert_bars(sym, mkt, "1d", daily_df)
            else:
                daily_df = store.load_bars(sym, mkt, "1d", limit=260)

            if not intra_df.empty:
                store.upsert_bars(sym, mkt, tf, intra_df)
            else:
                intra_df = store.load_bars(sym, mkt, tf, limit=240)

            if not deriv_df.empty:
                store.upsert_derivatives(sym, mkt, deriv_df)
            deriv_hist = store.load_derivatives(sym, mkt, limit=240)

            # Fallback to daily bars if intraday endpoint unavailable on off-hours
            active_df = intra_df if len(intra_df) >= 35 else daily_df
            active_tf = tf if len(intra_df) >= 35 else "1d"
            if len(active_df) < 25:
                skipped.append({"symbol": sym, "reason": f"insufficient_bars ({len(active_df)})"})
                continue

            # 2. Slow daily left-brain context
            daily_ctx: dict[str, Any] | None = None
            if len(daily_df) >= 65:
                daily_ctx = compute_daily_battlefield_context(
                    symbol=sym,
                    market=mkt,
                    daily_df=daily_df,
                    stop_loss_pct=stop_pct,
                    max_tail_loss_pct=max_tail_loss,
                )
                store.save_daily_context(sym, mkt, daily_ctx)
            else:
                daily_ctx = store.get_latest_daily_context(sym, mkt)

            # 3. Fast multi-factor panel + synthesis + meta-labeling
            event_flags = check_event_risk_flags(mkt, cfg.get("events", []), as_of=now_utc.date())
            fctx = FactorContext(
                symbol=sym,
                market=mkt,
                timeframe=active_tf,
                bars=active_df,
                benchmark_bars=bench_intra.get(mkt),
                leader_bars=leader_map.get(mkt),
                derivatives=deriv_hist if not deriv_hist.empty else None,
            )
            packet = synthesize_signal_packet(
                ctx=fctx,
                game_mode=game_mode,
                daily_context=daily_ctx,
                event_flags=event_flags,
                position_cost=None if pos_cost is None else float(pos_cost),
                falsification_price=None if falsify_px is None else float(falsify_px),
                stop_loss_pct=stop_pct,
                composite_threshold=comp_thr,
                meta_prob_threshold=meta_thr,
                factor_decay_weights=ic_decay_weights,
            )
            packet["name"] = item.get("name", sym)

            # 4. Persist factor snapshot & signal log
            store.save_factor_snapshot(sym, mkt, active_tf, active_df.index[-1], packet["factor_rows"])
            store.log_signal(packet)
            packets.append(packet)

            # 5. Cooldown dedup & webhook dispatch
            if packet["should_alert"]:
                dedup_key = f"{sym}:{mkt}:{active_tf}"
                if store.should_emit_alert(
                    dedup_key=dedup_key,
                    direction=packet["direction"],
                    score=packet["composite_score"],
                    cooldown_minutes=cooldown_min,
                    now=now_utc,
                ):
                    dispatch = (
                        dispatch_alert_webhooks(packet, cfg.get("notifiers"))
                        if send_notifications
                        else {"sent": [], "errors": [], "preview_text": ""}
                    )
                    alerts_emitted.append({"signal_id": packet["signal_id"], "symbol": sym, **dispatch})

        settlement = settle_pending_signals(store)
        return {
            "mode": "offline_demo" if offline_demo else "live_public_feeds",
            "db_path": str(db_file),
            "scanned_count": len(packets),
            "alerts_emitted_count": len(alerts_emitted),
            "skipped": skipped,
            "settlement": settlement,
            "packets": packets,
            "alerts_emitted": alerts_emitted,
        }
    finally:
        store.close()


def run_watch_loop(
    config_path: Path | str | None = None,
    interval_seconds: int = 300,
    offline_demo: bool = False,
    max_cycles: int | None = None,
) -> None:
    """Continuous dual-frequency monitoring loop with market-hours awareness."""
    cycle = 0
    while max_cycles is None or cycle < max_cycles:
        cycle += 1
        run_scan_once(
            config_path=config_path,
            offline_demo=offline_demo,
            respect_market_hours=not offline_demo,
            send_notifications=True,
        )
        if max_cycles is not None and cycle >= max_cycles:
            break
        time.sleep(max(10, int(interval_seconds)))
