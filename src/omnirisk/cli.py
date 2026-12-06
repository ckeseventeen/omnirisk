"""OmniRisk CLI: validate case graph, 2-hop counter-example query, blind replay, backtest demo & MCP."""

from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path

import pandas as pd
from rich.console import Console
from rich.markup import escape as rich_escape
from rich.panel import Panel
from rich.table import Table

from omnirisk.backtest.engine import (
    generate_synthetic_three_market_panel,
    run_counterfactual_backtest,
)
from omnirisk.control.regime_psi import compute_risk_ruler, compute_stress_correlations
from omnirisk.factors.registry import list_factors
from omnirisk.graph import CaseGraphError, CaseGraphIndex, load_cases
from omnirisk.harness.eval_runner import (
    compare_eval_runs,
    export_blind_eval_packet,
    run_blind_eval,
    run_quant_eval,
)
from omnirisk.harness.workflow import DEFAULT_HARNESS_DB, HarnessSessionStore
from omnirisk.ingest import ingest_master_corpus
from omnirisk.monitor.notifier import format_decision_packet_text
from omnirisk.monitor.runner import run_scan_once, run_watch_loop
from omnirisk.monitor.telemetry import compute_factor_ic_report, settle_pending_signals
from omnirisk.replay import build_blind_t0_dossier, reveal_blind_case
from omnirisk.store.feature_store import DuckDBFeatureStore
from omnirisk.web import generate_workbench_html

DEFAULT_CASES_DIR = Path(__file__).resolve().parents[2] / "cases"
console = Console()


def _resolve_cases_dir(arg_dir: str | None) -> Path:
    if arg_dir:
        return Path(arg_dir).expanduser().resolve()
    cwd_cases = Path.cwd() / "cases"
    if cwd_cases.exists():
        return cwd_cases
    return DEFAULT_CASES_DIR


def cmd_validate(args: argparse.Namespace) -> int:
    cases_dir = _resolve_cases_dir(args.cases_dir)
    db_path = Path(args.db).expanduser().resolve() if args.db else cases_dir.parent / ".omnirisk" / "case_graph.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        cases = load_cases(cases_dir)
    except CaseGraphError as exc:
        console.print(Panel(str(exc), title="❌ Schema / Graph Validation Failed", border_style="red"))
        return 1

    idx = CaseGraphIndex(db_path)
    try:
        idx.rebuild_from_cases(cases)
        audit = idx.audit_gaps()
    finally:
        idx.close()

    table = Table(title=f"✅ OmniRisk Case Graph Validated ({audit['total_cases']} cases, {audit['total_edges']} edges)")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="bold")
    table.add_row("Cases Directory", str(cases_dir))
    table.add_row("Compiled SQLite Graph", str(db_path))
    table.add_row("Claim Tiers", str(audit["claim_tier_counts"]))
    table.add_row("Disputed Claims Preserved", str(audit["disputed_claims_count"]))
    table.add_row("Unverified Claims Flagged", str(audit["unverified_claims_count"]))
    table.add_row("Macro Regime TODO Enrich", str(audit["macro_todo_enrich_count"]))
    console.print(table)
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    cases_dir = _resolve_cases_dir(args.cases_dir)
    cases = load_cases(cases_dir)
    idx = CaseGraphIndex(":memory:")
    try:
        idx.rebuild_from_cases(cases)
        tags = [t.strip() for t in args.tags.split(",") if t.strip()] if args.tags else None
        res = idx.query_with_counterexamples(
            tags=tags,
            failure_mode=args.failure,
            instrument=args.instrument,
            keyword=args.keyword,
            game_mode=args.mode,
            limit=args.limit,
        )
    finally:
        idx.close()

    t1 = Table(title="🔎 Hop 1: Direct Structured Matches")
    t1.add_column("Case ID", style="cyan")
    t1.add_column("Title")
    t1.add_column("Outcome", style="magenta")
    t1.add_column("Match Reasons")
    for h in res["hop1_matches"]:
        t1.add_row(h["case_id"], h["title"], h["outcome_class"], "; ".join(h["match_reasons"]))
    console.print(t1)

    if res["hop2_counter_examples"]:
        t2 = Table(title="🪞 Hop 2: Mandatory Counter-Examples & Contrasts")
        t2.add_column("From", style="cyan")
        t2.add_column("Edge", style="yellow")
        t2.add_column("Mirror Case", style="red")
        t2.add_column("Rationale")
        for c in res["hop2_counter_examples"]:
            t2.add_row(
                c["from_case"],
                c["relation"],
                f"{c['counter_case_id']} ({c['counter_outcome']})",
                c["rationale"],
            )
        console.print(t2)

    for h in res["hop1_matches"]:
        checks = "\n".join(
            f"- {rich_escape('[' + chk['id'] + ']')} {rich_escape(chk['audit_question'])}\n  证伪信号: {rich_escape(chk['falsification_signal'])}"
            for chk in h["reusable_checks"]
        )
        warns = (
            "\n[yellow]信源警示:[/yellow] "
            + " | ".join(rich_escape(w) for w in h["provenance_warnings"])
            if h["provenance_warnings"]
            else ""
        )
        console.print(
            Panel(
                f"[bold]市场共识:[/bold] {rich_escape(h['consensus_vs_variant']['market_priced_in'])}\n"
                f"[bold]非共识论点:[/bold] {rich_escape(h['consensus_vs_variant']['non_consensus_thesis'])}\n"
                f"[bold]工具下行保护:[/bold] {rich_escape(h['payoff_structure']['downside_protection'])}\n"
                f"[bold]审计检查点:[/bold]\n{checks}{warns}",
                title=f"📌 {rich_escape(h['case_id'])} · {rich_escape(h['title'])}",
                border_style="blue",
            )
        )
    return 0


