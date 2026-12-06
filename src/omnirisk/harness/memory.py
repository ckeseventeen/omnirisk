"""Self-evolving Personal Failure Memory: auto-distills bad-logic / override losses into validated YAML cases."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from omnirisk.graph import load_cases
from omnirisk.schema import (
    AssetInfo,
    AttributionQuadrant,
    CaseMeta,
    CaseRelation,
    CaseState,
    Claim,
    ConsensusVsVariant,
    DecisionRecord,
    EvidenceTier,
    ExitType,
    GameMode,
    IndustryPenetration,
    MacroRegime,
    MarketType,
    OutcomeAndFailure,
    OutcomeClass,
    PayoffStructure,
    RelationType,
    ReusableCheck,
    StateAtEntry,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CASES_DIR = PROJECT_ROOT / "cases"


def _sanitize_case_id(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")
    return f"personal_{slug}" if not slug.startswith("personal_") else slug


def _market_from_urn(asset_urn: str) -> MarketType:
    prefix = asset_urn.split(":")[0].upper()
    mapping = {
        "CN": MarketType.CN,
        "US": MarketType.US,
        "HK": MarketType.HK,
        "CRYPTO": MarketType.CRYPTO,
    }
    return mapping.get(prefix, MarketType.MULTI)


def should_distill_mistake(decision: DecisionRecord, eval_result: dict[str, Any]) -> bool:
    """Distill when logic failed (including lucky 'toxic candy') OR user overrode a gate and lost."""
    q = eval_result["quadrant"]
    q_val = q.value if isinstance(q, AttributionQuadrant) else str(q)
    if q_val in (
        AttributionQuadrant.BAD_LOGIC_BAD_OUTCOME.value,
        AttributionQuadrant.BAD_LOGIC_GOOD_OUTCOME.value,
    ):
        return True
    if decision.redteam_overridden and float(eval_result.get("realized_return", 0.0)) < 0.0:
        return True
    return False


def distill_personal_failure_case(
    decision: DecisionRecord,
    eval_result: dict[str, Any],
    notes: str = "",
    cases_dir: Path | None = None,
) -> Path | None:
    """Synthesize a strictly Pydantic-validated personal counter-example YAML under cases/personal/."""
    if not should_distill_mistake(decision, eval_result):
        return None

    cdir = cases_dir or DEFAULT_CASES_DIR
    existing_ids = {c.case_id for c in load_cases(cdir)} if cdir.exists() else set()

    case_id = _sanitize_case_id(decision.decision_id)
    symbol = decision.asset_urn.split(":")[-1]
    market = _market_from_urn(decision.asset_urn)
    gmode = decision.game_mode or GameMode.GROWTH_MOMENTUM

    q = eval_result["quadrant"]
    q_val = q.value if isinstance(q, AttributionQuadrant) else str(q)
    is_toxic = q_val == AttributionQuadrant.BAD_LOGIC_GOOD_OUTCOME.value
    outcome_cls = OutcomeClass.MIXED if is_toxic else OutcomeClass.STRUCTURAL_MISTAKE

    realized = float(eval_result.get("realized_return", 0.0))
    mfe = float(eval_result.get("mfe_return", 0.0))
    mae = float(eval_result.get("mae_return", 0.0))
    horizon = int(eval_result.get("horizon_days", 0))

    failures = ["personal_mistake", q_val]
    if decision.redteam_overridden:
        failures.append("redteam_override_penalty")
    for g in decision.violated_gates:
        failures.append(f"violated_{g}")

    # Link only to valid existing case_ids so graph referential integrity is 100% preserved
    relations: list[CaseRelation] = []
    for ref_id in decision.referenced_case_ids:
        if ref_id in existing_ids and ref_id != case_id:
            relations.append(
                CaseRelation(
                    type=RelationType.COUNTER_EXAMPLE_OF,
                    target_case_id=ref_id,
                    rationale=f"个人实盘复盘反例（{q_val}）：当时参考了 {ref_id}，实际区间收益 {realized:.1%}（MAE {mae:.1%}）",
                )
            )

    tags = [
        gmode.value,
        market.value.lower(),
        "personal_mistake",
        *failures,
    ]
    override_note = (
        f"；当时强行覆写了硬门禁 {decision.violated_gates}（理由：{decision.override_rationale}）"
        if decision.violated_gates
        else ""
    )

    case_obj = CaseState(
        case_id=case_id,
        title=(
            f"个人实盘毒糖果警示 × {symbol}（{decision.created_at.strftime('%Y-%m-%d')}）：逻辑有缺陷却侥幸盈利"
            if is_toxic
            else f"个人实盘错题 × {symbol}（{decision.created_at.strftime('%Y-%m-%d')}）：{decision.action.value} 复盘教训"
        ),
        investor="personal_self",
        asset=AssetInfo(
            name=f"{symbol}（{decision.asset_urn}）",
            ticker=symbol,
            market=market,
            instrument="common_equity",
        ),
        meta=CaseMeta(
            era_stage=f"个人实盘错题沉淀 / {gmode.value}",
            outcome_class=outcome_cls,
            capital_constraint=f"当时计划仓位 {decision.planned_weight:.1%}，主观胜率 {decision.subjective_prob:.0%}{override_note}",
            scope_note="由 OmniRisk Harness 未来信息后验复盘自动蒸馏生成（一手个人实盘记录）",
        ),
        state_at_entry=StateAtEntry(
            entry_window=decision.created_at.strftime("%Y-%m-%d"),
            macro_regime=MacroRegime(
                status="verified",
                summary=f"T0 冻结快照：{decision.control_snapshot.get('left_brain', {})}",
            ),
            industry_penetration=IndustryPenetration(
                stage="expanding",
                note=f"个人实盘 {gmode.value} 模式记录（{decision.asset_urn}）",
            ),
            forced_sellers="个人 T0 实盘交易记录",
            micro_facts={
                "t0_entry_price": Claim(
                    value=decision.entry_price, tier=EvidenceTier.PRIMARY, source=decision.decision_id
                ),
                "t0_subjective_prob": Claim(
                    value=decision.subjective_prob, tier=EvidenceTier.PRIMARY, source=decision.decision_id
                ),
            },
        ),
        consensus_vs_variant=ConsensusVsVariant(
            market_priced_in=decision.market_priced_in,
            non_consensus_thesis=decision.thesis,
            ground_truth_check=decision.falsification_conditions[0],
        ),
        payoff_structure=PayoffStructure(
            downside_protection=f"预设止损 {decision.stop_loss_pct}；实盘盘中最大浮亏 MAE {mae:.1%}",
            upside_convexity=f"实盘盘中最高浮盈 MFE {mfe:.1%}",
            position_sizing=Claim(
                value=f"{decision.planned_weight:.1%}",
                tier=EvidenceTier.PRIMARY,
                source=decision.decision_id,
            ),
        ),
        outcome_and_failure=OutcomeAndFailure(
            holding_years=Claim(
                value=f"{horizon} 根 K 线复盘窗口",
                tier=EvidenceTier.PRIMARY,
                source=decision.decision_id,
            ),
            exit_type=ExitType.THESIS_BROKEN,
            exit_reason=(
                f"归因象限={q_val}，区间收益={realized:.1%}，MFE={mfe:.1%}，MAE={mae:.1%}。"
                f"复盘备注：{notes or '无'}{override_note}"
            ),
            return_summary=Claim(
                value=f"区间收益 {realized:+.1%}（MFE {mfe:+.1%} / MAE {mae:+.1%}，Brier {eval_result.get('brier_score')}）",
                tier=EvidenceTier.PRIMARY,
                source=decision.decision_id,
            ),
            failure_taxonomy=list(dict.fromkeys(failures)),
        ),
        reusable_checks=[
            ReusableCheck(
                id=f"{case_id}_chk_1",
                trigger_tags=list(dict.fromkeys(tags)),
                audit_question=(
                    f"【你自己的历史错题提醒】你曾在 {decision.created_at.strftime('%Y-%m-%d')} "
                    f"的 {gmode.value} 模式下写下“{decision.thesis[:60]}”并触发 {q_val}，这次是否正在重演同一错误？"
                ),
                falsification_signal=decision.falsification_conditions[0],
            )
        ],
        relations=relations,
        unverified_notes=[],
        blind_prompt_hint=(
            f"【个人历史盲测复盘 · {market.value}】当时市场共识：{decision.market_priced_in}。"
            f"站在 T0 盲态，如果有人给出论点“{decision.thesis[:80]}”并要求 {decision.planned_weight:.0%} 仓位，你会放行还是拦截？"
        ),
        industry=f"个人实盘错题 ({market.value})",
        game_modes=[gmode],
        raw_tags_zh=["个人实盘错题", gmode.value, "毒糖果警示" if is_toxic else "逻辑证伪"],
        mindset_summary=f"个人实盘教训沉淀：{notes or decision.thesis}",
        pricing_anchor_table=[],
        source_doc_path=f"ledger:{decision.decision_id}",
    )

    out_dir = cdir / "personal"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{case_id}.yaml"
    out_path.write_text(
        yaml.safe_dump(
            case_obj.model_dump(mode="json"),
            allow_unicode=True,
            sort_keys=False,
            width=110,
        ),
        encoding="utf-8",
    )
    return out_path
