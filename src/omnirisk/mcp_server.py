"""Data-agnostic MCP server exposing OmniRisk's 17 deterministic Harness, control, factor, monitor, graph & replay tools."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ImportError:  # pragma: no cover - fallback for mcp<2
    from mcp.server.fastmcp import FastMCP as _MCPServer

from omnirisk.backtest.engine import (
    AssetInput,
    run_counterfactual_backtest,
)
from omnirisk.control.game_modes import get_game_mode_profile
from omnirisk.control.regime_psi import (
    compute_causal_psi_series,
    compute_causal_regime,
    compute_risk_ruler,
    compute_stress_correlations,
)
from omnirisk.factors.registry import FactorContext
from omnirisk.graph import CaseGraphIndex, load_cases
from omnirisk.harness.memory import distill_personal_failure_case
from omnirisk.harness.policy_gate import DecisionDraft, EvidenceItem
from omnirisk.harness.workflow import (
    commit_harness_session,
    start_harness_audit,
    submit_harness_proposal,
)
from omnirisk.ledger import DecisionLedger
from omnirisk.monitor.runner import compute_daily_battlefield_context, run_scan_once
from omnirisk.monitor.synthesis import synthesize_signal_packet
from omnirisk.monitor.telemetry import compute_factor_ic_report, settle_pending_signals
from omnirisk.replay import (
    build_blind_t0_dossier,
    compute_calibration_summary,
    evaluate_decision_with_future_data,
    reveal_blind_case,
)
from omnirisk.schema import DecisionAction, DecisionRecord, EvidenceTier, GameMode
from omnirisk.store.feature_store import DuckDBFeatureStore
from omnirisk.web import generate_workbench_html

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CASES_DIR = PROJECT_ROOT / "cases"
DEFAULT_STATE_DIR = Path.home() / ".omnirisk"
PROJECT_RUNTIME_DIR = PROJECT_ROOT / ".omnirisk"

mcp = _MCPServer(
    "omnirisk",
    instructions=(
        "OmniRisk is a data-agnostic, deterministic risk-metering, 104-case multi-playbook master graph "
        "(deep_value / growth_momentum / trend_swing / tail_option), leak-free backtesting, and Point-in-Time "
        "decision replay toolset. ALWAYS identify or confirm game_mode first via get_game_mode_rubric so "
        "A-share/US growth-momentum setups are audited by S-curve, earnings acceleration, crowding, and "
        "equal-risk sizing rules rather than Buffett 10x PE deep-value dogma. "
        "Fetch raw OHLCV market data via the host's financial data connectors (e.g. Wind, DZH, "
        "DataYes, Gildata, Binance) and pipe standard OHLC bars into OmniRisk tools. "
        "Never output buy/sell recommendations or price targets; always cite provenance tiers "
        "(primary/secondary/disputed/unverified) and mandatory counter-examples."
    ),
)


def _open_graph(cases_dir: Path = DEFAULT_CASES_DIR) -> CaseGraphIndex:
    cases = load_cases(cases_dir)
    idx = CaseGraphIndex(":memory:")
    idx.rebuild_from_cases(cases)
    return idx


def _bars_to_ohlc_df(bars: list[dict[str, Any]]) -> pd.DataFrame:
    """Convert upstream OHLC bar dicts (from Wind/DZH/DataYes/yfinance/Binance) into a sorted DataFrame.

    Accepts date key as 'date', 'timestamp', 'time', or 'datetime'.
    """
    if not bars:
        raise ValueError("bars list must be non-empty.")

    normalized: list[dict[str, Any]] = []
    for row in bars:
        dt = row.get("date") or row.get("timestamp") or row.get("time") or row.get("datetime")
        if dt is None:
            raise ValueError("Each bar must include one of 'date', 'timestamp', 'time', or 'datetime'.")
        close_v = float(row["close"])
        open_v = float(row.get("open", close_v))
        high_v = float(row.get("high", max(open_v, close_v)))
        low_v = float(row.get("low", min(open_v, close_v)))
        item: dict[str, Any] = {
            "date": pd.to_datetime(dt),
            "open": open_v,
            "high": high_v,
            "low": low_v,
            "close": close_v,
        }
        if "volume" in row and row["volume"] is not None:
            item["volume"] = float(row["volume"])
        if "quote_volume" in row and row["quote_volume"] is not None:
            item["quote_volume"] = float(row["quote_volume"])
        if "taker_buy_volume" in row and row["taker_buy_volume"] is not None:
            item["taker_buy_volume"] = float(row["taker_buy_volume"])
        if "funding_rate" in row and row["funding_rate"] is not None:
            item["funding_rate"] = float(row["funding_rate"])
        normalized.append(item)

    df = pd.DataFrame(normalized).drop_duplicates(subset=["date"]).sort_values("date")
    df = df.set_index("date")
    return df


@mcp.tool()
def get_game_mode_rubric(game_mode: str | None = None) -> str:
    """Return deterministic audit rules, wrong-ruler warnings, sizing discipline & red-team questions for a game mode.

    game_mode: 'deep_value' | 'growth_momentum' | 'trend_swing' | 'tail_option' (omit to list all 4 modes).
    """
    return json.dumps(get_game_mode_profile(game_mode), ensure_ascii=False, indent=2)


@mcp.tool()
def query_case_graph(
    tags: list[str] | None = None,
    failure_mode: str | None = None,
    instrument: str | None = None,
    keyword: str | None = None,
    game_mode: str | None = None,
    limit: int = 5,
) -> str:
    """2-hop query over the 104-case master/cycle graph with game_mode routing & mandatory counter-examples."""
    idx = _open_graph()
    try:
        result = idx.query_with_counterexamples(
            tags=tags,
            failure_mode=failure_mode,
            instrument=instrument,
            keyword=keyword,
            game_mode=game_mode,
            limit=limit,
        )
        return json.dumps(result, ensure_ascii=False, indent=2)
    finally:
        idx.close()


@mcp.tool()
def audit_case_graph_gaps() -> str:
    """List disputed/unverified claims and macro_regime todo_enrich gaps across the case graph."""
    idx = _open_graph()
    try:
        return json.dumps(idx.audit_gaps(), ensure_ascii=False, indent=2)
    finally:
        idx.close()


@mcp.tool()
def get_blind_case_dossier(case_id: str) -> str:
    """Return a T0 blind-test dossier hiding company identity and future outcome for decision training."""
    idx = _open_graph()
    try:
        case = idx.get_case(case_id)
        if case is None:
            return json.dumps({"error": f"case_id '{case_id}' not found"}, ensure_ascii=False)
        return json.dumps(build_blind_t0_dossier(case), ensure_ascii=False, indent=2)
    finally:
        idx.close()


@mcp.tool()
def reveal_blind_case_outcome(case_id: str) -> str:
    """Reveal the realized future outcome, payoff structure, and checkpoints for a blind case."""
    idx = _open_graph()
    try:
        case = idx.get_case(case_id)
        if case is None:
            return json.dumps({"error": f"case_id '{case_id}' not found"}, ensure_ascii=False)
        return json.dumps(reveal_blind_case(case), ensure_ascii=False, indent=2)
    finally:
        idx.close()


@mcp.tool()
def evaluate_risk_ruler_from_ohlc(
    symbol: str,
    market: str,
    bars: list[dict[str, Any]],
    horizon_days: int = 20,
    stop_loss_pct: float = -0.15,
    max_portfolio_tail_loss_pct: float = 0.02,
) -> str:
    """Compute deterministic [P10, P50, P90], intraday stop-touch probability, equal-risk cap & PICP from real OHLC bars.

    bars: list of {date, open, high, low, close} fetched from WorkBuddy / Wind / DZH / Binance / yfinance.
    """
    df = _bars_to_ohlc_df(bars)
    ruler = compute_risk_ruler(
        close=df["close"],
        low=df["low"],
        horizon_days=horizon_days,
        stop_loss_pct=stop_loss_pct,
        max_portfolio_tail_loss_pct=max_portfolio_tail_loss_pct,
    )
    payload = {
        "symbol": symbol,
        "market": market.upper(),
        "as_of": df.index[-1].strftime("%Y-%m-%d"),
        "n_bars": int(len(df)),
        "latest_close": round(float(df["close"].iloc[-1]), 4),
        "risk_ruler": ruler,
        "disclaimer": "Deterministic statistical risk metering only; not investment advice.",
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


@mcp.tool()
def evaluate_regime_psi_from_ohlc(
    assets_bars: list[dict[str, Any]],
    stress_sigma: float = 1.0,
) -> str:
    """Compute strictly causal 3-state regime, PSI drift light, and normal vs crash-stress correlations.

    assets_bars: list of {"symbol": str, "market": "CN"|"US"|"CRYPTO", "bars": [{date,open,high,low,close}, ...]}.
    """
    if not assets_bars:
        raise ValueError("assets_bars must be non-empty.")

    per_asset: list[dict[str, Any]] = []
    returns_map: dict[str, pd.Series] = {}

    for item in assets_bars:
        sym = str(item["symbol"])
        mkt = str(item["market"]).upper()
        df = _bars_to_ohlc_df(item["bars"])
        reg = compute_causal_regime(df["close"])
        psi = compute_causal_psi_series(df["close"], baseline_window=min(200, max(60, len(df) - 30)))
        last_reg = reg.iloc[-1]
        last_psi = psi.iloc[-1]
        returns_map[sym] = df["close"].pct_change()
        per_asset.append(
            {
                "symbol": sym,
                "market": mkt,
                "as_of": df.index[-1].strftime("%Y-%m-%d"),
                "n_bars": int(len(df)),
                "regime": str(last_reg["regime"]),
                "p_up": None if pd.isna(last_reg["p_up"]) else round(float(last_reg["p_up"]), 4),
                "p_range": None if pd.isna(last_reg["p_range"]) else round(float(last_reg["p_range"]), 4),
                "p_down": None if pd.isna(last_reg["p_down"]) else round(float(last_reg["p_down"]), 4),
                "psi": None if pd.isna(last_psi["psi"]) else round(float(last_psi["psi"]), 4),
                "psi_light": str(last_psi["psi_light"]),
            }
        )

    rets_df = pd.DataFrame(returns_map)
    stress = compute_stress_correlations(rets_df, stress_sigma=stress_sigma) if len(assets_bars) >= 2 else None
    return json.dumps(
        {
            "assets": per_asset,
            "stress_correlations": stress,
            "disclaimer": "Strictly causal regime & PSI telemetry only; not investment advice.",
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def run_backtest_from_ohlc(
    assets_bars: list[dict[str, Any]],
    refresh_workbench: bool = True,
    workbench_output_path: str | None = None,
    snapshot_output_path: str | None = None,
) -> str:
    """Run leak-free 3-way counterfactual backtest on REAL upstream OHLC data and optionally refresh workbench.html.

    assets_bars: list of {"symbol": str, "market": "CN"|"US"|"CRYPTO", "label_zh"?: str, "bars": [...]}.
    """
    if not assets_bars:
        raise ValueError("assets_bars must be non-empty.")

    asset_inputs: list[AssetInput] = []
    labels: dict[str, str] = {}
    for item in assets_bars:
        sym = str(item["symbol"])
        mkt = str(item["market"]).upper()
        labels[sym] = str(item.get("label_zh") or sym)
        df = _bars_to_ohlc_df(item["bars"])
        asset_inputs.append(AssetInput(symbol=sym, market=mkt, ohlc=df))

    bt = run_counterfactual_backtest(asset_inputs)
    rets_df = pd.DataFrame({a.symbol: a.ohlc["close"].pct_change() for a in asset_inputs})
    stress = compute_stress_correlations(rets_df) if len(asset_inputs) >= 2 else {}

    eq_ctrl = bt["control_law"]["equity"]
    step = max(1, len(eq_ctrl) // 200)
    dates = [d.strftime("%Y-%m-%d") for d in eq_ctrl.index[::step]]
    curves = {
        "dates": dates,
        "control": [round(float(x), 4) for x in eq_ctrl.iloc[::step]],
        "naive": [round(float(x), 4) for x in bt["naive_equal_weight"]["equity"].iloc[::step]],
        "cheat": [
            round(min(float(x), 5.0), 4)
            for x in bt["cheating_lookahead"]["equity"].iloc[::step]
        ],
    }

    rulers = []
    for a in asset_inputs:
        r = compute_risk_ruler(a.ohlc["close"], low=a.ohlc["low"], stop_loss_pct=-0.15)
        r["symbol"] = a.symbol
        r["label_zh"] = labels[a.symbol]
        rulers.append(r)

    snapshot = {
        "data_source_mode": "real_market_ohlc",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "symbols": [a.symbol for a in asset_inputs],
        "date_range": [dates[0], dates[-1]],
        "metrics": {
            "control_law": bt["control_law"]["metrics"],
            "naive_equal_weight": bt["naive_equal_weight"]["metrics"],
            "cheating_lookahead": bt["cheating_lookahead"]["metrics"],
        },
        "curves": curves,
        "rulers": rulers,
        "stress": stress,
    }

    snap_path = (
        Path(snapshot_output_path).expanduser().resolve()
        if snapshot_output_path
        else PROJECT_RUNTIME_DIR / "latest_backtest.json"
    )
    snap_path.parent.mkdir(parents=True, exist_ok=True)
    snap_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")

    workbench_path: str | None = None
    if refresh_workbench:
        out_html = (
            Path(workbench_output_path).expanduser().resolve()
            if workbench_output_path
            else PROJECT_RUNTIME_DIR / "workbench.html"
        )
        generate_workbench_html(
            DEFAULT_CASES_DIR,
            out_html,
            backtest_snapshot_path=snap_path,
            ledger_db_path=DEFAULT_STATE_DIR / "ledger.db",
        )
        workbench_path = str(out_html)

    return json.dumps(
        {
            "status": "ok",
            "data_source_mode": "real_market_ohlc",
            "date_range": snapshot["date_range"],
            "metrics": snapshot["metrics"],
            "rulers": rulers,
            "stress": stress,
            "snapshot_path": str(snap_path),
            "workbench_html": workbench_path,
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def commit_t0_decision(
    decision_id: str,
    asset_urn: str,
    action: str,
    entry_price: float,
    planned_weight: float,
    thesis: str,
    market_priced_in: str,
    falsification_conditions: list[str],
    subjective_prob: float,
    game_mode: str | None = None,
    stop_loss_pct: float | None = None,
    referenced_case_ids: list[str] | None = None,
    redteam_warnings: list[str] | None = None,
    redteam_overridden: bool = False,
    control_snapshot: dict[str, Any] | None = None,
    ledger_db_path: str | None = None,
) -> str:
    """Freeze an immutable Point-in-Time T0 decision into the local SQLite ledger."""
    db_file = Path(ledger_db_path).expanduser().resolve() if ledger_db_path else DEFAULT_STATE_DIR / "ledger.db"
    ledger = DecisionLedger(db_file)
    try:
        rec = DecisionRecord(
            decision_id=decision_id,
            created_at=datetime.now(timezone.utc),
            asset_urn=asset_urn,
            action=DecisionAction(action.upper()),
            game_mode=GameMode(game_mode.strip().lower()) if game_mode else None,
            entry_price=entry_price,
            planned_weight=planned_weight,
            thesis=thesis,
            market_priced_in=market_priced_in,
            falsification_conditions=falsification_conditions,
            subjective_prob=subjective_prob,
            stop_loss_pct=stop_loss_pct,
            referenced_case_ids=referenced_case_ids or [],
            redteam_warnings=redteam_warnings or [],
            redteam_overridden=redteam_overridden,
            control_snapshot=control_snapshot or {},
        )
        ledger.commit_decision(rec)
        export_dir = db_file.parent / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        export_path = export_dir / f"{decision_id}.md"
        export_path.write_text(ledger.export_decision_markdown(decision_id), encoding="utf-8")
        return json.dumps(
            {
                "status": "committed",
                "decision_id": decision_id,
                "ledger_db": str(db_file),
                "markdown_export": str(export_path),
            },
            ensure_ascii=False,
            indent=2,
        )
    finally:
        ledger.close()


@mcp.tool()
def replay_decision_with_future_ohlc(
    decision_id: str,
    future_bars: list[dict[str, Any]],
    logic_was_sound: bool,
    thesis_outcome_bool: bool | None = None,
    notes: str = "",
    auto_distill_mistake: bool = True,
    ledger_db_path: str | None = None,
    cases_dir_override: str | None = None,
) -> str:
    """Settle a frozen T0 decision against realized future OHLC bars, recording MFE/MAE, 2x2 quadrant, Brier Score & auto-distilling mistakes."""
    db_file = Path(ledger_db_path).expanduser().resolve() if ledger_db_path else DEFAULT_STATE_DIR / "ledger.db"
    ledger = DecisionLedger(db_file)
    try:
        rec = ledger.get_decision(decision_id)
        if rec is None:
            return json.dumps({"error": f"decision_id '{decision_id}' not found"}, ensure_ascii=False)
        future_df = _bars_to_ohlc_df(future_bars)
        ev = evaluate_decision_with_future_data(
            decision=rec,
            future_ohlc=future_df,
            logic_was_sound=logic_was_sound,
            thesis_outcome_bool=thesis_outcome_bool,
        )
        review_id = ledger.record_review(
            decision_id=decision_id,
            horizon_days=ev["horizon_days"],
            realized_return=ev["realized_return"],
            mfe_return=ev["mfe_return"],
            mae_return=ev["mae_return"],
            stop_hit_intraday=ev["stop_hit_intraday"],
            thesis_outcome_bool=ev["thesis_outcome_bool"],
            logic_was_sound=ev["logic_was_sound"],
            quadrant=ev["quadrant"],
            brier_score=ev["brier_score"],
            notes=notes,
        )
        summary = compute_calibration_summary(ledger.list_reviews())
        distilled_path = None
        if auto_distill_mistake:
            cdir = Path(cases_dir_override).expanduser().resolve() if cases_dir_override else DEFAULT_CASES_DIR
            dp = distill_personal_failure_case(rec, ev, notes=notes, cases_dir=cdir)
            if dp is not None:
                distilled_path = str(dp)
        return json.dumps(
            {
                "review_id": review_id,
                "evaluation": {**ev, "quadrant": ev["quadrant"].value},
                "calibration_summary": summary,
                "distilled_personal_case": distilled_path,
            },
            ensure_ascii=False,
            indent=2,
        )
    finally:
        ledger.close()


@mcp.tool()
def get_ledger_calibration_summary(ledger_db_path: str | None = None) -> str:
    """Return all frozen T0 decisions, settled post-hoc reviews, Brier Score, and red-team override penalty."""
    db_file = Path(ledger_db_path).expanduser().resolve() if ledger_db_path else DEFAULT_STATE_DIR / "ledger.db"
    if not db_file.exists():
        return json.dumps(
            {"n_decisions": 0, "n_reviews": 0, "message": "No T0 decisions committed yet."},
            ensure_ascii=False,
            indent=2,
        )
    ledger = DecisionLedger(db_file)
    try:
        decisions = [d.model_dump(mode="json") for d in ledger.list_decisions()]
        reviews = ledger.list_reviews()
        summary = compute_calibration_summary(reviews)
        return json.dumps(
            {
                "n_decisions": len(decisions),
                "calibration_summary": summary,
                "recent_decisions": decisions[:20],
                "recent_reviews": reviews[:20],
            },
            ensure_ascii=False,
            indent=2,
        )
    finally:
        ledger.close()


@mcp.tool()
def evaluate_factor_panel_from_ohlc(
    symbol: str,
    market: str,
    bars: list[dict[str, Any]],
    game_mode: str = "growth_momentum",
    timeframe: str = "1d",
    benchmark_bars: list[dict[str, Any]] | None = None,
    leader_bars: list[dict[str, Any]] | None = None,
    derivatives: list[dict[str, Any]] | None = None,
    stop_loss_pct: float = -0.15,
) -> str:
    """Compute all applicable orthogonal causal factors, collinearity diagnostics, regime synthesis & Walk-Forward Meta-Labeling."""
    df = _bars_to_ohlc_df(bars)
    if "volume" not in df.columns:
        df["volume"] = 1.0
    if "quote_volume" not in df.columns:
        df["quote_volume"] = df["close"] * df["volume"]

    bench_df = _bars_to_ohlc_df(benchmark_bars) if benchmark_bars else None
    leader_df = _bars_to_ohlc_df(leader_bars) if leader_bars else None
    deriv_df = None
    if derivatives:
        drows = []
        for r in derivatives:
            dt = r.get("date") or r.get("timestamp") or r.get("ts")
            if dt is not None:
                drows.append({**r, "ts": pd.to_datetime(dt)})
        if drows:
            deriv_df = pd.DataFrame(drows).drop_duplicates("ts").sort_values("ts").set_index("ts")

    daily_ctx = (
        compute_daily_battlefield_context(symbol, market, df, stop_loss_pct=stop_loss_pct)
        if len(df) >= 65
        else None
    )
    fctx = FactorContext(
        symbol=symbol,
        market=market.upper(),
        timeframe=timeframe,
        bars=df,
        benchmark_bars=bench_df,
        leader_bars=leader_df,
        derivatives=deriv_df,
    )
    packet = synthesize_signal_packet(
        ctx=fctx,
        game_mode=game_mode,
        daily_context=daily_ctx,
        stop_loss_pct=stop_loss_pct,
    )
    return json.dumps(packet, ensure_ascii=False, indent=2)


@mcp.tool()
def get_factor_ic_telemetry(
    horizon_bars: int = 5,
    min_samples: int = 10,
    feature_db_path: str | None = None,
) -> str:
    """Settle matured monitoring signals in DuckDB and return per-factor Spearman Rank IC, ICIR, hit-rate & decay status."""
    db_file = (
        Path(feature_db_path).expanduser().resolve()
        if feature_db_path
        else PROJECT_RUNTIME_DIR / "features.duckdb"
    )
    if not db_file.exists():
        return json.dumps(
            {"n_settled_signals": 0, "message": f"Feature store not initialized yet: {db_file}"},
            ensure_ascii=False,
            indent=2,
        )
    store = DuckDBFeatureStore(db_file)
    try:
        settle = settle_pending_signals(store)
        report = compute_factor_ic_report(store, horizon_bars=horizon_bars, min_samples=min_samples)
        return json.dumps({"settlement": settle, "ic_report": report}, ensure_ascii=False, indent=2)
    finally:
        store.close()


@mcp.tool()
def run_watchlist_monitor_scan(
    config_path: str | None = None,
    respect_market_hours: bool = False,
    send_notifications: bool = True,
    offline_demo: bool = False,
    feature_db_path: str | None = None,
) -> str:
    """One-click scheduled scan over config/watchlist.yaml across CN/US/CRYPTO (14 causal factors + DuckDB + IC settlement + DingTalk/Feishu push)."""
    res = run_scan_once(
        config_path=config_path,
        offline_demo=offline_demo,
        respect_market_hours=respect_market_hours,
        send_notifications=send_notifications,
        db_path_override=feature_db_path,
    )
    compact_packets = [
        {
            "symbol": p["symbol"],
            "name": p.get("name", p["symbol"]),
            "market": p["market"],
            "timeframe": p["timeframe"],
            "game_mode": p["game_mode"],
            "entry_close": p["entry_close"],
            "regime": p["regime"],
            "psi_light": p["psi_light"],
            "composite_score": p["composite_score"],
            "direction": p["direction"],
            "meta_prob": p["meta_prob"],
            "expected_net_return": p["expected_net_return"],
            "equal_risk_cap": p.get("equal_risk_cap"),
            "p10_return": p.get("p10_return"),
            "stop_touch_prob": p.get("stop_touch_prob"),
            "effective_independent_factors": p["orthogonality"]["effective_independent_factors"],
            "top_drivers": [
                {"factor": d["factor_name"], "z": d["z_score"]} for d in p["top_drivers"][:4]
            ],
            "position_alerts": p["position_alerts"],
            "warnings": p["warnings"],
            "should_alert": p["should_alert"],
        }
        for p in res["packets"]
    ]
    return json.dumps(
        {
            "mode": res["mode"],
            "scanned_count": res["scanned_count"],
            "alerts_emitted_count": res["alerts_emitted_count"],
            "skipped": res["skipped"],
            "settlement": res["settlement"],
            "radar": compact_packets,
            "alerts_emitted": [
                {"symbol": a["symbol"], "sent": a["sent"], "errors": a["errors"]}
                for a in res["alerts_emitted"]
            ],
            "disclaimer": "Deterministic multi-factor risk & signal telemetry only; not investment advice.",
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def harness_start_audit(
    symbol: str,
    market: str,
    game_mode: str = "growth_momentum",
    bars: list[dict[str, Any]] | None = None,
    benchmark_bars: list[dict[str, Any]] | None = None,
    tags: list[str] | None = None,
    keyword: str | None = None,
    stop_loss_pct: float = -0.15,
    harness_db_path: str | None = None,
    ledger_db_path: str | None = None,
    feature_db_path: str | None = None,
) -> str:
    """Harness Stage 1->2: Compile unified DecisionContext (left-brain + 14 factors + portfolio exposure + personal mistakes + 104-case graph) and start tracked session."""
    df = _bars_to_ohlc_df(bars) if bars else None
    bench_df = _bars_to_ohlc_df(benchmark_bars) if benchmark_bars else None
    res = start_harness_audit(
        symbol=symbol,
        market=market,
        game_mode=game_mode,
        bars=df,
        benchmark_bars=bench_df,
        tags=tags,
        keyword=keyword,
        stop_loss_pct=stop_loss_pct,
        cases_dir=DEFAULT_CASES_DIR,
        harness_db_path=harness_db_path,
        ledger_db_path=ledger_db_path,
        feature_db_path=feature_db_path,
    )
    return json.dumps(res, ensure_ascii=False, indent=2)


@mcp.tool()
def harness_submit_proposal(
    session_id: str,
    symbol: str,
    asset_urn: str,
    market: str,
    action: str,
    game_mode: str,
    entry_price: float,
    planned_weight: float,
    thesis: str,
    market_priced_in: str,
    falsification_conditions: list[str],
    subjective_prob: float,
    evidence_claims: list[dict[str, Any]] | None = None,
    stop_loss_pct: float | None = None,
    referenced_case_ids: list[str] | None = None,
    redteam_rebuttal: str = "",
    override_ack: bool = False,
    override_rationale: str | None = None,
    harness_db_path: str | None = None,
) -> str:
    """Harness Stage 3->4: Evaluate a proposed decision against all 7 deterministic Hard Policy Gates (returns PASS/WARN/BLOCKED/OVERRIDDEN)."""
    claims = [
        EvidenceItem(
            statement=str(c.get("statement", "")),
            tier=EvidenceTier(str(c.get("tier", "unverified")).lower()),
            source=c.get("source"),
        )
        for c in (evidence_claims or [])
    ]
    draft = DecisionDraft(
        symbol=symbol,
        asset_urn=asset_urn,
        market=market.upper(),
        action=DecisionAction(action.upper()),
        game_mode=GameMode(game_mode.strip().lower()),
        entry_price=entry_price,
        planned_weight=planned_weight,
        thesis=thesis,
        market_priced_in=market_priced_in,
        falsification_conditions=falsification_conditions,
        subjective_prob=subjective_prob,
        stop_loss_pct=stop_loss_pct,
        evidence_claims=claims,
        referenced_case_ids=referenced_case_ids or [],
        redteam_rebuttal=redteam_rebuttal,
        override_ack=override_ack,
        override_rationale=override_rationale,
    )
    res = submit_harness_proposal(
        session_id=session_id,
        draft=draft,
        harness_db_path=harness_db_path,
    )
    return json.dumps(res, ensure_ascii=False, indent=2)


@mcp.tool()
def harness_commit_session(
    session_id: str,
    decision_id: str | None = None,
    override_ack: bool = False,
    override_rationale: str | None = None,
    harness_db_path: str | None = None,
    ledger_db_path: str | None = None,
) -> str:
    """Harness Stage 4->5: Freeze a gate-approved (or explicitly overridden) Harness session into immutable ledger.db."""
    res = commit_harness_session(
        session_id=session_id,
        decision_id=decision_id,
        override_ack=override_ack,
        override_rationale=override_rationale,
        harness_db_path=harness_db_path,
        ledger_db_path=ledger_db_path,
    )
    return json.dumps(res, ensure_ascii=False, indent=2)


def run_mcp_stdio() -> None:
    mcp.run(transport="stdio")