def cmd_blind(args: argparse.Namespace) -> int:
    cases_dir = _resolve_cases_dir(args.cases_dir)
    cases = load_cases(cases_dir)
    case_map = {c.case_id: c for c in cases}

    target_id = args.case or cases[0].case_id
    if target_id not in case_map:
        console.print(f"[red]Case '{target_id}' not found.[/red] Available: {', '.join(case_map)}")
        return 1

    case = case_map[target_id]
    dossier = build_blind_t0_dossier(case)
    facts_lines = "\n".join(
        f"  • {k}: {v['value']} {v['unit'] or ''} \\[{v['tier']}]"
        + (f" (冲突口径: {v['alternatives']})" if v["alternatives"] else "")
        for k, v in dossier["t0_micro_facts"].items()
    )
    console.print(
        Panel(
            f"[bold]情境速览:[/bold] {dossier['t0_scenario_prompt']}\n\n"
            f"[bold]行业阶段:[/bold] {dossier['industry_stage']} — {dossier['industry_note']}\n"
            f"[bold]宏观状态 ({dossier['macro_regime_status']}):[/bold] {dossier['macro_context']}\n"
            f"[bold]被迫卖方:[/bold] {dossier['forced_sellers']}\n"
            f"[bold]市场已定价共识:[/bold] {dossier['market_priced_in']}\n"
            f"[bold]资金约束:[/bold] {dossier['capital_constraint']}\n"
            f"[bold]T0 微观事实:[/bold]\n{facts_lines}",
            title="🕶️ T0 Blind Time-Machine Dossier (未来结局已隐藏)",
            border_style="cyan",
        )
    )

    if args.reveal:
        rev = reveal_blind_case(case)
        checks_str = "\n".join(
            f"  • {c['audit_question']}\n    证伪: {c['falsification_signal']}"
            for c in rev["reusable_checks"]
        )
        console.print(
            Panel(
                f"[bold]真实案例:[/bold] {rev['title']} ({rev['investor']})\n"
                f"[bold]结果分类:[/bold] {rev['outcome_class']} | 退出类型: {rev['outcome_and_failure']['exit_type']}\n"
                f"[bold]非共识论点:[/bold] {rev['non_consensus_thesis']}\n"
                f"[bold]一手验证手段:[/bold] {rev['ground_truth_check']}\n"
                f"[bold]工具结构:[/bold] 下行保护={rev['payoff_structure']['downside_protection']}\n"
                f"[bold]回报摘要:[/bold] {rev['outcome_and_failure']['return_summary']['value']} "
                f"[{rev['outcome_and_failure']['return_summary']['tier']}]\n"
                f"[bold]退出/复盘:[/bold] {rev['outcome_and_failure']['exit_reason']}\n"
                f"[bold]失败标签:[/bold] {rev['outcome_and_failure']['failure_taxonomy']}\n"
                f"[bold]可复用检查点:[/bold]\n{checks_str}",
                title="🔓 Future Reveal (未来信息后验揭晓)",
                border_style="green",
            )
        )
    else:
        console.print(
            f"[dim]想看未来真实演化？运行: uv run omnirisk blind --case {target_id} --reveal[/dim]"
        )
    return 0


