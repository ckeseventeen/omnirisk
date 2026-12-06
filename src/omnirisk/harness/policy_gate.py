"""Deterministic code-level Hard Policy Gates enforcing sizing, rigor, provenance, PSI/stress & compliance."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from omnirisk.schema import DecisionAction, EvidenceTier, GameMode

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_POLICY_PATH = PROJECT_ROOT / "config" / "policy.yaml"


class EvidenceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: str
    tier: EvidenceTier
    source: str | None = None


class DecisionDraft(BaseModel):
    """Structured decision proposal evaluated by deterministic Policy Gates prior to T0 ledger commit."""

    model_config = ConfigDict(extra="forbid")

    decision_id: str | None = None
    symbol: str
    asset_urn: str
    market: str
    action: DecisionAction
    game_mode: GameMode
    entry_price: float = Field(gt=0)
    planned_weight: float = Field(ge=0.0, le=1.0)
    thesis: str
    market_priced_in: str
    falsification_conditions: list[str] = Field(default_factory=list)
    subjective_prob: float = Field(ge=0.0, le=1.0)
    stop_loss_pct: float | None = Field(default=None, lt=0.0, gt=-1.0)
    evidence_claims: list[EvidenceItem] = Field(default_factory=list)
    referenced_case_ids: list[str] = Field(default_factory=list)
    redteam_rebuttal: str = ""
    override_ack: bool = False
    override_rationale: str | None = None


class GateCheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gate_id: str
    severity: Literal["HARD_BLOCK", "SOFT_WARN"]
    passed: bool
    detail: str


class GateVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["PASS", "WARN", "BLOCKED", "OVERRIDDEN"]
    effective_weight_cap: float
    hard_blocks: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    checks: list[GateCheckResult] = Field(default_factory=list)
    override_applied: bool = False
    override_rationale: str | None = None


def load_policy_config(policy_path: Path | str | None = None) -> dict[str, Any]:
    path = Path(policy_path).expanduser().resolve() if policy_path else DEFAULT_POLICY_PATH
    if not path.exists():
        return {
            "strictness": "strict",
            "sizing": {
                "max_single_asset_weight": 0.20,
                "max_portfolio_gross_exposure": 1.00,
                "mode_cap_multipliers": {
                    "deep_value": 1.25,
                    "growth_momentum": 1.0,
                    "trend_swing": 1.0,
                    "tail_option": 0.5,
                },
                "psi_red_cap_multiplier": 0.50,
                "stress_corr_jump_sigma": 2.0,
            },
            "rigor": {
                "min_falsification_conditions": 2,
                "min_condition_length": 8,
                "vague_condition_patterns": ["基本面变差", "走势不好", "跌破就卖", "看情况", "感觉不对"],
                "require_primary_or_verified_on_buy": True,
            },
            "events": {"warn_within_days": 3},
            "compliance": {
                "prohibited_advisory_phrases": ["强烈推荐", "建议买入", "建议卖出", "必涨", "目标价", "保本", "稳赚"]
            },
        }
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _is_concrete_condition(text: str, min_len: int, vague_patterns: list[str]) -> bool:
    s = text.strip()
    if len(s) < min_len:
        return False
    for pat in vague_patterns:
        if s == pat or (len(s) <= len(pat) + 3 and pat in s):
            return False
    # Prefer presence of numeric/date/price/metric anchor or clear operational comparison
    has_anchor = bool(re.search(r"(\d|%|<|>|<=|>=|跌破|低于|高于|连续|两季|净利|毛利|订单|公告|收盘|止损|Q[1-4]|202\d)", s))
    return has_anchor


def evaluate_policy_gates(
    draft: DecisionDraft,
    context: dict[str, Any],
    policy: dict[str, Any] | None = None,
) -> GateVerdict:
    """Deterministically enforce all 7 Harness Policy Gates on a proposed DecisionDraft."""
    pol = policy or load_policy_config()
    strict_mode = str(pol.get("strictness", "strict")).lower() == "strict"
    sizing_cfg = pol.get("sizing", {})
    rigor_cfg = pol.get("rigor", {})
    comp_cfg = pol.get("compliance", {})

    checks: list[GateCheckResult] = []
    is_risk_taking = draft.action in (DecisionAction.BUY, DecisionAction.HOLD)

    # Extract deterministic left-brain constraints from compiled context
    left = context.get("left_brain", {})
    factor_sig = context.get("factor_signal", {})
    portfolio = context.get("portfolio_exposure", {})
    event_flags = context.get("event_flags", [])

    base_eq_cap = float(left.get("equal_risk_cap") or sizing_cfg.get("max_single_asset_weight", 0.20))
    max_single = float(sizing_cfg.get("max_single_asset_weight", 0.20))
    max_gross = float(sizing_cfg.get("max_portfolio_gross_exposure", 1.00))
    mode_mults = sizing_cfg.get("mode_cap_multipliers", {})
    mode_mult = float(mode_mults.get(draft.game_mode.value, 1.0))

    effective_cap = min(max_single, base_eq_cap * mode_mult)

    # Gate 1: PSI red light / cross-market stress correlation damper
    psi_light = str(left.get("psi_light", "GREEN")).upper()
    stress_z = float((factor_sig.get("factor_z_scores") or {}).get("stress_corr_jump", 0.0) or 0.0)
    stress_thr = float(sizing_cfg.get("stress_corr_jump_sigma", 2.0))
    psi_stressed = (psi_light == "RED") or (stress_z >= stress_thr)
    if psi_stressed:
        damper = float(sizing_cfg.get("psi_red_cap_multiplier", 0.50))
        effective_cap *= damper
        passed_stress = (not is_risk_taking) or (draft.planned_weight <= effective_cap + 1e-9)
        checks.append(
            GateCheckResult(
                gate_id="psi_stress_damper_gate",
                severity="HARD_BLOCK" if strict_mode else "SOFT_WARN",
                passed=passed_stress,
                detail=(
                    f"PSI={psi_light}, stress_corr_jump={stress_z:+.2f}σ -> 仓位上限自动折半至 {effective_cap:.1%} "
                    f"(计划仓位 {draft.planned_weight:.1%})"
                ),
            )
        )
    else:
        checks.append(
            GateCheckResult(
                gate_id="psi_stress_damper_gate",
                severity="HARD_BLOCK",
                passed=True,
                detail=f"PSI={psi_light}, stress_corr_jump={stress_z:+.2f}σ 正常，无压力折半限制",
            )
        )

    # Gate 2: Equal-risk + mode sizing cap
    passed_size = (not is_risk_taking) or (draft.planned_weight <= effective_cap + 1e-9)
    checks.append(
        GateCheckResult(
            gate_id="sizing_cap_gate",
            severity="HARD_BLOCK" if strict_mode else "SOFT_WARN",
            passed=passed_size,
            detail=(
                f"计划仓位 {draft.planned_weight:.1%} <= 有效上限 {effective_cap:.1%} "
                f"(等风险 {base_eq_cap:.1%} × 模式系数 {mode_mult:.2f}, 单票硬顶 {max_single:.0%})"
                if passed_size
                else f"计划仓位 {draft.planned_weight:.1%} 超出有效风控上限 {effective_cap:.1%}！请缩仓或显式签署覆写理由"
            ),
        )
    )

    # Gate 3: Portfolio concentration & gross exposure (zero hidden leverage)
    existing_gross = float(portfolio.get("total_active_weight", 0.0))
    existing_sym = float(portfolio.get("current_symbol_weight", 0.0))
    projected_sym = existing_sym + draft.planned_weight if draft.action == DecisionAction.BUY else draft.planned_weight
    projected_gross = existing_gross + draft.planned_weight if draft.action == DecisionAction.BUY else existing_gross
    passed_exp = (not is_risk_taking) or (
        projected_sym <= max_single + 1e-9 and projected_gross <= max_gross + 1e-9
    )
    checks.append(
        GateCheckResult(
            gate_id="portfolio_exposure_gate",
            severity="HARD_BLOCK" if strict_mode else "SOFT_WARN",
            passed=passed_exp,
            detail=(
                f"组合暴露合规：单标的总计 {projected_sym:.1%} <= {max_single:.0%}，总多头暴露 {projected_gross:.1%} <= {max_gross:.0%}"
                if passed_exp
                else f"暴露越界：单标的总计 {projected_sym:.1%} (顶 {max_single:.0%}) 或组合总暴露 {projected_gross:.1%} (顶 {max_gross:.0%})"
            ),
        )
    )

    # Gate 4: Falsification rigor gate
    min_conds = int(rigor_cfg.get("min_falsification_conditions", 2))
    min_len = int(rigor_cfg.get("min_condition_length", 8))
    vague_pats = list(rigor_cfg.get("vague_condition_patterns", []))
    concrete = [
        c for c in draft.falsification_conditions if _is_concrete_condition(c, min_len, vague_pats)
    ]
    if is_risk_taking:
        passed_falsify = len(concrete) >= min_conds
    else:
        passed_falsify = len(draft.falsification_conditions) >= 1
    checks.append(
        GateCheckResult(
            gate_id="falsification_rigor_gate",
            severity="HARD_BLOCK" if strict_mode else "SOFT_WARN",
            passed=passed_falsify,
            detail=(
                f"通过：已提供 {len(concrete)} 条可量化/可核实证伪条件"
                if passed_falsify
                else f"证伪条件不足或过于空泛（仅 {len(concrete)}/{min_conds} 条含具体价位/指标/时间锚点），拒绝入账"
            ),
        )
    )

    # Gate 5: Evidence provenance gate (no pure unverified rumor BUY)
    req_primary = bool(rigor_cfg.get("require_primary_or_verified_on_buy", True))
    if draft.action == DecisionAction.BUY and req_primary:
        has_solid = any(
            c.tier in (EvidenceTier.PRIMARY, EvidenceTier.SECONDARY) for c in draft.evidence_claims
        )
        has_primary = any(c.tier == EvidenceTier.PRIMARY for c in draft.evidence_claims)
        only_unverified = bool(draft.evidence_claims) and all(
            c.tier == EvidenceTier.UNVERIFIED for c in draft.evidence_claims
        )
        passed_prov = has_primary or (has_solid and not only_unverified)
        checks.append(
            GateCheckResult(
                gate_id="provenance_tier_gate",
                severity="HARD_BLOCK" if strict_mode else "SOFT_WARN",
                passed=passed_prov,
                detail=(
                    f"信源核验通过（含 {sum(c.tier == EvidenceTier.PRIMARY for c in draft.evidence_claims)} 条 primary 一手事实）"
                    if passed_prov
                    else "BUY 决策缺少经核实的 primary/secondary 证据（不能仅凭 unverified 传闻或空白证据建仓）"
                ),
            )
        )
    else:
        checks.append(
            GateCheckResult(
                gate_id="provenance_tier_gate",
                severity="HARD_BLOCK",
                passed=True,
                detail=f"动作 {draft.action.value} 无需强制 BUY 信源门槛",
            )
        )

    # Gate 6: Event window warning gate (earnings / FOMC / unlock)
    has_events = bool(event_flags)
    checks.append(
        GateCheckResult(
            gate_id="event_window_gate",
            severity="SOFT_WARN",
            passed=not has_events,
            detail=(
                "近期无高危宏观/财报事件窗口"
                if not has_events
                else " | ".join(str(e.get("warning") or e.get("event")) for e in event_flags)
            ),
        )
    )

    # Gate 7: Compliance language gate (no unlicensed stock-picking / price target phrasing)
    prohibited = list(comp_cfg.get("prohibited_advisory_phrases", []))
    text_blob = " ".join(
        [draft.thesis, draft.market_priced_in, draft.redteam_rebuttal, *draft.falsification_conditions]
    )
    hits = [p for p in prohibited if p in text_blob]
    checks.append(
        GateCheckResult(
            gate_id="compliance_text_gate",
            severity="HARD_BLOCK",
            passed=len(hits) == 0,
            detail=(
                "合规措辞检查通过（无荐股/目标价表述）"
                if not hits
                else f"检测到禁止的无证投顾/承诺表述：{hits}，请改写为客观风险度量与证伪语言"
            ),
        )
    )

    hard_blocks = [c.gate_id for c in checks if (not c.passed) and c.severity == "HARD_BLOCK"]
    warnings = [f"{c.gate_id}: {c.detail}" for c in checks if (not c.passed) and c.severity == "SOFT_WARN"]

    override_applied = False
    if hard_blocks:
        # Compliance text gate can NEVER be overridden
        non_overridable = "compliance_text_gate" in hard_blocks
        if (
            not non_overridable
            and draft.override_ack
            and draft.override_rationale
            and len(draft.override_rationale.strip()) >= 8
        ):
            status: Literal["PASS", "WARN", "BLOCKED", "OVERRIDDEN"] = "OVERRIDDEN"
            override_applied = True
            warnings.append(
                f"已显式覆写硬门禁 {hard_blocks}，理由已永久刻录账本：{draft.override_rationale.strip()}"
            )
        else:
            status = "BLOCKED"
    elif warnings:
        status = "WARN"
    else:
        status = "PASS"

    return GateVerdict(
        status=status,
        effective_weight_cap=round(effective_cap, 4),
        hard_blocks=hard_blocks,
        warnings=warnings,
        checks=checks,
        override_applied=override_applied,
        override_rationale=draft.override_rationale.strip() if draft.override_rationale else None,
    )
