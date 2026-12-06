"""Pydantic v2 data contracts for OmniRisk structured cases, graph edges, and decisions."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class EvidenceTier(str, Enum):
    """Strict provenance grading to prevent turning secondary estimates into facts."""

    PRIMARY = "primary"
    SECONDARY = "secondary"
    DISPUTED = "disputed"
    UNVERIFIED = "unverified"


class MarketType(str, Enum):
    CN = "CN"
    US = "US"
    HK = "HK"
    JP = "JP"
    EU = "EU"
    EM = "EM"
    CRYPTO = "CRYPTO"
    GLOBAL_MACRO = "GLOBAL_MACRO"
    MULTI = "MULTI"


class RelationType(str, Enum):
    """Explicit domain-typed graph edges between structured cases."""

    COUNTER_EXAMPLE_OF = "COUNTER_EXAMPLE_OF"
    REUSES_PAYOFF_PLAYBOOK = "REUSES_PAYOFF_PLAYBOOK"
    CONTRASTS_WITH = "CONTRASTS_WITH"
    SHARES_REGIME_MECHANISM = "SHARES_REGIME_MECHANISM"
    EVOLVED_FROM = "EVOLVED_FROM"


class ExitType(str, Enum):
    THESIS_BROKEN = "thesis_broken"
    VALUATION_OR_TAX_REBALANCE = "valuation_or_tax_rebalance"
    EARLY_EXIT = "early_exit"
    PERMANENT_HOLD = "permanent_hold"
    STRUCTURED_CONVERSION = "structured_conversion"
    ONGOING = "ongoing"
    MACRO_EPISODE_ENDED = "macro_episode_ended"


class OutcomeClass(str, Enum):
    BIG_WINNER = "big_winner"
    WINNER = "winner"
    STRUCTURAL_MISTAKE = "structural_mistake"
    EARLY_EXIT_REGRET = "early_exit_regret"
    MIXED = "mixed"
    ONGOING = "ongoing"
    MACRO_SHOCK = "macro_shock"


class GameMode(str, Enum):
    """Explicit trading/investing playbook so audits apply the right ruler instead of deep-value dogma."""

    DEEP_VALUE = "deep_value"
    GROWTH_MOMENTUM = "growth_momentum"
    TREND_SWING = "trend_swing"
    TAIL_OPTION = "tail_option"


class Claim(BaseModel):
    """Atomic fact/number wrapper carrying provenance tier and conflicting figures."""

    model_config = ConfigDict(extra="forbid")

    value: str | int | float | bool | None
    tier: EvidenceTier
    unit: str | None = None
    alternatives: list[str | int | float] = Field(default_factory=list)
    source: str | None = None
    note: str | None = None


class AssetInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    ticker: str | None = None
    market: MarketType
    instrument: str = Field(
        description="e.g. common_equity, pref_plus_warrant, control_buyout, otm_put_tail_hedge"
    )


class CaseMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    era_stage: str
    outcome_class: OutcomeClass
    capital_constraint: str
    scope_note: str | None = None


class MacroRegime(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["verified", "partial", "todo_enrich"] = "todo_enrich"
    summary: str
    rate_cycle: str | None = None
    liquidity_state: str | None = None
    priced_in_frontrun: str | None = None


class IndustryPenetration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: Literal[
        "early_s_curve",
        "expanding",
        "mature",
        "paradigm_shift",
        "structural_decline",
        "macro_event",
        "todo_enrich",
    ]
    note: str


class StateAtEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry_window: str
    macro_regime: MacroRegime
    industry_penetration: IndustryPenetration
    forced_sellers: str
    micro_facts: dict[str, Claim] = Field(default_factory=dict)


class ConsensusVsVariant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    market_priced_in: str
    non_consensus_thesis: str
    ground_truth_check: str


class PayoffStructure(BaseModel):
    model_config = ConfigDict(extra="forbid")

    downside_protection: str
    upside_convexity: str
    position_sizing: Claim


class OutcomeAndFailure(BaseModel):
    model_config = ConfigDict(extra="forbid")

    holding_years: Claim
    exit_type: ExitType
    exit_reason: str
    return_summary: Claim
    failure_taxonomy: list[str] = Field(default_factory=list)


class ReusableCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    trigger_tags: list[str] = Field(min_length=1)
    audit_question: str
    falsification_signal: str


class CaseRelation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: RelationType
    target_case_id: str
    rationale: str


class CaseState(BaseModel):
    """Canonical structured snapshot of a master trade or macro regime episode."""

    model_config = ConfigDict(extra="forbid")

    case_id: str = Field(pattern=r"^[a-z0-9_]+$")
    title: str
    investor: str
    asset: AssetInfo
    meta: CaseMeta
    state_at_entry: StateAtEntry
    consensus_vs_variant: ConsensusVsVariant
    payoff_structure: PayoffStructure
    outcome_and_failure: OutcomeAndFailure
    reusable_checks: list[ReusableCheck] = Field(min_length=1)
    relations: list[CaseRelation] = Field(default_factory=list)
    unverified_notes: list[str] = Field(default_factory=list)
    blind_prompt_hint: str
    industry: str | None = None
    game_modes: list[GameMode] = Field(default_factory=list)
    raw_tags_zh: list[str] = Field(default_factory=list)
    mindset_summary: str | None = None
    pricing_anchor_table: list[dict[str, str]] = Field(default_factory=list)
    source_doc_path: str | None = None

    def collect_claims(self) -> list[tuple[str, Claim]]:
        """Enumerate all Claim objects in this case with dotted field paths."""
        claims: list[tuple[str, Claim]] = [
            ("payoff_structure.position_sizing", self.payoff_structure.position_sizing),
            ("outcome_and_failure.holding_years", self.outcome_and_failure.holding_years),
            ("outcome_and_failure.return_summary", self.outcome_and_failure.return_summary),
        ]
        for key, claim in self.state_at_entry.micro_facts.items():
            claims.append((f"state_at_entry.micro_facts.{key}", claim))
        return claims


class DecisionAction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"
    PASS = "PASS"


class AttributionQuadrant(str, Enum):
    GOOD_LOGIC_GOOD_OUTCOME = "good_logic_good_outcome"
    BAD_LOGIC_GOOD_OUTCOME = "bad_logic_good_outcome_toxic_candy"
    GOOD_LOGIC_BAD_OUTCOME = "good_logic_bad_outcome_sizing_or_timing"
    BAD_LOGIC_BAD_OUTCOME = "bad_logic_bad_outcome_falsified"


class DecisionRecord(BaseModel):
    """Immutable Point-in-Time T0 decision record for future-info replay."""

    model_config = ConfigDict(extra="forbid")

    decision_id: str
    created_at: datetime
    asset_urn: str = Field(description="e.g. cn:etf:510300, us:equity:NVDA, crypto:perp:BTCUSDT")
    action: DecisionAction
    game_mode: GameMode | None = None
    entry_price: float = Field(gt=0)
    planned_weight: float = Field(ge=0.0, le=1.0)
    thesis: str
    market_priced_in: str
    falsification_conditions: list[str] = Field(min_length=1)
    subjective_prob: float = Field(ge=0.0, le=1.0)
    stop_loss_pct: float | None = Field(default=None, lt=0.0, gt=-1.0)
    referenced_case_ids: list[str] = Field(default_factory=list)
    redteam_warnings: list[str] = Field(default_factory=list)
    redteam_overridden: bool = False
    violated_gates: list[str] = Field(default_factory=list)
    override_rationale: str | None = None
    control_snapshot: dict[str, Any] = Field(default_factory=dict)

    @field_validator("asset_urn")
    @classmethod
    def validate_urn(cls, v: str) -> str:
        parts = v.split(":")
        if len(parts) != 3 or not all(parts):
            raise ValueError("asset_urn must follow '<market>:<kind>:<symbol>', e.g. 'crypto:perp:BTCUSDT'")
        return v