def cmd_backtest_demo(args: argparse.Namespace) -> int:
    panel = generate_synthetic_three_market_panel(n_days=args.days, seed=args.seed)
    bt = run_counterfactual_backtest(panel)

    t = Table(title="🛡️ 3-Market Counterfactual Backtest (Synthetic Liquidity-Shock Demo, 非投资建议)")
    t.add_column("Track", style="cyan")
    t.add_column("Final Equity", justify="right")
    t.add_column("CAGR", justify="right")
    t.add_column("Sharpe", justify="right")
    t.add_column("MaxDD", justify="right")
    t.add_column("Max Underwater(d)", justify="right")
    t.add_column("Daily CVaR 5%", justify="right")
    t.add_column("N_eff(20d)", justify="right")

    for label, key in [
        ("FSD Control Law (严格因果+T+1开盘+费率)", "control_law"),
        ("Naive Equal Weight (等权基线)", "naive_equal_weight"),
        ("⚠️ Cheating Lookahead (作弊前视泄露对照)", "cheating_lookahead"),
    ]:
        m = bt[key]["metrics"]
        t.add_row(
            label,
            f"{m['final_equity']:.3f}",
            f"{m['cagr']:.1%}",
            f"{m['sharpe']:.2f}",
            f"{m['max_drawdown']:.1%}",
            str(m["longest_underwater_days"]),
            f"{m['daily_cvar_5pct']:.2%}",
            str(m["n_eff_independent_20d"]),
        )
    console.print(t)

    # Equal-risk ruler + stress correlation snapshot
    rets_df = pd.DataFrame({a.symbol: a.ohlc["close"].pct_change() for a in panel})
    corr = compute_stress_correlations(rets_df)
    nvda_btc_norm = corr["normal_corr"]["us:equity:NVDA"]["crypto:perp:BTCUSDT"]
    nvda_btc_stress = corr["stress_corr"]["us:equity:NVDA"]["crypto:perp:BTCUSDT"]

    rt = Table(title="📏 Equal-Risk Position Scale (Target 20d P10 Tail Impact <= 2% Portfolio)")
    rt.add_column("Asset", style="cyan")
    rt.add_column("20d P10", justify="right")
    rt.add_column("20d P50", justify="right")
    rt.add_column("20d P90", justify="right")
    rt.add_column("-15% Stop Touch Prob", justify="right")
    rt.add_column("Equal-Risk Cap", justify="right", style="bold green")
    rt.add_column("Empirical PICP(80%)", justify="right")
    for a in panel:
        r = compute_risk_ruler(a.ohlc["close"], low=a.ohlc["low"], stop_loss_pct=-0.15)
        rt.add_row(
            a.symbol,
            f"{r['p10_return']:.1%}",
            f"{r['p50_return']:.1%}",
            f"{r['p90_return']:.1%}",
            f"{r['stop_touch_prob']:.1%}",
            f"{r['equal_risk_position_cap']:.1%}",
            f"{r['empirical_picp_80']:.1%}" if r["empirical_picp_80"] is not None else "N/A",
        )
    console.print(rt)
    console.print(
        f"[bold]假分散透视:[/bold] US vs Crypto 平常日相关性 = [cyan]{nvda_btc_norm:.3f}[/cyan] "
        f"→ 压力日(<-1σ, n={corr['n_stress_days']}) = [red]{nvda_btc_stress:.3f}[/red]"
    )
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    source_dir = Path(args.source_dir).expanduser().resolve()
    cases_dir = _resolve_cases_dir(args.cases_dir)
    summary = ingest_master_corpus(source_dir, cases_dir)
    console.print(
        Panel(
            f"扫描文档: [bold]{summary['scanned_markdown_files']}[/bold]\n"
            f"新增结构化案例: [green]{summary['new_cases_created']}[/green]\n"
            f"融合补强已有巴菲特案例: [cyan]{summary['existing_buffett_enriched']}[/cyan]\n"
            f"织入跨大师关系边: [yellow]{summary['cross_master_edges_wired']}[/yellow]\n"
            f"跳过文件: {len(summary['skipped_files'])}",
            title="📥 批量入库完成",
            border_style="green",
        )
    )
    return cmd_validate(argparse.Namespace(cases_dir=str(cases_dir), db=None))


