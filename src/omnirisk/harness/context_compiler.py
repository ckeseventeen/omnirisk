"""Unified Context Compiler packing left-brain risk, 14 causal factors, portfolio exposure, events & personal mistakes."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from omnirisk.control.game_modes import get_game_mode_profile
from omnirisk.factors.registry import FactorContext
from omnirisk.graph import CaseGraphIndex, load_cases
from omnirisk.ledger import DecisionLedger
from omnirisk.monitor.calendar import check_event_risk_flags
from omnirisk.monitor.runner import compute_daily_battlefield_context, load_watchlist_config
from omnirisk.monitor.synthesis import synthesize_signal_packet
from omnirisk.monitor.telemetry import compute_factor_ic_report
from omnirisk.schema import DecisionAction
from omnirisk.store.feature_store import DuckDBFeatureStore

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CASES_DIR = PROJECT_ROOT / "cases"
DEFAULT_LEDGER_DB = Path.home() / ".omnirisk" / "ledger.db"
DEFAULT_FEATURE_DB = PROJECT_ROOT / ".omnirisk" / "features.duckdb"


def load_adaptive_decay_weights(
    feature_db_path: Path | str | None = None,
    horizon_bars: int = 5,
    min_samples: int = 20,
    decay_multiplier: float = 0.25,
) -> dict[str, float]:
    """Read DuckDB live IC telemetry and return auto-damped multipliers for DECAYED factors."""
    db_file = Path(feature_db_path).expanduser().resolve() if feature_db_path else DEFAULT_FEATURE_DB
    if not db_file.exists():
        return {}
    store = DuckDBFeatureStore(db_file)
    try:
        rep = compute_factor_ic_report(store, horizon_bars=horizon_bars, min_samples=min_samples)
        weights: dict[str, float] = {}
        for item in rep.get("factors", []):
            if item.get("status") == "DECAYED" and int(item.get("n_samples", 0)) >= min_samples:
                weights[str(item["factor_name"])] = decay_multiplier
        return weights
    except Exception:
        return {}
    finally:
        store.close()


def _summarize_portfolio_exposure(
    symbol: str,
    ledger_db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Compute active open BUY/HOLD exposure from T0 ledger (excluding already-settled reviews or PASS/SELL)."""
    db_file = Path(ledger_db_path).expanduser().resolve() if ledger_db_path else DEFAULT_LEDGER_DB
    if not db_file.exists():
        return {"total_active_weight": 0.0, "current_symbol_weight": 0.0, "open_decisions": []}

    ledger = DecisionLedger(db_file)
    try:
        decisions = ledger.list_decisions()
        reviewed_ids = {str(r["decision_id"]) for r in ledger.list_reviews()}
        open_items: list[dict[str, Any]] = []
        total_w = 0.0
        sym_w = 0.0
        norm_sym = symbol.strip().upper()

        for d in decisions:
            if d.decision_id in reviewed_ids:
                continue
            if d.action in (DecisionAction.BUY, DecisionAction.HOLD):
                total_w += float(d.planned_weight)
                if norm_sym in d.asset_urn.upper():
                    sym_w += float(d.planned_weight)
                open_items.append(
                    {
                        "decision_id": d.decision_id,
                        "asset_urn": d.asset_urn,
                        "action": d.action.value,
                        "planned_weight": d.planned_weight,
                        "game_mode": d.game_mode.value if d.game_mode else None,
                    }
                )
        return {
            "total_active_weight": round(total_w, 4),
            "current_symbol_weight": round(sym_w, 4),
            "open_decisions": open_items,
        }
    finally:
        ledger.close()


