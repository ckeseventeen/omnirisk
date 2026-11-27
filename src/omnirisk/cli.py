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
from omnirisk.graph import CaseGraphError, CaseGraphIndex, load_cases
from omnirisk.ingest import ingest_master_corpus
from omnirisk.replay import build_blind_t0_dossier, reveal_blind_case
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