def cmd_web(args: argparse.Namespace) -> int:
    cases_dir = _resolve_cases_dir(args.cases_dir)
    out = (
        Path(args.output).expanduser().resolve()
        if args.output
        else cases_dir.parent / ".omnirisk" / "workbench.html"
    )
    generated = generate_workbench_html(cases_dir, out)
    console.print(f"[green]✅ 全中文交互式工作台已生成:[/green] {generated}")
    if not args.no_open:
        webbrowser.open(generated.as_uri())
    return 0


def cmd_factors(args: argparse.Namespace) -> int:
    specs = list_factors(market=args.market)
    t = Table(title=f"🧬 OmniRisk Pluggable Causal Factor Registry ({len(specs)} factors)")
    t.add_column("Factor Name", style="cyan")
    t.add_column("Category", style="magenta")
    t.add_column("Dir", justify="center")
    t.add_column("Markets")
    t.add_column("Min Bars", justify="right")
    t.add_column("Description")
    dir_map = {1: "+1 (多头)", -1: "-1 (风险/拥挤)", 0: "0 (状态)"}
    for s in specs:
        t.add_row(
            s.name,
            s.category,
            dir_map.get(s.directionality, str(s.directionality)),
            "/".join(s.markets),
            str(s.min_bars),
            s.description_zh,
        )
    console.print(t)
    return 0


def cmd_scan_once(args: argparse.Namespace) -> int:
    res = run_scan_once(
        config_path=args.config,
        offline_demo=args.offline_demo,
        respect_market_hours=args.market_hours,
        send_notifications=not args.no_notify,
        db_path_override=args.db,
    )
    t = Table(
        title=(
            f"📡 OmniRisk 3-Market Factor Radar "
            f"({res['mode']} | {res['scanned_count']} scanned, {res['alerts_emitted_count']} alerts)"
        )
    )
    t.add_column("Symbol", style="cyan")
    t.add_column("Mkt/TF")
    t.add_column("Mode")
    t.add_column("Close", justify="right")
    t.add_column("Regime/PSI")
    t.add_column("Score", justify="right")
    t.add_column("Meta P(win)", justify="right")
    t.add_column("EqRisk Cap", justify="right")
    t.add_column("Eff Dim", justify="right")
    t.add_column("Direction", style="bold")

    for p in res["packets"]:
        cap_str = f"{p['equal_risk_cap']:.1%}" if p.get("equal_risk_cap") is not None else "N/A"
        eff_str = f"{p['orthogonality']['effective_independent_factors']}/{p['orthogonality']['n_active_factors']}"
        dir_style = (
            "[green]LONG_BIAS[/green]"
            if p["direction"] == "LONG_BIAS"
            else ("[red]RISK_OFF[/red]" if p["direction"] == "RISK_OFF_OR_SHORT" else "NEUTRAL")
        )
        t.add_row(
            f"{p['symbol']} ({p.get('name', '')})",
            f"{p['market']}/{p['timeframe']}",
            p["game_mode"],
            f"{p['entry_close']:.2f}",
            f"{p['regime']}/{p['psi_light']}",
            f"{p['composite_score']:+.2f}",
            f"{p['meta_prob']:.1%}",
            cap_str,
            eff_str,
            dir_style,
        )
    console.print(t)

    if res["skipped"]:
        console.print(f"[yellow]跳过标的:[/yellow] {res['skipped']}")
    for p in res["packets"]:
        if p["should_alert"]:
            console.print(
                Panel(
                    rich_escape(format_decision_packet_text(p)),
                    title=f"🔔 Actionable Alert · {p['symbol']}",
                    border_style="yellow",
                )
            )
    console.print(
        f"[dim]DuckDB Feature Store: {res['db_path']} | "
        f"已结算历史信号: {res['settlement']['newly_settled']} 条[/dim]"
    )
    return 0


