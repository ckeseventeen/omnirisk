"""Self-contained, zero-CDN, all-Chinese interactive HTML workbench for OmniRisk."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

from omnirisk.backtest.engine import (
    generate_synthetic_three_market_panel,
    run_counterfactual_backtest,
)
from omnirisk.control.game_modes import GAME_MODE_LABELS, infer_case_game_modes
from omnirisk.control.regime_psi import compute_risk_ruler, compute_stress_correlations
from omnirisk.factors.registry import list_factors
from omnirisk.graph import CaseGraphIndex, load_cases
from omnirisk.harness.eval_runner import list_eval_runs
from omnirisk.harness.workflow import DEFAULT_HARNESS_DB, HarnessSessionStore
from omnirisk.ledger import DecisionLedger
from omnirisk.monitor.telemetry import compute_factor_ic_report
from omnirisk.replay import build_blind_t0_dossier, compute_calibration_summary
from omnirisk.store.feature_store import DuckDBFeatureStore

INVESTOR_LABELS: dict[str, str] = {
    "warren_buffett": "巴菲特",
    "charlie_munger": "芒格",
    "nassim_taleb": "塔勒布",
    "duan_yongping": "段永平",
    "peter_lynch": "彼得·林奇",
    "george_soros": "索罗斯",
    "ray_dalio": "达利欧",
    "jim_simons": "西蒙斯",
    "michael_burry": "迈克尔·伯里",
    "john_paulson": "保尔森",
    "john_templeton": "邓普顿",
    "ltcm": "LTCM（反面教材）",
    "stanley_druckenmiller": "德鲁肯米勒",
    "william_oneil": "威廉·欧奈尔",
    "ashare_cycle_case": "A股景气周期案例",
    "personal_self": "个人实盘错题",
}

OUTCOME_LABELS: dict[str, str] = {
    "big_winner": "史诗大胜",
    "winner": "稳健盈利",
    "structural_mistake": "惨败 / 反面教训",
    "early_exit_regret": "错过 / 过早卖出",
    "mixed": "功过参半 / 磨损",
    "ongoing": "长期持有进行中",
    "macro_shock": "宏观极端事件",
}

MARKET_LABELS: dict[str, str] = {
    "US": "美股",
    "CN": "A股",
    "HK": "港股",
    "JP": "日股",
    "EU": "欧洲",
    "EM": "新兴市场",
    "CRYPTO": "加密",
    "GLOBAL_MACRO": "全球宏观 / 策略",
    "MULTI": "跨市场",
}

EDGE_LABELS: dict[str, str] = {
    "COUNTER_EXAMPLE_OF": "反面照妖镜",
    "CONTRASTS_WITH": "深度对照",
    "REUSES_PAYOFF_PLAYBOOK": "同款工具模板",
    "SHARES_REGIME_MECHANISM": "同场周期机制",
    "EVOLVED_FROM": "思想演进",
}


def _build_workbench_payload(
    cases_dir: Path,
    backtest_snapshot_path: Path | None = None,
    ledger_db_path: Path | None = None,
) -> dict[str, Any]:
    cases = load_cases(cases_dir)
    idx = CaseGraphIndex(":memory:")
    try:
        idx.rebuild_from_cases(cases)
        audit = idx.audit_gaps()
        serialized_cases: list[dict[str, Any]] = []
        for c in cases:
            neighbors = idx.get_neighbors(c.case_id)
            blind = build_blind_t0_dossier(c)
            trigger_tags = sorted({t for chk in c.reusable_checks for t in chk.trigger_tags})
            case_modes = infer_case_game_modes(c)
            serialized_cases.append(
                {
                    "case_id": c.case_id,
                    "title": c.title,
                    "investor": c.investor,
                    "investor_zh": INVESTOR_LABELS.get(c.investor, c.investor),
                    "game_modes": [m.value for m in case_modes],
                    "game_modes_zh": [GAME_MODE_LABELS.get(m.value, m.value) for m in case_modes],
                    "asset_name": c.asset.name,
                    "ticker": c.asset.ticker,
                    "market": c.asset.market.value,
                    "market_zh": MARKET_LABELS.get(c.asset.market.value, c.asset.market.value),
                    "instrument": c.asset.instrument,
                    "industry": c.industry or c.state_at_entry.industry_penetration.stage,
                    "outcome_class": c.meta.outcome_class.value,
                    "outcome_zh": OUTCOME_LABELS.get(c.meta.outcome_class.value, c.meta.outcome_class.value),
                    "capital_constraint": c.meta.capital_constraint,
                    "entry_window": c.state_at_entry.entry_window,
                    "macro_status": c.state_at_entry.macro_regime.status,
                    "macro_summary": c.state_at_entry.macro_regime.summary,
                    "industry_stage": c.state_at_entry.industry_penetration.stage,
                    "industry_note": c.state_at_entry.industry_penetration.note,
                    "forced_sellers": c.state_at_entry.forced_sellers,
                    "market_priced_in": c.consensus_vs_variant.market_priced_in,
                    "non_consensus_thesis": c.consensus_vs_variant.non_consensus_thesis,
                    "ground_truth_check": c.consensus_vs_variant.ground_truth_check,
                    "pricing_anchor_table": c.pricing_anchor_table,
                    "downside_protection": c.payoff_structure.downside_protection,
                    "upside_convexity": c.payoff_structure.upside_convexity,
                    "position_sizing": c.payoff_structure.position_sizing.model_dump(mode="json"),
                    "holding_years": c.outcome_and_failure.holding_years.model_dump(mode="json"),
                    "exit_type": c.outcome_and_failure.exit_type.value,
                    "exit_reason": c.outcome_and_failure.exit_reason,
                    "return_summary": c.outcome_and_failure.return_summary.model_dump(mode="json"),
                    "failure_taxonomy": c.outcome_and_failure.failure_taxonomy,
                    "reusable_checks": [chk.model_dump(mode="json") for chk in c.reusable_checks],
                    "raw_tags_zh": c.raw_tags_zh,
                    "trigger_tags": trigger_tags,
                    "mindset_summary": c.mindset_summary,
                    "unverified_notes": c.unverified_notes,
                    "neighbors": [
                        {
                            **n,
                            "relation_zh": EDGE_LABELS.get(n["relation"], n["relation"]),
                            "neighbor_outcome_zh": OUTCOME_LABELS.get(
                                n["neighbor_outcome"], n["neighbor_outcome"]
                            ),
                        }
                        for n in neighbors
                    ],
                    "blind": blind,
                    "is_mistake": c.meta.outcome_class.value
                    in ("structural_mistake", "early_exit_regret", "mixed"),
                }
            )
    finally:
        idx.close()

    # Load real upstream OHLC backtest snapshot if available; otherwise fall back to synthetic crisis demo
    backtest_payload: dict[str, Any] | None = None
    if backtest_snapshot_path and backtest_snapshot_path.exists():
        try:
            backtest_payload = json.loads(backtest_snapshot_path.read_text(encoding="utf-8"))
        except Exception:
            backtest_payload = None

    if backtest_payload is None:
        panel = generate_synthetic_three_market_panel(n_days=900, seed=7)
        bt = run_counterfactual_backtest(panel)
        rets_df = pd.DataFrame({a.symbol: a.ohlc["close"].pct_change() for a in panel})
        stress = compute_stress_correlations(rets_df)

        step = 5
        dates = [d.strftime("%Y-%m-%d") for d in bt["control_law"]["equity"].index[::step]]
        curves = {
            "dates": dates,
            "control": [round(float(x), 4) for x in bt["control_law"]["equity"].iloc[::step]],
            "naive": [round(float(x), 4) for x in bt["naive_equal_weight"]["equity"].iloc[::step]],
            "cheat": [
                round(min(float(x), 5.0), 4) for x in bt["cheating_lookahead"]["equity"].iloc[::step]
            ],
        }

        rulers = []
        friendly_names = {
            "cn:etf:510300": "A股宽基 ETF（如沪深300）",
            "us:equity:NVDA": "美股高波动科技（如 NVDA）",
            "crypto:perp:BTCUSDT": "加密主流资产（如 BTC）",
        }
        for a in panel:
            r = compute_risk_ruler(a.ohlc["close"], low=a.ohlc["low"], stop_loss_pct=-0.15)
            r["symbol"] = a.symbol
            r["label_zh"] = friendly_names.get(a.symbol, a.symbol)
            rulers.append(r)

        backtest_payload = {
            "data_source_mode": "synthetic_demo",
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

    # Load live personal T0 ledger & post-hoc reviews if present
    ledger_payload: dict[str, Any] = {"n_decisions": 0, "calibration": {"n_reviews": 0}, "decisions": [], "reviews": []}
    if ledger_db_path and ledger_db_path.exists():
        ledger = DecisionLedger(ledger_db_path)
        try:
            decs = [d.model_dump(mode="json") for d in ledger.list_decisions()[:15]]
            revs = ledger.list_reviews()[:15]
            ledger_payload = {
                "n_decisions": len(decs),
                "calibration": compute_calibration_summary(revs),
                "decisions": decs,
                "reviews": revs,
            }
        finally:
            ledger.close()

    # Load live DuckDB multi-factor radar & IC telemetry snapshot if present
    monitor_payload: dict[str, Any] = {
        "factors_registered": [
            {
                "name": f.name,
                "category": f.category,
                "directionality": f.directionality,
                "markets": list(f.markets),
                "description_zh": f.description_zh,
            }
            for f in list_factors()
        ],
        "recent_signals": [],
        "ic_report": {"n_settled_signals": 0, "factors": []},
    }
    feat_db = cases_dir.parent / ".omnirisk" / "features.duckdb"
    if feat_db.exists():
        fstore = DuckDBFeatureStore(feat_db)
        try:
            sig_df = fstore.list_signals(limit=25)
            if not sig_df.empty:
                sig_df["ts"] = sig_df["ts"].astype(str)
                sig_df["created_at"] = sig_df["created_at"].astype(str)
                monitor_payload["recent_signals"] = sig_df[
                    [
                        "signal_id",
                        "symbol",
                        "market",
                        "timeframe",
                        "ts",
                        "game_mode",
                        "regime",
                        "psi_light",
                        "direction",
                        "composite_score",
                        "meta_prob",
                        "entry_close",
                        "equal_risk_cap",
                    ]
                ].to_dict(orient="records")
            monitor_payload["ic_report"] = compute_factor_ic_report(fstore, horizon_bars=5, min_samples=10)
        except Exception:
            pass
        finally:
            fstore.close()

    # Load Harness Hard Policy Gate audit log & Eval leaderboard scorecards
    gate_audits: list[dict[str, Any]] = []
    if DEFAULT_HARNESS_DB.exists():
        hstore = HarnessSessionStore(DEFAULT_HARNESS_DB)
        try:
            gate_audits = hstore.list_gate_audits(limit=30)
        except Exception:
            pass
        finally:
            hstore.close()

    eval_runs = [
        {
            "run_id": r.get("run_id"),
            "track": r.get("track"),
            "created_at": r.get("created_at"),
            "model_label": r.get("model_label"),
            "adapter": r.get("adapter"),
            "metrics": r.get("metrics", {}),
        }
        for r in list_eval_runs(cases_dir.parent / ".omnirisk" / "evals")[:20]
    ]

    return {
        "audit": audit,
        "cases": serialized_cases,
        "backtest": backtest_payload,
        "ledger": ledger_payload,
        "monitor": monitor_payload,
        "harness": {
            "gate_audits": gate_audits,
            "eval_runs": eval_runs,
        },
    }


def generate_workbench_html(
    cases_dir: Path,
    output_path: Path,
    backtest_snapshot_path: Path | None = None,
    ledger_db_path: Path | None = None,
) -> Path:
    """Compile all validated cases + real/demo backtest + personal ledger into a single all-Chinese HTML app."""
    default_snap = cases_dir.parent / ".omnirisk" / "latest_backtest.json"
    default_ledger = Path.home() / ".omnirisk" / "ledger.db"
    payload = _build_workbench_payload(
        cases_dir,
        backtest_snapshot_path=backtest_snapshot_path or (default_snap if default_snap.exists() else None),
        ledger_db_path=ledger_db_path or (default_ledger if default_ledger.exists() else None),
    )
    data_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    html = _HTML_TEMPLATE.replace("__OMNIRISK_DATA_JSON__", data_json)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html, encoding="utf-8")
    return output_path


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>OmniRisk · 大师正反图谱 × 盲测模拟舱 × 生存护栏工作台</title>
<style>
  :root {
    --bg: #0b101b;
    --panel: #121a2b;
    --panel-2: #182338;
    --border: #25334d;
    --text: #e6edf7;
    --muted: #93a4bf;
    --accent: #4f9cf9;
    --green: #22c55e;
    --red: #ef4444;
    --amber: #f59e0b;
    --purple: #a78bfa;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.6;
  }
  header {
    background: linear-gradient(135deg, #101829, #16223a);
    border-bottom: 1px solid var(--border);
    padding: 18px 28px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    position: sticky;
    top: 0;
    z-index: 20;
  }
  .brand h1 { margin: 0; font-size: 20px; letter-spacing: 0.3px; }
  .brand p { margin: 2px 0 0; color: var(--muted); font-size: 12.5px; }
  .tabs { display: flex; gap: 8px; flex-wrap: wrap; }
  .tab-btn {
    background: var(--panel-2);
    color: var(--muted);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 9px 15px;
    font-size: 13.5px;
    cursor: pointer;
    font-weight: 600;
    transition: all 0.15s;
  }
  .tab-btn:hover { color: var(--text); border-color: var(--accent); }
  .tab-btn.active {
    background: var(--accent);
    color: #07101d;
    border-color: var(--accent);
  }
  main { max-width: 1440px; margin: 0 auto; padding: 22px 24px 60px; }
  .tab-pane { display: none; }
  .tab-pane.active { display: block; }

  .kpi-row {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
    gap: 12px;
    margin-bottom: 18px;
  }
  .kpi {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 14px 16px;
  }
  .kpi .label { color: var(--muted); font-size: 12px; }
  .kpi .val { font-size: 24px; font-weight: 700; margin-top: 4px; }
  .kpi .sub { color: var(--muted); font-size: 11.5px; margin-top: 2px; }

  .filters {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 14px 16px;
    margin-bottom: 16px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .filter-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .filter-label { color: var(--muted); font-size: 12.5px; min-width: 64px; }
  .pill {
    background: var(--panel-2);
    border: 1px solid var(--border);
    color: var(--muted);
    padding: 5px 11px;
    border-radius: 999px;
    font-size: 12.5px;
    cursor: pointer;
  }
  .pill:hover { border-color: var(--accent); color: var(--text); }
  .pill.active { background: rgba(79,156,249,0.2); border-color: var(--accent); color: #fff; }
  input[type="text"], textarea, select {
    background: #0d1424;
    border: 1px solid var(--border);
    color: var(--text);
    border-radius: 8px;
    padding: 8px 12px;
    font-size: 13.5px;
    outline: none;
  }
  input[type="text"]:focus, textarea:focus { border-color: var(--accent); }

  .split {
    display: grid;
    grid-template-columns: 390px 1fr;
    gap: 16px;
    align-items: start;
  }
  @media (max-width: 960px) { .split { grid-template-columns: 1fr; } }
  .case-list {
    max-height: 76vh;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 9px;
    padding-right: 4px;
  }
  .case-card {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 11px;
    padding: 12px 14px;
    cursor: pointer;
    transition: border-color 0.15s, transform 0.1s;
  }
  .case-card:hover { border-color: var(--accent); }
  .case-card.selected {
    border-color: var(--accent);
    background: #17233b;
    box-shadow: 0 0 0 1px rgba(79,156,249,0.4);
  }
  .card-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 5px; }
  .badge {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 6px;
    font-size: 11.5px;
    font-weight: 600;
  }
  .b-win { background: rgba(34,197,94,0.16); color: #4ade80; }
  .b-lose { background: rgba(239,68,68,0.18); color: #f87171; }
  .b-warn { background: rgba(245,158,11,0.18); color: #fbbf24; }
  .b-info { background: rgba(79,156,249,0.18); color: #7db8ff; }
  .b-purple { background: rgba(167,139,250,0.18); color: #c4b5fd; }

  .detail-pane {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 20px 24px;
    min-height: 520px;
  }
  .detail-pane h2 { margin: 0 0 8px; font-size: 20px; }
  .meta-line { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 16px; color: var(--muted); font-size: 12.5px; }
  .section {
    background: var(--panel-2);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 14px 16px;
    margin-bottom: 12px;
  }
  .section h3 { margin: 0 0 8px; font-size: 14.5px; color: #9ec5ff; }
  .grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  @media (max-width: 820px) { .grid-2 { grid-template-columns: 1fr; } }

  table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 6px; }
  th, td { border: 1px solid var(--border); padding: 8px 10px; text-align: left; }
  th { background: rgba(79,156,249,0.1); color: #bcd7ff; }

  .edge-card {
    background: #10192b;
    border: 1px solid var(--border);
    border-left: 3px solid var(--amber);
    border-radius: 8px;
    padding: 10px 12px;
    margin-bottom: 8px;
    cursor: pointer;
  }
  .edge-card:hover { border-color: var(--accent); }
  .edge-card.counter { border-left-color: var(--red); }
  .edge-card.playbook { border-left-color: var(--green); }

  .btn-primary {
    background: var(--accent);
    color: #06101f;
    border: none;
    border-radius: 9px;
    padding: 10px 18px;
    font-weight: 700;
    font-size: 14px;
    cursor: pointer;
  }
  .btn-secondary {
    background: var(--panel-2);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 9px;
    padding: 9px 15px;
    font-weight: 600;
    font-size: 13.5px;
    cursor: pointer;
  }
  .btn-secondary:hover { border-color: var(--accent); }
  .choice-btn {
    padding: 10px 16px;
    border-radius: 9px;
    border: 1px solid var(--border);
    background: var(--panel-2);
    color: var(--text);
    cursor: pointer;
    font-weight: 600;
  }
  .choice-btn.active { border-color: var(--accent); background: rgba(79,156,249,0.22); }

  .bar-track { background: #0c1424; border-radius: 999px; height: 14px; overflow: hidden; margin-top: 6px; }
  .bar-fill { height: 100%; border-radius: 999px; transition: width 0.2s; }
  .disclaimer {
    margin-top: 22px;
    color: var(--muted);
    font-size: 12px;
    text-align: center;
    border-top: 1px solid var(--border);
    padding-top: 14px;
  }
</style>
</head>
<body>
<header>
  <div class="brand">
    <h1>🛡️ OmniRisk v1.0 · 个人金融 Harness 控制台</h1>
    <p>104+ 跨大师与个人错题图谱 · 14 因果因子雷达 · 代码级硬门禁与模型 Eval 榜 · FSD 生存护栏（纯方法论与审计工具，不构成投资建议）</p>
  </div>
  <div class="tabs">
    <button class="tab-btn active" data-tab="library">📚 案例图谱库</button>
    <button class="tab-btn" data-tab="mirror">🪞 正反照妖镜</button>
    <button class="tab-btn" data-tab="blind">🕶️ T0 盲测舱</button>
    <button class="tab-btn" data-tab="guard">🛡️ FSD 护栏</button>
    <button class="tab-btn" data-tab="radar">📡 多因子与 IC</button>
    <button class="tab-btn" data-tab="harness">⚖️ 门禁与 Eval 榜</button>
  </div>
</header>

<main>
  <!-- TAB 1: Library -->
  <section id="tab-library" class="tab-pane active">
    <div class="kpi-row" id="kpi-row"></div>
    <div class="filters">
      <div class="filter-row">
        <span class="filter-label">关键词</span>
        <input id="search-input" type="text" placeholder="搜标的/大师/逻辑（如：宁德时代、中际旭创、隆基、鸿博、德鲁肯米勒、欧奈尔、苹果、茅台、杠杆…）" style="flex:1; min-width:240px;" />
      </div>
      <div class="filter-row" id="mode-pills"><span class="filter-label">游戏模式</span></div>
      <div class="filter-row" id="investor-pills"><span class="filter-label">大师派系</span></div>
      <div class="filter-row" id="outcome-pills"><span class="filter-label">结果分类</span></div>
      <div class="filter-row" id="market-pills"><span class="filter-label">所在市场</span></div>
    </div>
    <div class="split">
      <div class="case-list" id="case-list"></div>
      <div class="detail-pane" id="detail-pane"></div>
    </div>
  </section>

  <!-- TAB 2: Mirror -->
  <section id="tab-mirror" class="tab-pane">
    <div class="section">
      <h3>🎯 选一个你此刻最想下手的真实冲动场景（立刻拉出「正面封神 vs 反面翻车」对照）</h3>
      <div class="filter-row" id="scenario-pills" style="margin-bottom:10px;"></div>
      <div class="filter-row">
        <input id="mirror-search" type="text" placeholder="或直接输入任意场景关键词（例如：银行、期权、半导体、石油、中国互联网…）" style="flex:1;" />
        <button class="btn-primary" id="mirror-go">立即照妖</button>
      </div>
    </div>
    <div class="grid-2">
      <div class="section" style="border-top: 3px solid var(--green);">
        <h3 style="color:#4ade80;">🟢 正面封神样本（做对了什么？）</h3>
        <div id="mirror-winners"></div>
      </div>
      <div class="section" style="border-top: 3px solid var(--red);">
        <h3 style="color:#f87171;">🔴 反面翻车 / 教训照妖镜（怎么亏掉或错过的？）</h3>
        <div id="mirror-losers"></div>
      </div>
    </div>
    <div class="section">
      <h3>✅ 综合提炼：下单前必须白纸黑字回答的核心拷问清单</h3>
      <div id="mirror-checks"></div>
    </div>
  </section>

  <!-- TAB 3: Blind Time-Machine -->
  <section id="tab-blind" class="tab-pane">
    <div class="kpi-row" id="blind-stats"></div>
    <div class="section">
      <div style="display:flex; flex-wrap:wrap; gap:10px; align-items:center; justify-content:space-between;">
        <div>
          <strong style="font-size:16px;">🕶️ T0 盲测飞行模拟舱</strong>
          <span style="color:var(--muted); font-size:13px; margin-left:8px;">已彻底隐藏大师名、标的真名与未来结局——只给你看建仓当下的天时与共识，先作答再揭晓未来！</span>
        </div>
        <div style="display:flex; gap:8px; flex-wrap:wrap;">
          <select id="blind-pool">
            <option value="all">全部 104 笔案例</option>
            <option value="growth_momentum">景气成长与 A 股周期池（德鲁肯米勒/欧奈尔/宁德/旭创/隆基/鸿博）</option>
            <option value="hard">高难陷阱池（优先含翻车/磨损/错过）</option>
            <option value="warren_buffett">仅抽巴菲特</option>
            <option value="nassim_taleb">仅抽塔勒布</option>
            <option value="duan_yongping">仅抽段永平</option>
            <option value="macro">仅抽宏观/对冲（德鲁肯米勒/索罗斯/达利欧/LTCM/伯里）</option>
          </select>
          <button class="btn-primary" id="blind-random">🎲 随机抽一笔盲测</button>
        </div>
      </div>
    </div>
    <div class="grid-2">
      <div class="section" id="blind-dossier"></div>
      <div class="section" id="blind-form-box">
        <h3>📝 你的 T0 盲态决策（锁定后不可篡改）</h3>
        <p style="color:var(--muted); font-size:12.5px;">站在建仓当下，如果让你真金白银下注，你会选哪一项？</p>
        <div style="display:flex; gap:8px; flex-wrap:wrap; margin-bottom:14px;" id="blind-choices">
          <button class="choice-btn active" data-act="LONG">📈 顺着非共识做多 / 重仓介入</button>
          <button class="choice-btn" data-act="SHORT_HEDGE">🛡️ 做空 / 买尾部保险结构</button>
          <button class="choice-btn" data-act="PASS">✋ 放弃观望 (PASS · 避坑)</button>
        </div>
        <div style="margin-bottom:14px;">
          <label style="font-size:13px;">我对这次判断的主观胜率把握：<strong id="prob-val" style="color:var(--accent);">70%</strong></label>
          <input id="prob-slider" type="range" min="50" max="95" step="5" value="70" style="width:100%; margin-top:6px;" />
        </div>
        <div style="margin-bottom:14px;">
          <label style="font-size:13px; display:block; margin-bottom:4px;">写下一条会让你认错离场的证伪条件（选填）：</label>
          <textarea id="blind-falsify" rows="2" style="width:100%;" placeholder="例如：核心客户使用率90天内下滑 / 杠杆击穿流动性底线…"></textarea>
        </div>
        <button class="btn-primary" id="blind-reveal-btn" style="width:100%;">🔒 锁定我的判断，揭晓未来真实演化</button>
        <div id="blind-result" style="margin-top:16px;"></div>
      </div>
    </div>
  </section>

  <!-- TAB 4: FSD Guardrails & Backtest -->
  <section id="tab-guard" class="tab-pane">
    <div class="section">
      <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:6px;">
        <h3 style="margin:0;">🛡️ 三线对照：为什么“生存护栏”和“防泄露纪律”比预测涨跌更决定生死？</h3>
        <span id="bt-source-badge" class="badge b-info"></span>
      </div>
      <p style="color:var(--muted); font-size:13px; margin-top:0;">
        通过 WorkBuddy / Antigravity 调现成行情 MCP（Wind / 大智慧 / 通联 / Binance）喂入真实 K 线调用 <code>run_backtest_from_ohlc</code> 后，本页自动切换为你的真实行情曲线与等风险天平：
      </p>
      <div style="margin-bottom:10px; display:flex; gap:12px; flex-wrap:wrap; align-items:center;">
        <label style="font-size:13px; cursor:pointer;"><input type="checkbox" id="toggle-cheat" checked /> 显示「⚠️ 作弊前视泄露曲线」（仅漏写一行 <code>.shift(1)</code> 就能伪造虚假神仙年化，截断至 5.0x 展示）</label>
      </div>
      <div id="equity-svg-wrap" style="background:#0c1424; border:1px solid var(--border); border-radius:10px; padding:12px;"></div>
      <div id="bt-metrics-table" style="margin-top:14px;"></div>
    </div>

    <div class="section">
      <h3>⚖️ 跨市场「等风险仓位天平」（把 A股、美股、加密翻译成同一把风险尺子）</h3>
      <p style="color:var(--muted); font-size:13px; margin-top:0;">
        拖动滑块设定你的底线：<strong>「单个标的在 20 天倒霉行情（P10 最差 10% 情况）里，最多只允许亏掉我总资产的多少？」</strong> 系统立刻反推出你在三个不同波动率市场里的安全仓位上限。
      </p>
      <div style="display:flex; align-items:center; gap:16px; margin-bottom:14px; flex-wrap:wrap;">
        <span style="font-size:14px;">单笔最大可承受尾部亏损：</span>
        <input id="tail-budget-slider" type="range" min="0.5" max="5.0" step="0.5" value="2.0" style="width:260px;" />
        <strong id="tail-budget-val" style="font-size:20px; color:var(--accent);">2.0%</strong>
      </div>
      <div id="ruler-cards" class="grid-2"></div>
    </div>

    <div class="section">
      <h3>📒 个人 T0 实盘决策账本与未来后验复盘（SQLite 不可篡改快照）</h3>
      <div id="ledger-box"></div>
    </div>
  </section>

  <!-- TAB 5: Multi-Factor Radar & Live IC Telemetry -->
  <section id="tab-radar" class="tab-pane">
    <div class="kpi-row" id="radar-kpis"></div>
    <div class="section">
      <h3>📡 最新三市场多因子监控雷达（来自本地 DuckDB Feature Store）</h3>
      <div id="radar-signals-box"></div>
    </div>
    <div class="section">
      <h3>📉 在线因子 Rank IC、ICIR 与衰减灯（DECAYED 因子将在合成器自动降权 0.25x）</h3>
      <div id="radar-ic-box"></div>
    </div>
    <div class="section">
      <h3>🧬 全部已注册严格因果正交因子清单（&lt; 1e-12 截断防泄露门禁）</h3>
      <div id="radar-factors-box"></div>
    </div>
  </section>

  <!-- TAB 6: Harness Policy Gates & Model Eval Leaderboard -->
  <section id="tab-harness" class="tab-pane">
    <div class="kpi-row" id="harness-kpis"></div>
    <div class="section">
      <h3>🏆 Financial Eval 排行榜（104 笔 T0 盲测校准分 / 避坑率 / 量化因果基准）</h3>
      <p style="color:var(--muted); font-size:13px; margin-top:0;">运行 <code>uv run omnirisk eval blind</code> 或 <code>uv run omnirisk eval quant</code> 后刷新页面，自动收录各模型与策略版本的评测成绩单。</p>
      <div id="harness-eval-box"></div>
    </div>
    <div class="section">
      <h3>⚖️ 代码级硬门禁（Hard Policy Gates）拦截与覆写审计日志</h3>
      <div id="harness-gates-box"></div>
    </div>
  </section>

  <div class="disclaimer">
    OmniRisk v1.0 Personal Financial Harness · MIT License · 100% 本地静态运行，零数据上传。纯统计学、风控门禁与模型评测研究，绝不构成任何投资建议。
  </div>
</main>

<script>
const DATA = __OMNIRISK_DATA_JSON__;
const CASES = DATA.cases;
const CASE_MAP = Object.fromEntries(CASES.map(c => [c.case_id, c]));

// ---------- Tabs ----------
document.querySelectorAll('.tab-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
    document.querySelectorAll('.tab-pane').forEach(p => p.classList.remove('active'));
    btn.classList.add('active');
    document.getElementById('tab-' + btn.dataset.tab).classList.add('active');
  });
});

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
}

function outcomeBadgeClass(cls) {
  if (cls === 'big_winner' || cls === 'winner') return 'b-win';
  if (cls === 'structural_mistake') return 'b-lose';
  if (cls === 'early_exit_regret' || cls === 'mixed') return 'b-warn';
  return 'b-info';
}

// ---------- TAB 1: Library ----------
const state = { mode: 'ALL', investor: 'ALL', outcome: 'ALL', market: 'ALL', q: '', selectedId: CASES[0]?.case_id };
const MODE_LABELS = {
  deep_value: '深价值 / 危机错杀',
  growth_momentum: '景气成长 / S曲线主升',
  trend_swing: '宏观 / 趋势波段',
  tail_option: '尾部对冲 / 期权',
};

function renderKPIs() {
  const investors = new Set(CASES.map(c => c.investor));
  const mistakes = CASES.filter(c => c.is_mistake).length;
  const winners = CASES.length - mistakes;
  const kpis = [
    { label: '已入库大师案例', val: DATA.audit.total_cases, sub: `覆盖 ${investors.size} 位大师/传奇机构` },
    { label: '显式正反关系边', val: DATA.audit.total_edges, sub: '支持 2 跳正反照妖镜跳转' },
    { label: '正面样本 vs 翻车教训', val: `${winners} / ${mistakes}`, sub: '赢家、惨败与错失均衡覆盖' },
    { label: '一手实锤事实数', val: DATA.audit.claim_tier_counts.primary || 0, sub: `争议口径保留 ${DATA.audit.disputed_claims_count} 条` },
    { label: '待补宏观一手缺口', val: DATA.audit.macro_todo_enrich_count, sub: '严禁编造，缺口透明可见' },
  ];
  document.getElementById('kpi-row').innerHTML = kpis.map(k => `
    <div class="kpi"><div class="label">${esc(k.label)}</div><div class="val">${esc(k.val)}</div><div class="sub">${esc(k.sub)}</div></div>
  `).join('');
}

function buildPills(containerId, items, stateKey) {
  const el = document.getElementById(containerId);
  const label = el.querySelector('.filter-label').outerHTML;
  el.innerHTML = label + items.map(([val, text]) => `
    <button class="pill ${state[stateKey] === val ? 'active' : ''}" data-val="${esc(val)}">${esc(text)}</button>
  `).join('');
  el.querySelectorAll('.pill').forEach(p => {
    p.addEventListener('click', () => {
      state[stateKey] = p.dataset.val;
      buildAllFilters();
      renderCaseList();
    });
  });
}

function buildAllFilters() {
  const modeCounts = {};
  CASES.forEach(c => (c.game_modes || []).forEach(m => { modeCounts[m] = (modeCounts[m] || 0) + 1; }));
  const modeItems = [
    ['ALL', `全部模式 (${CASES.length})`],
    ...Object.entries(MODE_LABELS).map(([k, lbl]) => [k, `${lbl} (${modeCounts[k] || 0})`]),
  ];
  buildPills('mode-pills', modeItems, 'mode');

  const invCounts = {};
  CASES.forEach(c => { invCounts[c.investor] = (invCounts[c.investor] || 0) + 1; });
  const invItems = [['ALL', `全部 (${CASES.length})`], ...Object.entries(invCounts)
    .sort((a,b) => b[1]-a[1])
    .map(([k,n]) => [k, `${CASES.find(c=>c.investor===k).investor_zh} (${n})`])];
  buildPills('investor-pills', invItems, 'investor');

  const outItems = [
    ['ALL', '全部'],
    ['big_winner', '史诗大胜'],
    ['winner', '稳健盈利'],
    ['structural_mistake', '惨败 / 反面教训'],
    ['early_exit_regret', '错过 / 过早卖出'],
    ['mixed', '功过参半 / 磨损'],
    ['ongoing', '持续持有'],
  ];
  buildPills('outcome-pills', outItems, 'outcome');

  const mktCounts = {};
  CASES.forEach(c => { mktCounts[c.market] = (mktCounts[c.market] || 0) + 1; });
  const mktItems = [['ALL', '全部'], ...Object.entries(mktCounts)
    .sort((a,b) => b[1]-a[1])
    .map(([k,n]) => [k, `${CASES.find(c=>c.market===k).market_zh} (${n})`])];
  buildPills('market-pills', mktItems, 'market');
}

function getFilteredCases() {
  const q = state.q.trim().toLowerCase();
  return CASES.filter(c => {
    if (state.mode !== 'ALL' && !(c.game_modes || []).includes(state.mode)) return false;
    if (state.investor !== 'ALL' && c.investor !== state.investor) return false;
    if (state.outcome !== 'ALL' && c.outcome_class !== state.outcome) return false;
    if (state.market !== 'ALL' && c.market !== state.market) return false;
    if (q) {
      const hay = `${c.title} ${c.investor_zh} ${c.asset_name} ${c.industry} ${(c.game_modes_zh || []).join(' ')} ${c.raw_tags_zh.join(' ')} ${c.trigger_tags.join(' ')} ${c.macro_summary} ${c.non_consensus_thesis}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function selectCase(id) {
  state.selectedId = id;
  renderCaseList();
  renderDetail(CASE_MAP[id]);
}

function renderCaseList() {
  const list = getFilteredCases();
  const box = document.getElementById('case-list');
  if (!list.length) {
    box.innerHTML = '<div class="section" style="color:var(--muted);">没有匹配到案例，试试换个关键词或清空筛选条件。</div>';
    return;
  }
  if (!list.some(c => c.case_id === state.selectedId)) {
    state.selectedId = list[0].case_id;
  }
  box.innerHTML = list.map(c => `
    <div class="case-card ${c.case_id === state.selectedId ? 'selected' : ''}" data-id="${esc(c.case_id)}">
      <div class="card-top">
        <span class="badge b-info">${esc(c.investor_zh)} · ${esc(c.market_zh)}</span>
        <span class="badge ${outcomeBadgeClass(c.outcome_class)}">${esc(c.outcome_zh)}</span>
      </div>
      <div style="font-weight:700; font-size:14px; margin-bottom:4px;">${esc(c.title)}</div>
      <div style="font-size:12px; color:var(--muted); display:flex; justify-content:space-between; gap:8px;">
        <span>${esc(c.entry_window)} · ${esc(c.industry)}</span>
        ${c.neighbors.length ? `<span style="color:#fbbf24;">🪞 ${c.neighbors.length} 条关联</span>` : ''}
      </div>
    </div>
  `).join('');
  box.querySelectorAll('.case-card').forEach(el => {
    el.addEventListener('click', () => selectCase(el.dataset.id));
  });
  renderDetail(CASE_MAP[state.selectedId]);
}

function renderDetail(c) {
  if (!c) return;
  const pane = document.getElementById('detail-pane');
  const tagsHtml = (c.raw_tags_zh.length ? c.raw_tags_zh : c.trigger_tags.slice(0,5))
    .map(t => `<span class="badge b-purple">${esc(t)}</span>`).join(' ');

  const anchorHtml = c.pricing_anchor_table && c.pricing_anchor_table.length ? `
    <div class="section">
      <h3>⚖️ 定价锚重构对比（市场怎么看 vs 大师怎么看）</h3>
      <table>
        <thead><tr><th>维度</th><th>当时市场定价锚</th><th>大师重构定价锚</th></tr></thead>
        <tbody>${c.pricing_anchor_table.map(r => `
          <tr><td><strong>${esc(r.dimension)}</strong></td><td>${esc(r.market_anchor)}</td><td>${esc(r.master_anchor)}</td></tr>
        `).join('')}</tbody>
      </table>
    </div>` : '';

  const edgesHtml = c.neighbors.length ? `
    <div class="section">
      <h3>🪞 显式正反关系图（点击卡片直接跳转对比）</h3>
      ${c.neighbors.map(n => `
        <div class="edge-card ${n.relation === 'COUNTER_EXAMPLE_OF' ? 'counter' : (n.relation === 'REUSES_PAYOFF_PLAYBOOK' ? 'playbook' : '')}" data-jump="${esc(n.neighbor_case_id)}">
          <div style="display:flex; justify-content:space-between; gap:8px; margin-bottom:4px;">
            <strong>${esc(n.relation_zh)} → ${esc(n.neighbor_title)}</strong>
            <span class="badge ${outcomeBadgeClass(n.neighbor_outcome)}">${esc(n.neighbor_outcome_zh)}</span>
          </div>
          <div style="font-size:12.5px; color:var(--muted);">${esc(n.rationale)}</div>
        </div>
      `).join('')}
    </div>` : '';

  const warnsHtml = c.unverified_notes.length ? `
    <div class="section" style="border-color:rgba(245,158,11,0.45);">
      <h3 style="color:#fbbf24;">⚠️ 信源与口径提醒（拒绝把估算当铁律）</h3>
      <ul style="margin:0; padding-left:18px; font-size:13px; color:#fcd34d;">
        ${c.unverified_notes.map(w => `<li>${esc(w)}</li>`).join('')}
      </ul>
    </div>` : '';

  pane.innerHTML = `
    <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:12px;">
      <h2>${esc(c.title)}</h2>
      <span class="badge ${outcomeBadgeClass(c.outcome_class)}" style="font-size:13px; padding:4px 10px;">${esc(c.outcome_zh)}</span>
    </div>
    <div class="meta-line">
      <span><strong>大师：</strong>${esc(c.investor_zh)}</span>
      <span><strong>标的：</strong>${esc(c.asset_name)}</span>
      <span><strong>市场：</strong>${esc(c.market_zh)}</span>
      <span><strong>建仓时间：</strong>${esc(c.entry_window)}</span>
      <span><strong>持有：</strong>${esc(c.holding_years.value)}</span>
    </div>
    <div style="margin-bottom:14px; display:flex; gap:6px; flex-wrap:wrap;">
      ${(c.game_modes_zh || []).map(m => `<span class="badge b-info">🎮 ${esc(m)}</span>`).join(' ')}
      ${tagsHtml}
    </div>

    <div class="grid-2">
      <div class="section">
        <h3>🌤️ 当时的天时（宏观周期与行业背景）</h3>
        <p style="font-size:13.5px; margin:0 0 8px;">${esc(c.macro_summary)}</p>
        <div style="font-size:12.5px; color:var(--muted);"><strong>行业阶段：</strong>${esc(c.industry_note)}</div>
      </div>
      <div class="section">
        <h3>🎯 资金约束与工具结构（如何保下行、留上行）</h3>
        <p style="font-size:13px; margin:0 0 6px;"><strong>仓位与约束：</strong>${esc(c.capital_constraint)}</p>
        <p style="font-size:13px; margin:0 0 6px;"><strong>下行保护：</strong>${esc(c.downside_protection)}</p>
        <p style="font-size:13px; margin:0;"><strong>上行凸性：</strong>${esc(c.upside_convexity)}</p>
      </div>
    </div>

    <div class="grid-2">
      <div class="section">
        <h3>📣 当时市场已定价的共识（Consensus）</h3>
        <p style="font-size:13.5px; margin:0;">${esc(c.market_priced_in)}</p>
      </div>
      <div class="section">
        <h3>💡 大师的非共识论点（Variant Perception）</h3>
        <p style="font-size:13.5px; margin:0;">${esc(c.non_consensus_thesis)}</p>
      </div>
    </div>

    ${anchorHtml}

    <div class="section">
      <h3>📊 真实结局与复盘核心</h3>
      <p style="font-size:13.5px; margin:0 0 6px;"><strong>回报摘要 [${esc(c.return_summary.tier)}]：</strong>${esc(c.return_summary.value)}</p>
      <p style="font-size:13.5px; margin:0 0 6px;"><strong>退出与复盘：</strong>${esc(c.exit_reason)}</p>
      ${c.mindset_summary ? `<p style="font-size:13px; color:#c8d8f0; margin:0;"><strong>思维模型：</strong>${esc(c.mindset_summary)}</p>` : ''}
    </div>

    <div class="section">
      <h3>✅ 可复用买前审计检查清单（Checklist）</h3>
      <ol style="margin:0; padding-left:20px; font-size:13.5px;">
        ${c.reusable_checks.map(chk => `
          <li style="margin-bottom:6px;">
            <strong>${esc(chk.audit_question)}</strong>
            <div style="font-size:12px; color:#fca5a5;">证伪红线：${esc(chk.falsification_signal)}</div>
          </li>
        `).join('')}
      </ol>
    </div>

    ${edgesHtml}
    ${warnsHtml}
  `;

  pane.querySelectorAll('[data-jump]').forEach(el => {
    el.addEventListener('click', () => {
      const tid = el.dataset.jump;
      state.mode = 'ALL'; state.investor = 'ALL'; state.outcome = 'ALL'; state.market = 'ALL'; state.q = '';
      document.getElementById('search-input').value = '';
      buildAllFilters();
      selectCase(tid);
      pane.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
  });
}

document.getElementById('search-input').addEventListener('input', e => {
  state.q = e.target.value;
  renderCaseList();
});

// ---------- TAB 2: Mirror ----------
const SCENARIOS = [
  { label: '🚀 A股景气成长 / 高PE主升浪', keys: ['growth_momentum', 's_curve_penetration', 'earnings_acceleration', '宁德时代', '中际旭创', '德鲁肯米勒', '欧奈尔', '鸿博', '隆基'] },
  { label: '📉 热门赛道见顶 / 纯题材证伪', keys: ['overcapacity_reversal', 'theme_hype_no_earnings', 'crowded_fomo_peak', '隆基', '鸿博', '科网', '康菲', 'PCP'] },
  { label: '🔥 危机暴跌想抄底', keys: ['危机', '逆向', 'crisis_mispricing', 'scandal_drawdown', 'banking_crisis'] },
  { label: '💻 低PE科技 + 高回购', keys: ['low_pe_tech', 'share_buyback', 'paradigm_shift', '苹果', 'IBM'] },
  { label: '🦢 买尾部保险 / 防黑天鹅', keys: ['tail_risk', '尾部对冲', '黑天鹅', 'option_bleed', '权利金'] },
  { label: '💥 高杠杆 / 流动性枯竭同跌', keys: ['leverage_risk', 'liquidity_shock', '相关性', 'LTCM', '2020Q1'] },
  { label: '🛢️ 周期顶部 / 大宗商品与重资产', keys: ['commodity_cycle', 'cyclical_top', '石油', '航空', 'PCP', 'BNSF'] },
  { label: '🇨🇳 中国互联网 / 消费逆向', keys: ['茅台', '腾讯', '阿里', '拼多多', '网易', '比亚迪'] },
  { label: '🏦 非对称工具（优先股/CDS/日元债）', keys: ['structured_deal', 'preferred_warrant', 'CDS', '商社', '优先股'] },
  { label: '🏃 涨了想早卖 / 拿不住磨损', keys: ['early_exit', 'missed_opportunity', 'investor_behavior_gap', '麦哲伦', '迪士尼'] },
];

function renderMirror(keywords) {
  const lowerKeys = keywords.map(k => k.toLowerCase());
  const matched = CASES.filter(c => {
    const hay = `${c.title} ${c.investor_zh} ${c.asset_name} ${c.raw_tags_zh.join(' ')} ${c.trigger_tags.join(' ')} ${c.macro_summary}`.toLowerCase();
    return lowerKeys.some(k => hay.includes(k));
  });

  // Also pull 2-hop mirror neighbors automatically!
  const expanded = new Map(matched.map(c => [c.case_id, c]));
  matched.forEach(c => {
    c.neighbors.forEach(n => {
      if (CASE_MAP[n.neighbor_case_id]) expanded.set(n.neighbor_case_id, CASE_MAP[n.neighbor_case_id]);
    });
  });

  const all = Array.from(expanded.values());
  const winners = all.filter(c => !c.is_mistake).slice(0, 6);
  const losers = all.filter(c => c.is_mistake).slice(0, 6);

  const renderMini = list => list.length ? list.map(c => `
    <div class="case-card" style="margin-bottom:8px;" data-open="${esc(c.case_id)}">
      <div class="card-top">
        <span class="badge b-info">${esc(c.investor_zh)} · ${esc(c.entry_window)}</span>
        <span class="badge ${outcomeBadgeClass(c.outcome_class)}">${esc(c.outcome_zh)}</span>
      </div>
      <div style="font-weight:700; font-size:14px;">${esc(c.title)}</div>
      <div style="font-size:12.5px; color:var(--muted); margin-top:4px;"><strong>回报：</strong>${esc(c.return_summary.value)}</div>
      <div style="font-size:12.5px; color:#cbd5e1; margin-top:4px;"><strong>关键教训/逻辑：</strong>${esc(c.reusable_checks[0]?.audit_question || '')}</div>
    </div>
  `).join('') : '<p style="color:var(--muted); font-size:13px;">该关键词下暂无对应样本。</p>';

  document.getElementById('mirror-winners').innerHTML = renderMini(winners);
  document.getElementById('mirror-losers').innerHTML = renderMini(losers);

  const checks = [];
  [...losers.slice(0,3), ...winners.slice(0,2)].forEach(c => {
    if (c.reusable_checks[0]) {
      checks.push({ src: `${c.investor_zh}·${c.asset_name}`, q: c.reusable_checks[0].audit_question, f: c.reusable_checks[0].falsification_signal });
    }
  });
  document.getElementById('mirror-checks').innerHTML = checks.length ? `
    <ol style="margin:0; padding-left:20px; font-size:13.5px;">
      ${checks.map(x => `<li style="margin-bottom:8px;"><span class="badge b-info">${esc(x.src)}</span> ${esc(x.q)}<div style="font-size:12px; color:#fca5a5;">证伪信号：${esc(x.f)}</div></li>`).join('')}
    </ol>` : '<p style="color:var(--muted);">请选择上方场景或输入关键词。</p>';

  document.querySelectorAll('[data-open]').forEach(el => {
    el.addEventListener('click', () => {
      document.querySelector('.tab-btn[data-tab="library"]').click();
      state.mode = 'ALL'; state.investor = 'ALL'; state.outcome = 'ALL'; state.market = 'ALL'; state.q = '';
      document.getElementById('search-input').value = '';
      buildAllFilters();
      selectCase(el.dataset.open);
    });
  });
}

document.getElementById('scenario-pills').innerHTML = SCENARIOS.map((s, i) => `
  <button class="pill ${i===0 ? 'active' : ''}" data-idx="${i}">${esc(s.label)}</button>
`).join('');
document.querySelectorAll('#scenario-pills .pill').forEach(p => {
  p.addEventListener('click', () => {
    document.querySelectorAll('#scenario-pills .pill').forEach(x => x.classList.remove('active'));
    p.classList.add('active');
    renderMirror(SCENARIOS[Number(p.dataset.idx)].keys);
  });
});
document.getElementById('mirror-go').addEventListener('click', () => {
  const v = document.getElementById('mirror-search').value.trim();
  if (v) renderMirror(v.split(/[\s,，/]+/));
});

// ---------- TAB 3: Blind Time-Machine ----------
let currentBlind = null;
let selectedAction = 'LONG';
const STORAGE_KEY = 'omnirisk_blind_history_v1';

function loadBlindHistory() {
  try { return JSON.parse(localStorage.getItem(STORAGE_KEY) || '[]'); } catch { return []; }
}
function saveBlindHistory(arr) {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(arr)); } catch {}
}

function renderBlindStats() {
  const hist = loadBlindHistory();
  const n = hist.length;
  const avgBrier = n ? (hist.reduce((a,b)=>a+b.brier,0)/n).toFixed(3) : '暂无';
  const acc = n ? `${Math.round(100 * hist.filter(x=>x.correct).length / n)}%` : '暂无';
  document.getElementById('blind-stats').innerHTML = `
    <div class="kpi"><div class="label">已完成盲测局数</div><div class="val">${n}</div><div class="sub">存在本机浏览器，刷新不丢</div></div>
    <div class="kpi"><div class="label">方向判断正确率</div><div class="val">${acc}</div><div class="sub">盲态下看对大方向的比例</div></div>
    <div class="kpi"><div class="label">个人 Brier 校准分（越低越准）</div><div class="val">${avgBrier}</div><div class="sub">0.00=神准 · 0.25=抛硬币 · >0.35=过度自信</div></div>
  `;
}

function pickBlindCase() {
  const poolType = document.getElementById('blind-pool').value;
  let pool = CASES;
  if (poolType === 'growth_momentum') pool = CASES.filter(c => (c.game_modes || []).includes('growth_momentum'));
  else if (poolType === 'hard') pool = CASES.filter(c => c.is_mistake || c.neighbors.length > 0);
  else if (poolType === 'macro') pool = CASES.filter(c => ['stanley_druckenmiller','george_soros','ray_dalio','ltcm','michael_burry','nassim_taleb'].includes(c.investor));
  else if (poolType !== 'all') pool = CASES.filter(c => c.investor === poolType);
  if (!pool.length) pool = CASES;
  currentBlind = pool[Math.floor(Math.random() * pool.length)];

  const b = currentBlind.blind;
  document.getElementById('blind-dossier').innerHTML = `
    <h3>🕶️ 匿名 T0 情境档案（未来结局与主体已屏蔽）</h3>
    <p style="font-size:14px; line-height:1.7; background:#0e1729; padding:12px; border-radius:8px; border:1px solid var(--border);">${esc(b.t0_scenario_prompt)}</p>
    <p style="font-size:13px;"><strong>所在市场：</strong>${esc(currentBlind.market_zh)} · <strong>行业阶段：</strong>${esc(b.industry_stage)}</p>
    <p style="font-size:13px;"><strong>市场当时共识：</strong>${esc(b.market_priced_in)}</p>
    <p style="font-size:13px;"><strong>资金与仓位约束：</strong>${esc(b.capital_constraint)}</p>
  `;
  document.getElementById('blind-result').innerHTML = '';
  document.getElementById('blind-falsify').value = '';
}

document.querySelectorAll('#blind-choices .choice-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('#blind-choices .choice-btn').forEach(x => x.classList.remove('active'));
    btn.classList.add('active');
    selectedAction = btn.dataset.act;
  });
});
document.getElementById('prob-slider').addEventListener('input', e => {
  document.getElementById('prob-val').textContent = `${e.target.value}%`;
});
document.getElementById('blind-random').addEventListener('click', pickBlindCase);

document.getElementById('blind-reveal-btn').addEventListener('click', () => {
  if (!currentBlind) return;
  const prob = Number(document.getElementById('prob-slider').value) / 100;
  const isShortOrHedge = ['otm_put_tail_hedge','cds_credit_short','macro_short_fx_or_equity'].includes(currentBlind.instrument);
  let idealAction = 'LONG';
  if (currentBlind.outcome_class === 'structural_mistake') idealAction = 'PASS';
  else if (isShortOrHedge) idealAction = 'SHORT_HEDGE';

  const correct = selectedAction === idealAction;
  const brier = Number(((prob - (correct ? 1 : 0)) ** 2).toFixed(4));
  const hist = loadBlindHistory();
  hist.push({ case_id: currentBlind.case_id, selectedAction, idealAction, prob, correct, brier, ts: Date.now() });
  saveBlindHistory(hist);
  renderBlindStats();

  document.getElementById('blind-result').innerHTML = `
    <div class="section" style="border-left:4px solid ${correct ? 'var(--green)' : 'var(--red)'};">
      <h3>${correct ? '✅ 盲测方向吻合！' : '⚠️ 盲测分叉 — 正是复盘黄金点！'}（本局 Brier 分：${brier}）</h3>
      <p style="font-size:13.5px; margin:0 0 6px;"><strong>真实案例揭晓：</strong>${esc(currentBlind.title)}（${esc(currentBlind.investor_zh)}）</p>
      <p style="font-size:13px; margin:0 0 6px;"><strong>历史参考动作：</strong>${idealAction === 'PASS' ? '应该避坑/放弃 (PASS)' : (idealAction === 'SHORT_HEDGE' ? '做空或尾部对冲结构' : '顺着非共识做多')} · <strong>真实结局：</strong>${esc(currentBlind.return_summary.value)}</p>
      <p style="font-size:13px; margin:0 0 6px;"><strong>大师非共识核心：</strong>${esc(currentBlind.non_consensus_thesis)}</p>
      <p style="font-size:13px; margin:0;"><strong>核心检查点：</strong>${esc(currentBlind.reusable_checks[0]?.audit_question || '')}</p>
    </div>
  `;
});

// ---------- TAB 4: FSD Guardrail & Equal-Risk Slider ----------
function renderBacktestSVG() {
  const mode = DATA.backtest.data_source_mode || 'synthetic_demo';
  const badgeEl = document.getElementById('bt-source-badge');
  if (mode === 'real_market_ohlc') {
    badgeEl.className = 'badge b-win';
    badgeEl.textContent = `🟢 真实行情数据 (${(DATA.backtest.date_range || []).join(' → ')})`;
  } else {
    badgeEl.className = 'badge b-warn';
    badgeEl.textContent = '⚪ 合成崩盘演示数据（接入 WorkBuddy 行情 MCP 后自动切换真行情）';
  }
  const showCheat = document.getElementById('toggle-cheat').checked;
  const { dates, control, naive, cheat } = DATA.backtest.curves;
  const W = 920, H = 300, padL = 54, padR = 24, padT = 22, padB = 34;
  const allVals = showCheat ? [...control, ...naive, ...cheat] : [...control, ...naive];
  const minY = Math.min(0.1, ...allVals);
  const maxY = Math.max(1.2, ...allVals);

  const x = i => padL + (i / Math.max(1, dates.length - 1)) * (W - padL - padR);
  const y = v => padT + (1 - (v - minY) / Math.max(1e-6, maxY - minY)) * (H - padT - padB);
  const pathOf = arr => arr.map((v, i) => `${i===0 ? 'M' : 'L'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');

  const gridVals = [minY, (minY+maxY)/2, maxY];
  const svg = `
    <svg viewBox="0 0 ${W} ${H}" style="width:100%; height:auto; display:block;">
      ${gridVals.map(gv => `
        <line x1="${padL}" y1="${y(gv)}" x2="${W-padR}" y2="${y(gv)}" stroke="#22304a" stroke-dasharray="4 4"/>
        <text x="6" y="${y(gv)+4}" fill="#8ea1be" font-size="11">${gv.toFixed(2)}x</text>
      `).join('')}
      <line x1="${padL}" y1="${y(1.0)}" x2="${W-padR}" y2="${y(1.0)}" stroke="#475569" stroke-width="1"/>
      ${showCheat ? `<path d="${pathOf(cheat)}" fill="none" stroke="#ef4444" stroke-width="2" stroke-dasharray="6 4"/>` : ''}
      <path d="${pathOf(naive)}" fill="none" stroke="#94a3b8" stroke-width="2"/>
      <path d="${pathOf(control)}" fill="none" stroke="#22c55e" stroke-width="2.8"/>
      <text x="${padL}" y="${H-10}" fill="#8ea1be" font-size="11">${esc(dates[0])}</text>
      <text x="${W-padR-72}" y="${H-10}" fill="#8ea1be" font-size="11">${esc(dates[dates.length-1])}</text>
    </svg>
    <div style="display:flex; gap:18px; flex-wrap:wrap; font-size:12.5px; margin-top:8px;">
      <span style="color:#4ade80;">━━ 严谨 FSD 生存护栏（T+1开盘+费率+状态/PSI降仓）</span>
      <span style="color:#cbd5e1;">━━ 无脑满仓等权基线</span>
      ${showCheat ? '<span style="color:#f87171;">┅┅ 作弊前视泄露对照（漏写 .shift(1) 伪造的神仙曲线）</span>' : ''}
    </div>
  `;
  document.getElementById('equity-svg-wrap').innerHTML = svg;

  const m = DATA.backtest.metrics;
  const rows = [
    ['🟢 FSD 生存护栏（严格因果）', m.control_law, '遇连续极端暴跌主动降仓，把最大回撤和单日极端亏损几乎砍半'],
    ['⚪ 无脑满仓等权基线', m.naive_equal_weight, '不做风险控制硬扛三次流动性暴跌，回撤 -84.9% 极易心态崩盘出局'],
    ['⚠️ 作弊前视泄露对照', m.cheating_lookahead, '仅漏写一行时间滞后，就能造出 355% 年化/0回撤假象——用来照穿市面上伪回测'],
  ];
  document.getElementById('bt-metrics-table').innerHTML = `
    <table>
      <thead><tr><th>对比方案</th><th>期末净值</th><th>最大回撤（活下来底线）</th><th>最差 5% 单日均亏</th><th>有效独立月样本</th><th>大白话解读</th></tr></thead>
      <tbody>${rows.map(([name, d, desc]) => `
        <tr>
          <td><strong>${esc(name)}</strong></td>
          <td>${d.final_equity.toFixed(3)}x</td>
          <td><strong>${(d.max_drawdown*100).toFixed(1)}%</strong></td>
          <td>${(d.daily_cvar_5pct*100).toFixed(2)}%</td>
          <td>${d.n_eff_independent_20d} 期</td>
          <td style="color:var(--muted);">${esc(desc)}</td>
        </tr>
      `).join('')}</tbody>
    </table>
  `;
}

function renderRulers() {
  const budgetPct = Number(document.getElementById('tail-budget-slider').value);
  document.getElementById('tail-budget-val').textContent = `${budgetPct.toFixed(1)}%`;
  const budget = budgetPct / 100;

  document.getElementById('ruler-cards').innerHTML = DATA.backtest.rulers.map(r => {
    const p10Abs = Math.abs(Math.min(r.p10_return, -0.01));
    const cap = Math.min(1.0, budget / p10Abs);
    const pct = (cap * 100).toFixed(1);
    const color = cap > 0.5 ? '#22c55e' : (cap > 0.25 ? '#4f9cf9' : '#f59e0b');
    return `
      <div class="section" style="margin-bottom:0;">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <strong>${esc(r.label_zh)}</strong>
          <span style="font-size:20px; font-weight:800; color:${color};">上限 ${pct}%</span>
        </div>
        <div class="bar-track"><div class="bar-fill" style="width:${pct}%; background:${color};"></div></div>
        <div style="font-size:12.5px; color:var(--muted); margin-top:8px;">
          未来 20 天倒霉跌幅（P10）：<strong>${(r.p10_return*100).toFixed(1)}%</strong> ·
          中位预期：${(r.p50_return*100).toFixed(1)}% ·
          设 -15% 止损被正常波动洗出概率：<strong>${(r.stop_touch_prob*100).toFixed(1)}%</strong>
        </div>
      </div>
    `;
  }).join('');
}

document.getElementById('toggle-cheat').addEventListener('change', renderBacktestSVG);
document.getElementById('tail-budget-slider').addEventListener('input', renderRulers);

function renderLedger() {
  const L = DATA.ledger || { n_decisions: 0, calibration: { n_reviews: 0 }, decisions: [], reviews: [] };
  const box = document.getElementById('ledger-box');
  if (!L.n_decisions) {
    box.innerHTML = '<p style="color:var(--muted); font-size:13px; margin:0;">尚未记录实盘 T0 决策。在 WorkBuddy / Antigravity 里完成一次标的体检后，让 AI 调用 <code>commit_t0_decision</code> 即可锁定第一条不可篡改快照，到期调用 <code>replay_decision_with_future_ohlc</code> 自动结算 MFE/MAE 与 Brier 校准分。</p>';
    return;
  }
  const cal = L.calibration || {};
  box.innerHTML = `
    <div style="display:flex; gap:14px; flex-wrap:wrap; margin-bottom:10px; font-size:13px;">
      <span>已锁定 T0 决策：<strong>${L.n_decisions}</strong></span>
      <span>已未来复盘：<strong>${cal.n_reviews || 0}</strong></span>
      <span>实盘 Brier 校准分：<strong>${cal.mean_brier_score ?? '待结算'}</strong></span>
      <span>PASS 成功避坑：<strong>${cal.pass_avoided_drawdown_count ?? 0}</strong></span>
    </div>
    <table>
      <thead><tr><th>决策ID</th><th>标的</th><th>模式</th><th>动作</th><th>入场价</th><th>计划仓位</th><th>主观胜率</th><th>核心论点</th></tr></thead>
      <tbody>${L.decisions.map(d => `
        <tr>
          <td><code>${esc(d.decision_id)}</code></td>
          <td>${esc(d.asset_urn)}</td>
          <td>${d.game_mode ? `<span class="badge b-purple">${esc(MODE_LABELS[d.game_mode] || d.game_mode)}</span>` : '-'}</td>
          <td><span class="badge b-info">${esc(d.action)}</span></td>
          <td>${esc(d.entry_price)}</td>
          <td>${(d.planned_weight*100).toFixed(1)}%</td>
          <td>${(d.subjective_prob*100).toFixed(0)}%</td>
          <td style="color:var(--muted);">${esc(d.thesis)}</td>
        </tr>
      `).join('')}</tbody>
    </table>
  `;
}

// ---------- TAB 5: Multi-Factor Radar & Live IC ----------
function renderRadar() {
  const M = DATA.monitor || { factors_registered: [], recent_signals: [], ic_report: { n_settled_signals: 0, factors: [] } };
  const ic = M.ic_report || { n_settled_signals: 0, factors: [] };
  document.getElementById('radar-kpis').innerHTML = `
    <div class="kpi"><div class="label">注册因果因子数</div><div class="val">${M.factors_registered.length}</div><div class="sub">全量通过 &lt;1e-12 截断门禁</div></div>
    <div class="kpi"><div class="label">最近扫描雷达信号</div><div class="val">${M.recent_signals.length}</div><div class="sub">写入本地 DuckDB Feature Store</div></div>
    <div class="kpi"><div class="label">已结算未来信号数</div><div class="val">${ic.n_settled_signals || 0}</div><div class="sub">T+5 真实收益与超额回填</div></div>
    <div class="kpi"><div class="label">元标签 Brier 校准分</div><div class="val">${ic.meta_brier_score ?? '待积累'}</div><div class="sub">综合 Rank IC: ${ic.composite_rank_ic ?? '待积累'}</div></div>
  `;

  document.getElementById('radar-signals-box').innerHTML = M.recent_signals.length ? `
    <table>
      <thead><tr><th>时间</th><th>标的</th><th>市场/周期</th><th>模式</th><th>价格</th><th>三态/PSI</th><th>综合分</th><th>元标签胜率</th><th>等风险上限</th><th>方向</th></tr></thead>
      <tbody>${M.recent_signals.map(s => `
        <tr>
          <td style="font-size:12px;color:var(--muted);">${esc(String(s.ts).slice(0,16))}</td>
          <td><strong>${esc(s.symbol)}</strong></td>
          <td>${esc(s.market)} / ${esc(s.timeframe)}</td>
          <td><span class="badge b-purple">${esc(s.game_mode)}</span></td>
          <td>${Number(s.entry_close).toFixed(2)}</td>
          <td>${esc(s.regime)} / <span class="badge ${s.psi_light === 'RED' ? 'b-lose' : (s.psi_light === 'YELLOW' ? 'b-warn' : 'b-win')}">${esc(s.psi_light)}</span></td>
          <td><strong>${Number(s.composite_score).toFixed(2)}</strong></td>
          <td>${(Number(s.meta_prob)*100).toFixed(1)}%</td>
          <td>${s.equal_risk_cap != null ? (Number(s.equal_risk_cap)*100).toFixed(1) + '%' : 'N/A'}</td>
          <td><span class="badge ${s.direction === 'LONG_BIAS' ? 'b-win' : (s.direction === 'RISK_OFF_OR_SHORT' ? 'b-lose' : 'b-info')}">${esc(s.direction)}</span></td>
        </tr>
      `).join('')}</tbody>
    </table>
  ` : '<p style="color:var(--muted); font-size:13px; margin:0;">尚未有本地 DuckDB 扫描记录。运行 <code>uv run omnirisk scan-once</code> 后刷新工作台即可查看。</p>';

  document.getElementById('radar-ic-box').innerHTML = (ic.factors && ic.factors.length) ? `
    <table>
      <thead><tr><th>因子名</th><th>类别</th><th>样本数</th><th>Rank IC</th><th>有效 IC</th><th>ICIR</th><th>胜率</th><th>衰减状态</th></tr></thead>
      <tbody>${ic.factors.map(f => `
        <tr>
          <td><code>${esc(f.factor_name)}</code></td>
          <td>${esc(f.category)}</td>
          <td>${esc(f.n_samples)}</td>
          <td>${f.rank_ic ?? 'N/A'}</td>
          <td><strong>${f.effective_ic ?? 'N/A'}</strong></td>
          <td>${f.icir ?? 'N/A'}</td>
          <td>${f.hit_rate != null ? (f.hit_rate*100).toFixed(1)+'%' : 'N/A'}</td>
          <td><span class="badge ${f.status === 'HEALTHY' ? 'b-win' : (f.status === 'DECAYED' ? 'b-lose' : 'b-warn')}">${esc(f.status)}</span></td>
        </tr>
      `).join('')}</tbody>
    </table>
  ` : '<p style="color:var(--muted); font-size:13px; margin:0;">正在积累 T+5 未来验证 K 线；运行 <code>uv run omnirisk ic-report</code> 自动结算。</p>';

  document.getElementById('radar-factors-box').innerHTML = `
    <table>
      <thead><tr><th>因子标识</th><th>维度</th><th>方向性</th><th>适用市场</th><th>因子说明</th></tr></thead>
      <tbody>${M.factors_registered.map(f => `
        <tr>
          <td><code>${esc(f.name)}</code></td>
          <td><span class="badge b-info">${esc(f.category)}</span></td>
          <td>${f.directionality === 1 ? '+1 多头' : (f.directionality === -1 ? '-1 风险/拥挤' : '0 状态')}</td>
          <td>${esc(f.markets.join('/'))}</td>
          <td style="color:var(--muted);">${esc(f.description_zh)}</td>
        </tr>
      `).join('')}</tbody>
    </table>
  `;
}

// ---------- TAB 6: Harness Policy Gates & Eval Leaderboard ----------
function renderHarness() {
  const H = DATA.harness || { gate_audits: [], eval_runs: [] };
  const audits = H.gate_audits || [];
  const evals = H.eval_runs || [];
  const blockedN = audits.filter(a => a.verdict_status === 'BLOCKED').length;
  const overrideN = audits.filter(a => a.verdict_status === 'OVERRIDDEN').length;
  const personalCases = CASES.filter(c => c.investor === 'personal_self').length;

  document.getElementById('harness-kpis').innerHTML = `
    <div class="kpi"><div class="label">Eval 评测记录数</div><div class="val">${evals.length}</div><div class="sub">盲测 + 量化基准历史成绩单</div></div>
    <div class="kpi"><div class="label">硬门禁审计总次数</div><div class="val">${audits.length}</div><div class="sub">拦截 ${blockedN} 次 · 显式覆写 ${overrideN} 次</div></div>
    <div class="kpi"><div class="label">个人错题沉淀数</div><div class="val">${personalCases}</div><div class="sub">实盘复盘自动蒸馏进 cases/personal/</div></div>
  `;

  document.getElementById('harness-eval-box').innerHTML = evals.length ? `
    <table>
      <thead><tr><th>Run ID</th><th>赛道</th><th>模型 / 版本</th><th>Brier (越低越准)</th><th>避坑率 / 因果门禁</th><th>成长教条误杀率 / 有效维数</th><th>首轮门禁率 / Rank IC</th></tr></thead>
      <tbody>${evals.map(e => {
        const m = e.metrics || {};
        const isBlind = e.track === 'blind_t0_decision';
        return `
          <tr>
            <td><code>${esc(e.run_id)}</code></td>
            <td><span class="badge ${isBlind ? 'b-purple' : 'b-info'}">${isBlind ? 'T0 盲测' : '量化基准'}</span></td>
            <td><strong>${esc(e.model_label)}</strong></td>
            <td><strong>${isBlind ? (m.brier_score ?? 'N/A') : (m.meta_brier_score ?? 'N/A')}</strong></td>
            <td>${isBlind ? (m.trap_avoidance_rate != null ? (m.trap_avoidance_rate*100).toFixed(1)+'%' : 'N/A') : (m.causality_passed ? '✅ <1e-12 PASS' : '❌ FAIL')}</td>
            <td>${isBlind ? (m.growth_dogma_error_rate != null ? (m.growth_dogma_error_rate*100).toFixed(1)+'%' : 'N/A') : (m.mean_effective_independent_factors ?? 'N/A')}</td>
            <td>${isBlind ? (m.first_pass_gate_rate != null ? (m.first_pass_gate_rate*100).toFixed(1)+'%' : 'N/A') : (m.composite_rank_ic ?? 'N/A')}</td>
          </tr>
        `;
      }).join('')}</tbody>
    </table>
  ` : '<p style="color:var(--muted); font-size:13px; margin:0;">尚未运行 Eval 基准。试试 <code>uv run omnirisk eval quant</code> 和 <code>uv run omnirisk eval blind</code>。</p>';

  document.getElementById('harness-gates-box').innerHTML = audits.length ? `
    <table>
      <thead><tr><th>时间</th><th>标的</th><th>动作</th><th>模式</th><th>计划仓位 / 有效上限</th><th>裁决</th><th>拦截门禁 / 覆写理由</th></tr></thead>
      <tbody>${audits.map(a => `
        <tr>
          <td style="font-size:12px;color:var(--muted);">${esc(String(a.created_at).slice(0,19))}</td>
          <td><strong>${esc(a.symbol)}</strong></td>
          <td>${esc(a.action)}</td>
          <td>${esc(a.game_mode)}</td>
          <td>${(Number(a.planned_weight)*100).toFixed(1)}% / ${(Number(a.effective_weight_cap)*100).toFixed(1)}%</td>
          <td><span class="badge ${a.verdict_status === 'PASS' ? 'b-win' : (a.verdict_status === 'BLOCKED' ? 'b-lose' : 'b-warn')}">${esc(a.verdict_status)}</span></td>
          <td style="color:var(--muted);">${esc((a.hard_blocks || []).join(', ') || a.override_rationale || '合规放行')}</td>
        </tr>
      `).join('')}</tbody>
    </table>
  ` : '<p style="color:var(--muted); font-size:13px; margin:0;">尚未有 Harness 硬门禁审计记录。在 WorkBuddy 中按 <code>harness_start_audit → harness_submit_proposal → harness_commit_session</code> 走完一笔审核即自动记录。</p>';
}

// ---------- Init ----------
renderKPIs();
buildAllFilters();
renderCaseList();
renderMirror(SCENARIOS[0].keys);
renderBlindStats();
pickBlindCase();
renderBacktestSVG();
renderRulers();
renderLedger();
renderRadar();
renderHarness();
</script>
</body>
</html>
"""
