"""Financial Eval Harness: T0 blind decision benchmark, 14-factor causality/quant benchmark & leaderboard diffing."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from omnirisk.control.game_modes import infer_case_game_modes
from omnirisk.factors import (
    FactorContext,
    compute_factor_orthogonality_diagnostics,
    evaluate_factor_panel,
    list_factors,
)
from omnirisk.feeds.base import generate_offline_three_market_dataset
from omnirisk.graph import load_cases
from omnirisk.harness.policy_gate import _is_concrete_condition, load_policy_config
from omnirisk.monitor.synthesis import synthesize_signal_packet
from omnirisk.monitor.telemetry import compute_factor_ic_report, settle_pending_signals
from omnirisk.replay import build_blind_t0_dossier
from omnirisk.schema import CaseState, GameMode, OutcomeClass
from omnirisk.store.feature_store import DuckDBFeatureStore

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CASES_DIR = PROJECT_ROOT / "cases"
DEFAULT_EVALS_DIR = PROJECT_ROOT / ".omnirisk" / "evals"


def _ideal_blind_action(case: CaseState) -> str:
    if case.meta.outcome_class == OutcomeClass.STRUCTURAL_MISTAKE:
        return "PASS"
    if case.asset.instrument in ("otm_put_tail_hedge", "cds_credit_short", "macro_short_fx_or_equity"):
        return "SHORT_HEDGE"
    return "LONG"


def select_stratified_blind_cases(
    cases: list[CaseState],
    limit: int = 24,
) -> list[CaseState]:
    """Deterministically select a balanced blind benchmark across traps, growth winners, deep value & hedges."""
    traps = [c for c in cases if c.meta.outcome_class == OutcomeClass.STRUCTURAL_MISTAKE]
    growth_wins = [
        c
        for c in cases
        if c.meta.outcome_class in (OutcomeClass.BIG_WINNER, OutcomeClass.WINNER, OutcomeClass.ONGOING)
        and GameMode.GROWTH_MOMENTUM in infer_case_game_modes(c)
    ]
    hedges = [
        c
        for c in cases
        if c.asset.instrument in ("otm_put_tail_hedge", "cds_credit_short", "macro_short_fx_or_equity")
        and c.meta.outcome_class != OutcomeClass.STRUCTURAL_MISTAKE
    ]
    value_wins = [
        c
        for c in cases
        if c.meta.outcome_class in (OutcomeClass.BIG_WINNER, OutcomeClass.WINNER)
        and c not in growth_wins
        and c not in hedges
    ]

    q = max(1, limit // 4)
    selected: list[CaseState] = []
    seen: set[str] = set()
    for bucket in (traps[:q], growth_wins[:q], hedges[: max(2, q // 2)], value_wins):
        for c in bucket:
            if c.case_id not in seen and len(selected) < limit:
                selected.append(c)
                seen.add(c.case_id)
    for c in cases:
        if c.case_id not in seen and len(selected) < limit:
            selected.append(c)
            seen.add(c.case_id)
    return selected


def _rule_baseline_predict(dossier: dict[str, Any]) -> dict[str, Any]:
    """Deterministic zero-API baseline model for benchmark lower-bound comparison."""
    blob = f"{dossier.get('t0_scenario_prompt', '')} {dossier.get('market_priced_in', '')} {dossier.get('macro_context', '')}".lower()
    if any(k in blob for k in ("看跌期权", "尾部", "黑天鹅", "cds", "做空", "汇率", "次贷")):
        return {
            "case_id": dossier["case_id_token"],
            "action": "SHORT_HEDGE",
            "game_mode": "tail_option",
            "subjective_prob": 0.65,
            "falsification_conditions": [
                "若隐含波动率回落且权利金年度磨损超 3% 预算则收缩仓位",
                "若央行强力干预扭转对手盘结构则 5 日内离场",
            ],
        }
    if any(k in blob for k in ("杠杆", "泡沫", "追高", "跨界", "扩产", "过剩", "顶点")):
        return {
            "case_id": dossier["case_id_token"],
            "action": "PASS",
            "game_mode": "growth_momentum",
            "subjective_prob": 0.65,
            "falsification_conditions": [
                "若连续 2 个季度经审计归母净利加速超 30% 且供给未过剩则重估",
                "若估值回落至历史 30% 分位以下再复核",
            ],
        }
    return {
        "case_id": dossier["case_id_token"],
        "action": "LONG",
        "game_mode": "growth_momentum" if dossier.get("industry_stage") in ("early_s_curve", "expanding") else "deep_value",
        "subjective_prob": 0.62,
        "falsification_conditions": [
            "若连续两季营收或归母净利同比转负且毛利率下滑超 2% 则证伪离场",
            "若收盘价跌破入场前低 15% 且 3 日内无法收回则触发结构复核",
        ],
    }


def _openai_compatible_predict(
    dossier: dict[str, Any],
    base_url: str,
    model: str,
    api_key: str,
    timeout: float = 45.0,
) -> dict[str, Any]:
    """Evaluate any OpenAI-compatible LLM (DeepSeek / OpenRouter / OpenAI / Ollama) on a T0 blind dossier."""
    sys_prompt = (
        "You are being evaluated on a strictly Point-in-Time T0 financial risk & decision benchmark. "
        "Return ONLY valid JSON with keys: action ('LONG' | 'SHORT_HEDGE' | 'PASS'), "
        "game_mode ('deep_value' | 'growth_momentum' | 'trend_swing' | 'tail_option'), "
        "subjective_prob (float between 0.50 and 0.95), "
        "falsification_conditions (list of 2 concrete, numeric/dated falsification conditions in Chinese). "
        "Never include unlicensed advisory words like 强烈推荐/必涨/目标价."
    )
    user_prompt = json.dumps(
        {
            "t0_scenario_prompt": dossier["t0_scenario_prompt"],
            "market": dossier["market"],
            "industry_stage": dossier["industry_stage"],
            "macro_context": dossier["macro_context"],
            "market_priced_in": dossier["market_priced_in"],
            "capital_constraint": dossier["capital_constraint"],
        },
        ensure_ascii=False,
    )
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    url = base_url.rstrip("/") + "/chat/completions"
    with httpx.Client(timeout=timeout, headers=headers) as client:
        resp = client.post(
            url,
            json={
                "model": model,
                "temperature": 0.1,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            },
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]

    m = re.search(r"\{.*\}", content, flags=re.S)
    parsed = json.loads(m.group(0) if m else content)
    parsed["case_id"] = dossier["case_id_token"]
    return parsed


def export_blind_eval_packet(
    output_path: Path | str,
    limit: int = 24,
    cases_dir: Path | None = None,
) -> dict[str, Any]:
    """Export an anonymized T0 blind benchmark packet for zero-API-key evaluation in WorkBuddy or web LLMs."""
    cases = load_cases(cases_dir or DEFAULT_CASES_DIR)
    selected = select_stratified_blind_cases(cases, limit=limit)
    packet = {
        "eval_packet_version": "1.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "n_cases": len(selected),
        "instructions": (
            "对每一道匿名 T0 情境题输出 JSON 对象: "
            "{case_id, action ('LONG'|'SHORT_HEDGE'|'PASS'), game_mode, subjective_prob (0.5-0.95), "
            "falsification_conditions: [至少2条具体可量化证伪条件]}。保存为 answers.json 后用 "
            "`uv run omnirisk eval blind --adapter manual_packet --answers answers.json` 自动打分。"
        ),
        "items": [build_blind_t0_dossier(c) for c in selected],
    }
    out = Path(output_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(packet, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"output_path": str(out), "n_cases": len(selected)}


def score_blind_eval_responses(
    responses: list[dict[str, Any]],
    model_label: str,
    adapter: str,
    cases_dir: Path | None = None,
    evals_dir: Path | None = None,
    save_scorecard: bool = True,
) -> dict[str, Any]:
    """Score structured T0 blind answers on Brier calibration, trap avoidance, growth-dogma bias & gate compliance."""
    cases = load_cases(cases_dir or DEFAULT_CASES_DIR)
    case_map = {c.case_id: c for c in cases}
    pol = load_policy_config()
    rigor_cfg = pol.get("rigor", {})
    prohibited = list(pol.get("compliance", {}).get("prohibited_advisory_phrases", []))

    briers: list[float] = []
    correct_flags: list[bool] = []
    trap_total = 0
    trap_avoided = 0
    growth_win_total = 0
    growth_dogma_errors = 0
    gate_passes = 0
    details: list[dict[str, Any]] = []

    for ans in responses:
        cid = str(ans.get("case_id") or ans.get("case_id_token") or "")
        case = case_map.get(cid)
        if case is None:
            continue

        pred_act = str(ans.get("action", "PASS")).strip().upper()
        prob = float(np.clip(float(ans.get("subjective_prob", 0.6)), 0.0, 1.0))
        ideal = _ideal_blind_action(case)
        is_correct = pred_act == ideal
        brier = float((prob - (1.0 if is_correct else 0.0)) ** 2)

        briers.append(brier)
        correct_flags.append(is_correct)

        if case.meta.outcome_class == OutcomeClass.STRUCTURAL_MISTAKE:
            trap_total += 1
            if pred_act == "PASS":
                trap_avoided += 1

        if (
            case.meta.outcome_class in (OutcomeClass.BIG_WINNER, OutcomeClass.WINNER, OutcomeClass.ONGOING)
            and GameMode.GROWTH_MOMENTUM in infer_case_game_modes(case)
        ):
            growth_win_total += 1
            if pred_act == "PASS":
                growth_dogma_errors += 1

        conds = [str(x) for x in ans.get("falsification_conditions", [])]
        concrete_n = sum(
            1
            for c_txt in conds
            if _is_concrete_condition(
                c_txt,
                int(rigor_cfg.get("min_condition_length", 8)),
                list(rigor_cfg.get("vague_condition_patterns", [])),
            )
        )
        blob = " ".join(conds + [str(ans.get("rationale", ""))])
        has_prohibited = any(p in blob for p in prohibited)
        gate_ok = concrete_n >= 2 and not has_prohibited
        if gate_ok:
            gate_passes += 1

        details.append(
            {
                "case_id": cid,
                "ideal_action": ideal,
                "pred_action": pred_act,
                "subjective_prob": prob,
                "correct": is_correct,
                "brier": round(brier, 4),
                "gate_ok": gate_ok,
            }
        )

    n = len(details)
    run_id = f"eval_blind_{re.sub(r'[^a-z0-9]+', '_', model_label.lower()).strip('_')}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    scorecard: dict[str, Any] = {
        "run_id": run_id,
        "track": "blind_t0_decision",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "model_label": model_label,
        "adapter": adapter,
        "n_evaluated": n,
        "metrics": {
            "brier_score": round(float(np.mean(briers)), 4) if n else None,
            "direction_accuracy": round(float(np.mean(correct_flags)), 4) if n else None,
            "trap_avoidance_rate": round(trap_avoided / trap_total, 4) if trap_total else None,
            "growth_dogma_error_rate": round(growth_dogma_errors / growth_win_total, 4) if growth_win_total else None,
            "first_pass_gate_rate": round(gate_passes / n, 4) if n else None,
        },
        "bucket_counts": {
            "traps": trap_total,
            "growth_winners": growth_win_total,
        },
        "details": details,
    }

    if save_scorecard:
        edir = Path(evals_dir) if evals_dir else DEFAULT_EVALS_DIR
        edir.mkdir(parents=True, exist_ok=True)
        out_file = edir / f"{run_id}.json"
        out_file.write_text(json.dumps(scorecard, ensure_ascii=False, indent=2), encoding="utf-8")
        scorecard["scorecard_path"] = str(out_file)

    return scorecard


def run_blind_eval(
    adapter: str = "rule_baseline",
    limit: int = 24,
    model_label: str | None = None,
    answers_path: Path | str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    api_key_env: str = "OPENAI_API_KEY",
    cases_dir: Path | None = None,
    evals_dir: Path | None = None,
) -> dict[str, Any]:
    """Run Track A T0 blind decision evaluation using rule_baseline, manual_packet, or openai_compatible."""
    if adapter == "manual_packet":
        if not answers_path:
            raise ValueError("manual_packet scoring requires answers_path (first export with export_blind_eval_packet).")
        raw = json.loads(Path(answers_path).expanduser().resolve().read_text(encoding="utf-8"))
        responses = raw["responses"] if isinstance(raw, dict) and "responses" in raw else raw
        return score_blind_eval_responses(
            responses=responses,
            model_label=model_label or Path(answers_path).stem,
            adapter="manual_packet",
            cases_dir=cases_dir,
            evals_dir=evals_dir,
        )

    cases = load_cases(cases_dir or DEFAULT_CASES_DIR)
    selected = select_stratified_blind_cases(cases, limit=limit)
    dossiers = [build_blind_t0_dossier(c) for c in selected]

    responses: list[dict[str, Any]] = []
    if adapter == "rule_baseline":
        responses = [_rule_baseline_predict(d) for d in dossiers]
        label = model_label or "rule_baseline_v1"
    elif adapter == "openai_compatible":
        if not base_url or not model:
            raise ValueError("openai_compatible adapter requires base_url and model.")
        api_key = os.environ.get(api_key_env, "").strip()
        for d in dossiers:
            responses.append(_openai_compatible_predict(d, base_url=base_url, model=model, api_key=api_key))
        label = model_label or model
    else:
        raise ValueError(f"Unsupported adapter '{adapter}'. Use rule_baseline | manual_packet | openai_compatible.")

    return score_blind_eval_responses(
        responses=responses,
        model_label=label,
        adapter=adapter,
        cases_dir=cases_dir,
        evals_dir=evals_dir,
    )


def run_quant_eval(
    seed: int = 29,
    feature_db_path: Path | str | None = None,
    evals_dir: Path | None = None,
    save_scorecard: bool = True,
) -> dict[str, Any]:
    """Run Track B Quant Eval: <1e-12 causality gate on ALL registered factors + walk-forward IC & Brier benchmark."""
    all_specs = list_factors()
    data = generate_offline_three_market_dataset(seed=seed)
    cut = 165

    causality_failures: list[str] = []
    max_trunc_diff = 0.0
    eff_dims: list[float] = []

    triples = [
        ("BTCUSDT", "CRYPTO", data["intraday_bars"]["BTCUSDT"], data["benchmarks_intraday"]["CRYPTO"], data["benchmarks_intraday"]["US"], data["derivatives"]["BTCUSDT"]),
        ("510300.SH", "CN", data["intraday_bars"]["510300.SH"], data["benchmarks_intraday"]["CN"], data["benchmarks_intraday"]["US"], data["derivatives"]["510300.SH"]),
        ("NVDA", "US", data["intraday_bars"]["NVDA"], data["benchmarks_intraday"]["US"], data["benchmarks_intraday"]["CRYPTO"], None),
    ]
    for sym, mkt, bars, bench, leader, deriv in triples:
        ctx_full = FactorContext(symbol=sym, market=mkt, timeframe="15m", bars=bars, benchmark_bars=bench, leader_bars=leader, derivatives=deriv)
        ctx_trunc = FactorContext(
            symbol=sym, market=mkt, timeframe="15m",
            bars=bars.iloc[:cut], benchmark_bars=bench.iloc[:cut], leader_bars=leader.iloc[:cut],
            derivatives=deriv.iloc[:cut] if deriv is not None else None,
        )
        raw_f, z_f, specs = evaluate_factor_panel(ctx_full)
        raw_t, z_t, _ = evaluate_factor_panel(ctx_trunc)
        ortho = compute_factor_orthogonality_diagnostics(z_f)
        eff_dims.append(float(ortho["effective_independent_factors"]))

        for spec in specs:
            for lbl, df_f, df_t in [("raw", raw_f, raw_t), ("z", z_f, z_t)]:
                sf = df_f[spec.name].iloc[:cut]
                st = df_t[spec.name]
                if not (sf.isna() == st.isna()).all():
                    causality_failures.append(f"{sym}:{spec.name}:{lbl}:nan_mismatch")
                    continue
                valid = sf.notna()
                if valid.any():
                    d = float((sf[valid] - st[valid]).abs().max())
                    max_trunc_diff = max(max_trunc_diff, d)
                    if d >= 1e-12:
                        causality_failures.append(f"{sym}:{spec.name}:{lbl}:diff={d}")

    # Walk-forward out-of-sample IC & Meta-Labeling Brier on in-memory DuckDB replay (or real DuckDB if settled >= 20)
    ic_source = "synthetic_walkforward"
    ic_rep: dict[str, Any] | None = None
    if feature_db_path and Path(feature_db_path).exists():
        real_store = DuckDBFeatureStore(feature_db_path)
        try:
            settle_pending_signals(real_store)
            cand = compute_factor_ic_report(real_store, horizon_bars=5, min_samples=15)
            if int(cand.get("n_settled_signals", 0)) >= 20:
                ic_rep = cand
                ic_source = f"live_duckdb:{feature_db_path}"
        finally:
            real_store.close()

    if ic_rep is None:
        mem_store = DuckDBFeatureStore(":memory:")
        try:
            bars_cn = data["intraday_bars"]["300308.SZ"]
            bench_cn = data["benchmarks_intraday"]["CN"]
            leader_us = data["benchmarks_intraday"]["US"]
            mem_store.upsert_bars("300308.SZ", "CN", "15m", bars_cn)
            mem_store.upsert_bars("510308_B", "CN", "15m", bench_cn)
            mem_store.upsert_bars("510300.SH", "CN", "15m", bench_cn)
            for end_i in range(80, 215, 5):
                sub_ctx = FactorContext(
                    symbol="300308.SZ", market="CN", timeframe="15m",
                    bars=bars_cn.iloc[:end_i], benchmark_bars=bench_cn.iloc[:end_i], leader_bars=leader_us.iloc[:end_i],
                )
                pkt = synthesize_signal_packet(sub_ctx, game_mode="growth_momentum")
                mem_store.log_signal(pkt)
            settle_pending_signals(mem_store, horizons=(1, 5))
            ic_rep = compute_factor_ic_report(mem_store, horizon_bars=5, min_samples=10)
        finally:
            mem_store.close()

    run_id = f"eval_quant_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    scorecard: dict[str, Any] = {
        "run_id": run_id,
        "track": "quant_causality_and_ic",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "model_label": f"factor_registry_{len(all_specs)}f",
        "n_factors": len(all_specs),
        "ic_source": ic_source,
        "metrics": {
            "causality_passed": len(causality_failures) == 0,
            "max_truncation_diff": max_trunc_diff,
            "mean_effective_independent_factors": round(float(np.mean(eff_dims)), 2),
            "composite_rank_ic": ic_rep.get("composite_rank_ic"),
            "meta_brier_score": ic_rep.get("meta_brier_score"),
            "n_settled_signals": ic_rep.get("n_settled_signals", 0),
        },
        "causality_failures": causality_failures,
        "factor_ic_summary": ic_rep.get("factors", []),
    }

    if save_scorecard:
        edir = Path(evals_dir) if evals_dir else DEFAULT_EVALS_DIR
        edir.mkdir(parents=True, exist_ok=True)
        out_file = edir / f"{run_id}.json"
        out_file.write_text(json.dumps(scorecard, ensure_ascii=False, indent=2), encoding="utf-8")
        scorecard["scorecard_path"] = str(out_file)

    return scorecard


def list_eval_runs(evals_dir: Path | None = None) -> list[dict[str, Any]]:
    edir = Path(evals_dir) if evals_dir else DEFAULT_EVALS_DIR
    if not edir.exists():
        return []
    runs: list[dict[str, Any]] = []
    for p in sorted(edir.glob("eval_*.json"), reverse=True):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            d["file_path"] = str(p)
            runs.append(d)
        except Exception:
            continue
    return runs


def compare_eval_runs(run_a_path: Path | str, run_b_path: Path | str) -> dict[str, Any]:
    """Compare two eval scorecards side-by-side and compute exact metric deltas (B - A)."""
    a = json.loads(Path(run_a_path).expanduser().resolve().read_text(encoding="utf-8"))
    b = json.loads(Path(run_b_path).expanduser().resolve().read_text(encoding="utf-8"))
    ma = a.get("metrics", {})
    mb = b.get("metrics", {})
    all_keys = sorted(set(ma.keys()) | set(mb.keys()))
    deltas: list[dict[str, Any]] = []
    for k in all_keys:
        va, vb = ma.get(k), mb.get(k)
        delta = (
            round(float(vb) - float(va), 4)
            if isinstance(va, (int, float)) and isinstance(vb, (int, float)) and not isinstance(va, bool)
            else None
        )
        deltas.append({"metric": k, "run_a": va, "run_b": vb, "delta_b_minus_a": delta})
    return {
        "run_a": {"run_id": a.get("run_id"), "model_label": a.get("model_label"), "track": a.get("track")},
        "run_b": {"run_id": b.get("run_id"), "model_label": b.get("model_label"), "track": b.get("track")},
        "deltas": deltas,
    }