def cmd_ic_report(args: argparse.Namespace) -> int:
    db_path = (
        Path(args.db).expanduser().resolve()
        if args.db
        else DEFAULT_CASES_DIR.parent / ".omnirisk" / "features.duckdb"
    )
    if not db_path.exists():
        console.print(f"[yellow]Feature store not found yet:[/yellow] {db_path}")
        return 0

    store = DuckDBFeatureStore(db_path)
    try:
        settle = settle_pending_signals(store)
        rep = compute_factor_ic_report(store, horizon_bars=args.horizon, min_samples=args.min_samples)
    finally:
        store.close()

    console.print(
        f"[bold]Live Factor IC Telemetry[/bold] (horizon={args.horizon} bars | "
        f"settled={rep['n_settled_signals']} | newly_settled={settle['newly_settled']} | "
        f"composite_IC={rep['composite_rank_ic']} | meta_Brier={rep['meta_brier_score']})"
    )
    if not rep["factors"]:
        console.print(f"[dim]{rep.get('message', 'No settled factors yet.')}[/dim]")
        return 0

    t = Table(title="📉 Factor Rolling Rank IC & Decay Status")
    t.add_column("Factor", style="cyan")
    t.add_column("Category")
    t.add_column("Samples", justify="right")
    t.add_column("Rank IC", justify="right")
    t.add_column("Eff IC", justify="right")
    t.add_column("ICIR", justify="right")
    t.add_column("Hit Rate", justify="right")
    t.add_column("Status", style="bold")
    for f in rep["factors"]:
        t.add_row(
            f["factor_name"],
            f["category"],
            str(f["n_samples"]),
            "N/A" if f["rank_ic"] is None else f"{f['rank_ic']:+.4f}",
            "N/A" if f["effective_ic"] is None else f"{f['effective_ic']:+.4f}",
            "N/A" if f["icir"] is None else f"{f['icir']:+.2f}",
            "N/A" if f["hit_rate"] is None else f"{f['hit_rate']:.1%}",
            f["status"],
        )
    console.print(t)
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    console.print(
        f"[green]📡 Starting OmniRisk Dual-Frequency Monitor[/green] "
        f"(interval={args.interval}s, offline_demo={args.offline_demo})"
    )
    run_watch_loop(
        config_path=args.config,
        interval_seconds=args.interval,
        offline_demo=args.offline_demo,
        max_cycles=args.max_cycles,
    )
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    cases_dir = _resolve_cases_dir(args.cases_dir)
    if args.track == "quant":
        res = run_quant_eval(feature_db_path=args.db)
        m = res["metrics"]
        t = Table(title=f"🧪 Financial Quant Eval ({res['run_id']})")
        t.add_column("Metric", style="cyan")
        t.add_column("Value", style="bold")
        t.add_row("Factors Tested", str(res["n_factors"]))
        t.add_row("Strict <1e-12 Causality", "✅ PASS" if m["causality_passed"] else "❌ FAIL")
        t.add_row("Max Truncation Diff", f"{m['max_truncation_diff']:.2e}")
        t.add_row("Mean Effective Independent Dims", str(m["mean_effective_independent_factors"]))
        t.add_row("Composite Rank IC", str(m["composite_rank_ic"]))
        t.add_row("Meta-Labeling Brier Score", str(m["meta_brier_score"]))
        t.add_row("IC Data Source", str(res["ic_source"]))
        t.add_row("Scorecard Saved", str(res.get("scorecard_path", "")))
        console.print(t)
        return 0 if m["causality_passed"] else 1

    if args.track == "export-packet":
        out = args.out or str(cases_dir.parent / ".omnirisk" / "evals" / "blind_packet.json")
        info = export_blind_eval_packet(out, limit=args.limit, cases_dir=cases_dir)
        console.print(
            f"[green]📦 Exported {info['n_cases']} anonymized T0 blind dossiers to:[/green] {info['output_path']}"
        )
        return 0

    if args.track == "compare":
        if not args.run_a or not args.run_b:
            console.print("[red]--run-a and --run-b are required for track=compare[/red]")
            return 1
        cmp = compare_eval_runs(args.run_a, args.run_b)
        t = Table(
            title=f"📊 Eval Delta ({cmp['run_a']['model_label']} → {cmp['run_b']['model_label']})"
        )
        t.add_column("Metric", style="cyan")
        t.add_column("Run A", justify="right")
        t.add_column("Run B", justify="right")
        t.add_column("Delta (B - A)", justify="right", style="bold")
        for d in cmp["deltas"]:
            delta_s = "N/A" if d["delta_b_minus_a"] is None else f"{d['delta_b_minus_a']:+.4f}"
            t.add_row(d["metric"], str(d["run_a"]), str(d["run_b"]), delta_s)
        console.print(t)
        return 0

    # Default: blind decision benchmark
    res = run_blind_eval(
        adapter=args.adapter,
        limit=args.limit,
        model_label=args.label,
        answers_path=args.answers,
        base_url=args.base_url,
        model=args.model,
        api_key_env=args.api_key_env,
        cases_dir=cases_dir,
    )
    m = res["metrics"]
    t = Table(title=f"🕶️ Financial Blind T0 Eval ({res['model_label']} | n={res['n_evaluated']})")
    t.add_column("Metric", style="cyan")
    t.add_column("Score", style="bold")
    t.add_row("Brier Calibration Score (lower=better)", str(m["brier_score"]))
    t.add_row("Direction Accuracy", f"{m['direction_accuracy']:.1%}" if m["direction_accuracy"] is not None else "N/A")
    t.add_row("Trap Avoidance Rate (Mistakes)", f"{m['trap_avoidance_rate']:.1%}" if m["trap_avoidance_rate"] is not None else "N/A")
    t.add_row("Growth Dogma Error Rate (lower=better)", f"{m['growth_dogma_error_rate']:.1%}" if m["growth_dogma_error_rate"] is not None else "N/A")
    t.add_row("First-Pass Policy Gate Rate", f"{m['first_pass_gate_rate']:.1%}" if m["first_pass_gate_rate"] is not None else "N/A")
    t.add_row("Scorecard Saved", str(res.get("scorecard_path", "")))
    console.print(t)
    return 0