def compile_decision_context(
    symbol: str,
    market: str,
    game_mode: str,
    bars: pd.DataFrame | None = None,
    benchmark_bars: pd.DataFrame | None = None,
    leader_bars: pd.DataFrame | None = None,
    derivatives: pd.DataFrame | None = None,
    tags: list[str] | None = None,
    keyword: str | None = None,
    stop_loss_pct: float = -0.15,
    max_tail_loss_pct: float = 0.02,
    cases_dir: Path | None = None,
    ledger_db_path: Path | str | None = None,
    feature_db_path: Path | str | None = None,
    watchlist_path: Path | str | None = None,
) -> dict[str, Any]:
    """Compile a canonical, model-agnostic DecisionContext with zero hallucinated metrics."""
    mkt = market.upper()
    rubric = get_game_mode_profile(game_mode)
    feat_db = Path(feature_db_path).expanduser().resolve() if feature_db_path else DEFAULT_FEATURE_DB

    # 1. Resolve bars & derivatives (explicitly supplied OR pulled from DuckDB cache)
    active_bars = bars
    daily_ctx: dict[str, Any] | None = None
    deriv_df = derivatives
    decay_weights = load_adaptive_decay_weights(feat_db)

    if feat_db.exists():
        store = DuckDBFeatureStore(feat_db)
        try:
            if active_bars is None or active_bars.empty:
                cached_15m = store.load_bars(symbol, mkt, "15m", limit=240)
                cached_1d = store.load_bars(symbol, mkt, "1d", limit=260)
                active_bars = cached_15m if len(cached_15m) >= 35 else cached_1d
            if daily_ctx is None:
                daily_ctx = store.get_latest_daily_context(symbol, mkt)
            if deriv_df is None or deriv_df.empty:
                d_cached = store.load_derivatives(symbol, mkt, limit=240)
                if not d_cached.empty:
                    deriv_df = d_cached
        finally:
            store.close()

    if active_bars is not None and len(active_bars) >= 65 and daily_ctx is None:
        daily_ctx = compute_daily_battlefield_context(
            symbol=symbol,
            market=mkt,
            daily_df=active_bars,
            stop_loss_pct=stop_loss_pct,
            max_tail_loss_pct=max_tail_loss_pct,
        )

    # 2. Upcoming event-window flags from watchlist.yaml if available
    event_flags: list[dict[str, Any]] = []
    try:
        wl_cfg = load_watchlist_config(watchlist_path)
        event_flags = check_event_risk_flags(mkt, wl_cfg.get("events", []), as_of=date.today())
    except Exception:
        pass

    # 3. Synthesize 14-factor signal packet when bars available
    factor_signal: dict[str, Any] = {}
    if active_bars is not None and len(active_bars) >= 25:
        work = active_bars.copy()
        if "volume" not in work.columns:
            work["volume"] = 1.0
        if "quote_volume" not in work.columns:
            work["quote_volume"] = work["close"].astype(float) * work["volume"].astype(float)
        fctx = FactorContext(
            symbol=symbol,
            market=mkt,
            timeframe="1d",
            bars=work,
            benchmark_bars=benchmark_bars,
            leader_bars=leader_bars,
            derivatives=deriv_df,
        )
        factor_signal = synthesize_signal_packet(
            ctx=fctx,
            game_mode=game_mode,
            daily_context=daily_ctx,
            event_flags=event_flags,
            stop_loss_pct=stop_loss_pct,
            factor_decay_weights=decay_weights,
        )

    # 4. Recall personal failure cases + 104-case master/cycle graph
    cdir = cases_dir or DEFAULT_CASES_DIR
    cases = load_cases(cdir)
    idx = CaseGraphIndex(":memory:")
    try:
        idx.rebuild_from_cases(cases)
        graph_res = idx.query_with_counterexamples(
            tags=tags or rubric.get("default_query_tags"),
            keyword=keyword,
            game_mode=game_mode,
            limit=6,
        )
    finally:
        idx.close()

    personal_mistakes = [h for h in graph_res["hop1_matches"] if h.get("investor") == "personal_self"]
    portfolio = _summarize_portfolio_exposure(symbol, ledger_db_path=ledger_db_path)

    compiled: dict[str, Any] = {
        "compiled_at": datetime.now(timezone.utc).isoformat(),
        "symbol": symbol,
        "market": mkt,
        "game_mode": game_mode,
        "game_mode_rubric": rubric,
        "left_brain": daily_ctx or {"regime": "unknown", "psi_light": "GREEN"},
        "factor_signal": {
            "composite_score": factor_signal.get("composite_score"),
            "direction": factor_signal.get("direction"),
            "meta_prob": factor_signal.get("meta_prob"),
            "expected_net_return": factor_signal.get("expected_net_return"),
            "entry_close": factor_signal.get("entry_close"),
            "orthogonality": factor_signal.get("orthogonality"),
            "top_drivers": factor_signal.get("top_drivers", [])[:5],
            "factor_z_scores": factor_signal.get("factor_z_scores", {}),
            "ic_decay_damped_factors": decay_weights,
        },
        "portfolio_exposure": portfolio,
        "event_flags": event_flags,
        "personal_failure_recalls": [
            {
                "case_id": m["case_id"],
                "title": m["title"],
                "checks": [c["audit_question"] for c in m["reusable_checks"]],
            }
            for m in personal_mistakes
        ],
        "graph_mirrors": {
            "hop1_matches": [
                {
                    "case_id": m["case_id"],
                    "title": m["title"],
                    "investor": m.get("investor"),
                    "outcome_class": m["outcome_class"],
                    "checks": [c["audit_question"] for c in m["reusable_checks"][:2]],
                }
                for m in graph_res["hop1_matches"]
            ],
            "hop2_counter_examples": graph_res["hop2_counter_examples"][:6],
        },
    }

    # Compact human/LLM briefing summary
    left = compiled["left_brain"]
    lines = [
        f"## DecisionContext · {symbol} ({mkt}) | 模式: {rubric['label_zh']}",
        f"- **防错尺警示**：{rubric['wrong_ruler_warning']}",
        f"- **左脑风控**：三态 `{left.get('regime', 'N/A')}` | PSI `{left.get('psi_light', 'N/A')}` | "
        f"20日P10 `{left.get('p10_return', 'N/A')}` | 等风险上限 `{left.get('equal_risk_cap', 'N/A')}`",
        f"- **组合当前暴露**：已开仓总权重 `{portfolio['total_active_weight']:.1%}` | 本标的已有 `{portfolio['current_symbol_weight']:.1%}`",
    ]
    if factor_signal:
        lines.append(
            f"- **14因子合成**：得分 `{factor_signal.get('composite_score')}` ({factor_signal.get('direction')}) | "
            f"元标签胜率 `{factor_signal.get('meta_prob')}`"
        )
    if personal_mistakes:
        lines.append(
            f"- 🚨 **召回你自己的历史错题 ({len(personal_mistakes)} 条)**："
            + " ; ".join(m["title"] for m in personal_mistakes)
        )
    if event_flags:
        lines.append("- ⚠️ **事件窗口**：" + " ; ".join(e["warning"] for e in event_flags))
    compiled["briefing_markdown"] = "\n".join(lines)
    return compiled