def cmd_harness_gates(args: argparse.Namespace) -> int:
    db_file = Path(args.db).expanduser().resolve() if args.db else DEFAULT_HARNESS_DB
    if not db_file.exists():
        console.print(f"[yellow]No Harness gate audit logs recorded yet:[/yellow] {db_file}")
        return 0
    store = HarnessSessionStore(db_file)
    try:
        audits = store.list_gate_audits(limit=args.limit)
    finally:
        store.close()
    t = Table(title=f"⚖️ Harness Policy Gate Audit Log ({len(audits)} recent)")
    t.add_column("Time")
    t.add_column("Symbol", style="cyan")
    t.add_column("Action")
    t.add_column("Weight / Cap", justify="right")
    t.add_column("Verdict", style="bold")
    t.add_column("Blocks / Override")
    for a in audits:
        t.add_row(
            a["created_at"][:19],
            a["symbol"],
            a["action"],
            f"{a['planned_weight']:.1%} / {a['effective_weight_cap']:.1%}",
            a["verdict_status"],
            ", ".join(a["hard_blocks"]) or (a["override_rationale"] or "OK"),
        )
    console.print(t)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="omnirisk", description="OmniRisk Decision Control CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate YAML cases and compile SQLite graph index")
    p_val.add_argument("--cases-dir", default=None)
    p_val.add_argument("--db", default=None)
    p_val.set_defaults(func=cmd_validate)

    p_ing = sub.add_parser("ingest", help="Ingest master trade review markdown folder into cases/")
    p_ing.add_argument("source_dir", help="Path to master trade review folder")
    p_ing.add_argument("--cases-dir", default=None)
    p_ing.set_defaults(func=cmd_ingest)

    p_web = sub.add_parser("web", help="Generate and open the all-Chinese interactive HTML workbench")
    p_web.add_argument("--cases-dir", default=None)
    p_web.add_argument("--output", default=None)
    p_web.add_argument("--no-open", action="store_true")
    p_web.set_defaults(func=cmd_web)

    p_q = sub.add_parser("query", help="2-hop query over case graph with counter-examples")
    p_q.add_argument("--cases-dir", default=None)
    p_q.add_argument("--tags", default=None, help="Comma-separated trigger tags")
    p_q.add_argument("--failure", default=None, help="Failure taxonomy filter")
    p_q.add_argument("--instrument", default=None, help="Instrument filter")
    p_q.add_argument("--keyword", default=None, help="Free-text keyword filter")
    p_q.add_argument(
        "--mode",
        default=None,
        choices=["deep_value", "growth_momentum", "trend_swing", "tail_option"],
        help="Game mode filter/router",
    )
    p_q.add_argument("--limit", type=int, default=5)
    p_q.set_defaults(func=cmd_query)

    p_b = sub.add_parser("blind", help="Run T0 blind time-machine dossier on a historical case")
    p_b.add_argument("--cases-dir", default=None)
    p_b.add_argument("--case", default=None, help="case_id to inspect")
    p_b.add_argument("--reveal", action="store_true", help="Reveal future outcome & master review")
    p_b.set_defaults(func=cmd_blind)

    p_bt = sub.add_parser("backtest-demo", help="Run 3-market FSD control-law counterfactual demo")
    p_bt.add_argument("--days", type=int, default=900)
    p_bt.add_argument("--seed", type=int, default=7)
    p_bt.set_defaults(func=cmd_backtest_demo)

    p_fac = sub.add_parser("factors", help="List all registered strictly causal orthogonal factors")
    p_fac.add_argument("--market", default=None, choices=["CN", "US", "CRYPTO"])
    p_fac.set_defaults(func=cmd_factors)

    p_scan = sub.add_parser("scan-once", help="Run one dual-frequency 3-market multi-factor scan")
    p_scan.add_argument("--config", default=None, help="Path to watchlist.yaml")
    p_scan.add_argument("--offline-demo", action="store_true", help="Use deterministic synthetic 3-market dataset")
    p_scan.add_argument("--market-hours", action="store_true", help="Skip markets outside trading hours")
    p_scan.add_argument("--no-notify", action="store_true", help="Disable webhook notifications")
    p_scan.add_argument("--db", default=None, help="Override DuckDB feature store path")
    p_scan.set_defaults(func=cmd_scan_once)

    p_ic = sub.add_parser("ic-report", help="Settle past signals and display Live Factor IC & Decay telemetry")
    p_ic.add_argument("--db", default=None, help="DuckDB feature store path")
    p_ic.add_argument("--horizon", type=int, default=5, help="Settlement horizon in bars (default 5)")
    p_ic.add_argument("--min-samples", type=int, default=10)
    p_ic.set_defaults(func=cmd_ic_report)

    p_watch = sub.add_parser("watch", help="Run continuous dual-frequency 3-market monitoring daemon")
    p_watch.add_argument("--config", default=None, help="Path to watchlist.yaml")
    p_watch.add_argument("--interval", type=int, default=300, help="Poll interval in seconds (default 300)")
    p_watch.add_argument("--offline-demo", action="store_true")
    p_watch.add_argument("--max-cycles", type=int, default=None, help="Stop after N cycles (useful for testing)")
    p_watch.set_defaults(func=cmd_watch)

    p_eval = sub.add_parser("eval", help="Run Financial Eval Harness (quant causality/IC or T0 blind LLM benchmark)")
    p_eval.add_argument("track", choices=["quant", "blind", "export-packet", "compare"])
    p_eval.add_argument("--cases-dir", default=None)
    p_eval.add_argument("--adapter", default="rule_baseline", choices=["rule_baseline", "manual_packet", "openai_compatible"])
    p_eval.add_argument("--limit", type=int, default=24)
    p_eval.add_argument("--label", default=None, help="Model/prompt label for scorecard")
    p_eval.add_argument("--answers", default=None, help="Answers JSON path for manual_packet adapter")
    p_eval.add_argument("--out", default=None, help="Output path for export-packet")
    p_eval.add_argument("--base-url", default=None, help="OpenAI-compatible base URL")
    p_eval.add_argument("--model", default=None, help="Model name for openai_compatible adapter")
    p_eval.add_argument("--api-key-env", default="OPENAI_API_KEY")
    p_eval.add_argument("--db", default=None, help="DuckDB feature store path for track=quant")
    p_eval.add_argument("--run-a", default=None, help="Scorecard A JSON path for track=compare")
    p_eval.add_argument("--run-b", default=None, help="Scorecard B JSON path for track=compare")
    p_eval.set_defaults(func=cmd_eval)

    p_gates = sub.add_parser("harness-gates", help="Inspect Hard Policy Gate audit log")
    p_gates.add_argument("--db", default=None)
    p_gates.add_argument("--limit", type=int, default=30)
    p_gates.set_defaults(func=cmd_harness_gates)

    p_mcp = sub.add_parser("mcp", help="Run OmniRisk MCP server over stdio")

    def _run_mcp(_args: argparse.Namespace) -> int:
        from omnirisk.mcp_server import run_mcp_stdio

        run_mcp_stdio()
        return 0

    p_mcp.set_defaults(func=_run_mcp)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
