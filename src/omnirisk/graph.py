"""Schema-first Case Graph index backed by local SQLite (zero Neo4j, zero LLM auto-extraction)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import yaml

from omnirisk.control.game_modes import get_game_mode_profile, infer_case_game_modes
from omnirisk.schema import CaseState, EvidenceTier, GameMode, RelationType


class CaseGraphError(ValueError):
    """Raised when YAML cases fail schema validation or referential integrity."""


def load_cases(cases_dir: Path) -> list[CaseState]:
    """Load and strictly validate all YAML case files under cases_dir."""
    if not cases_dir.exists():
        raise CaseGraphError(f"Cases directory not found: {cases_dir}")

    yaml_files = sorted(
        list(cases_dir.rglob("*.yaml")) + list(cases_dir.rglob("*.yml"))
    )
    if not yaml_files:
        raise CaseGraphError(f"No YAML case files found in: {cases_dir}")

    cases: list[CaseState] = []
    seen_ids: set[str] = set()
    errors: list[str] = []

    for path in yaml_files:
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            case = CaseState.model_validate(raw)
        except Exception as exc:
            errors.append(f"{path}: {exc}")
            continue

        if case.case_id in seen_ids:
            errors.append(f"{path}: duplicate case_id '{case.case_id}'")
            continue
        seen_ids.add(case.case_id)
        cases.append(case)

    # Referential integrity check on explicit graph edges
    for case in cases:
        for rel in case.relations:
            if rel.target_case_id not in seen_ids:
                errors.append(
                    f"{case.case_id}: dangling relation {rel.type.value} -> '{rel.target_case_id}'"
                )

    if errors:
        raise CaseGraphError("Case graph validation failed:\n" + "\n".join(errors))

    return cases


class CaseGraphIndex:
    """Lightweight SQLite graph store supporting 2-hop positive + counter-example retrieval."""

    def __init__(self, db_path: Path | str = ":memory:") -> None:
        self.db_path = str(db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cases (
                case_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                investor TEXT NOT NULL,
                market TEXT NOT NULL,
                instrument TEXT NOT NULL,
                era_stage TEXT NOT NULL,
                outcome_class TEXT NOT NULL,
                macro_status TEXT NOT NULL,
                industry_stage TEXT NOT NULL,
                exit_type TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS case_tags (
                case_id TEXT NOT NULL,
                tag TEXT NOT NULL,
                kind TEXT NOT NULL, -- 'trigger' | 'failure'
                PRIMARY KEY (case_id, tag, kind)
            );

            CREATE TABLE IF NOT EXISTS case_edges (
                src_case_id TEXT NOT NULL,
                rel_type TEXT NOT NULL,
                dst_case_id TEXT NOT NULL,
                rationale TEXT NOT NULL,
                PRIMARY KEY (src_case_id, rel_type, dst_case_id)
            );

            CREATE INDEX IF NOT EXISTS idx_tags_tag ON case_tags(tag);
            CREATE INDEX IF NOT EXISTS idx_edges_src ON case_edges(src_case_id);
            CREATE INDEX IF NOT EXISTS idx_edges_dst ON case_edges(dst_case_id);
            """
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def rebuild_from_cases(self, cases: list[CaseState]) -> int:
        """Replace index contents deterministically from validated CaseState list."""
        cur = self.conn.cursor()
        cur.execute("DELETE FROM cases")
        cur.execute("DELETE FROM case_tags")
        cur.execute("DELETE FROM case_edges")

        for case in cases:
            cur.execute(
                """
                INSERT INTO cases (
                    case_id, title, investor, market, instrument, era_stage,
                    outcome_class, macro_status, industry_stage, exit_type, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case.case_id,
                    case.title,
                    case.investor,
                    case.asset.market.value,
                    case.asset.instrument,
                    case.meta.era_stage,
                    case.meta.outcome_class.value,
                    case.state_at_entry.macro_regime.status,
                    case.state_at_entry.industry_penetration.stage,
                    case.outcome_and_failure.exit_type.value,
                    case.model_dump_json(),
                ),
            )
            for chk in case.reusable_checks:
                for tag in chk.trigger_tags:
                    cur.execute(
                        "INSERT OR IGNORE INTO case_tags (case_id, tag, kind) VALUES (?, ?, 'trigger')",
                        (case.case_id, tag.lower()),
                    )
            for fail in case.outcome_and_failure.failure_taxonomy:
                cur.execute(
                    "INSERT OR IGNORE INTO case_tags (case_id, tag, kind) VALUES (?, ?, 'failure')",
                    (case.case_id, fail.lower()),
                )
            for mode in infer_case_game_modes(case):
                cur.execute(
                    "INSERT OR IGNORE INTO case_tags (case_id, tag, kind) VALUES (?, ?, 'game_mode')",
                    (case.case_id, mode.value),
                )
            for rel in case.relations:
                cur.execute(
                    """
                    INSERT OR IGNORE INTO case_edges (src_case_id, rel_type, dst_case_id, rationale)
                    VALUES (?, ?, ?, ?)
                    """,
                    (case.case_id, rel.type.value, rel.target_case_id, rel.rationale),
                )

        self.conn.commit()
        return len(cases)

    def get_case(self, case_id: str) -> CaseState | None:
        row = self.conn.execute(
            "SELECT payload_json FROM cases WHERE case_id = ?", (case_id,)
        ).fetchone()
        if not row:
            return None
        return CaseState.model_validate_json(row["payload_json"])

    def list_cases(self) -> list[CaseState]:
        rows = self.conn.execute(
            "SELECT payload_json FROM cases ORDER BY case_id ASC"
        ).fetchall()
        return [CaseState.model_validate_json(r["payload_json"]) for r in rows]

    def get_neighbors(
        self,
        case_id: str,
        rel_types: list[RelationType] | None = None,
    ) -> list[dict[str, Any]]:
        """Return both outgoing and incoming explicit graph edges for a case."""
        type_filter = [rt.value for rt in rel_types] if rel_types else None
        rows = self.conn.execute(
            """
            SELECT src_case_id, rel_type, dst_case_id, rationale
            FROM case_edges
            WHERE src_case_id = ? OR dst_case_id = ?
            """,
            (case_id, case_id),
        ).fetchall()

        neighbors: list[dict[str, Any]] = []
        for r in rows:
            if type_filter and r["rel_type"] not in type_filter:
                continue
            is_outgoing = r["src_case_id"] == case_id
            other_id = r["dst_case_id"] if is_outgoing else r["src_case_id"]
            other = self.get_case(other_id)
            if other is None:
                continue
            neighbors.append(
                {
                    "direction": "outgoing" if is_outgoing else "incoming",
                    "relation": r["rel_type"],
                    "rationale": r["rationale"],
                    "neighbor_case_id": other.case_id,
                    "neighbor_title": other.title,
                    "neighbor_outcome": other.meta.outcome_class.value,
                    "neighbor_failure_taxonomy": other.outcome_and_failure.failure_taxonomy,
                    "neighbor_checks": [c.model_dump() for c in other.reusable_checks],
                }
            )
        return neighbors

    def query_with_counterexamples(
        self,
        tags: list[str] | None = None,
        failure_mode: str | None = None,
        instrument: str | None = None,
        keyword: str | None = None,
        game_mode: str | None = None,
        limit: int = 5,
    ) -> dict[str, Any]:
        """2-hop retrieval: Hop 1 matches cases by structured criteria & game_mode; Hop 2 pulls counter-examples."""
        all_cases = self.list_cases()
        norm_tags = {t.strip().lower() for t in (tags or []) if t.strip()}
        norm_failure = failure_mode.strip().lower() if failure_mode else None
        norm_instrument = instrument.strip().lower() if instrument else None
        norm_kw = keyword.strip().lower() if keyword else None
        norm_mode = game_mode.strip().lower() if game_mode else None
        mode_profile = get_game_mode_profile(norm_mode) if norm_mode else None

        has_specific_filter = bool(norm_tags or norm_failure or norm_instrument or norm_kw)

        scored: list[tuple[float, list[str], CaseState]] = []
        for case in all_cases:
            score = 0.0
            reasons: list[str] = []

            case_modes = {m.value for m in infer_case_game_modes(case)}
            case_trigger_tags = {
                t.lower() for chk in case.reusable_checks for t in chk.trigger_tags
            }
            case_failures = {f.lower() for f in case.outcome_and_failure.failure_taxonomy}

            if norm_tags:
                exact_hits = norm_tags & (case_trigger_tags | case_failures)
                partial_hits = {
                    nt
                    for nt in norm_tags
                    if any(nt in ct or ct in nt for ct in (case_trigger_tags | case_failures))
                } - exact_hits
                if exact_hits:
                    score += 3.0 * len(exact_hits)
                    reasons.append(f"exact_tags={sorted(exact_hits)}")
                if partial_hits:
                    score += 1.5 * len(partial_hits)
                    reasons.append(f"partial_tags={sorted(partial_hits)}")

            if norm_failure and any(norm_failure in f for f in case_failures):
                score += 4.0
                reasons.append(f"failure_match={norm_failure}")

            if norm_instrument and norm_instrument in case.asset.instrument.lower():
                score += 3.0
                reasons.append(f"instrument={case.asset.instrument}")

            if norm_kw:
                blob = json.dumps(case.model_dump(), ensure_ascii=False).lower()
                if norm_kw in blob:
                    score += 2.0
                    reasons.append(f"keyword={norm_kw}")

            if norm_mode:
                if norm_mode in case_modes:
                    # Boost matching game mode strongly; if no other filter given, surface balanced mode cases
                    if not has_specific_filter:
                        score += 5.0
                        # Prefer explicitly authored game_modes and cases with rich relations
                        if case.game_modes:
                            score += 2.0
                        if case.relations:
                            score += 1.0
                        reasons.append(f"game_mode={norm_mode}")
                    elif score > 0:
                        score += 4.0
                        if case.game_modes:
                            score += 1.0
                        reasons.append(f"game_mode={norm_mode}")
                elif has_specific_filter and score > 0:
                    # Penalize off-mode matches so deep-value dogma doesn't drown growth_momentum queries
                    score *= 0.45

            if score > 0:
                # Personal failure memory gets top recall priority so the user's OWN mistakes surface first
                if case.investor == "personal_self":
                    score += 6.0
                    reasons.append("personal_failure_priority")
                scored.append((score, reasons, case))

        scored.sort(key=lambda item: (-item[0], item[2].case_id))

        # When game_mode is active, ensure Hop 1 includes both positive winners and counter-examples if available
        if norm_mode and len(scored) > limit:
            mistake_classes = {"structural_mistake", "early_exit_regret", "mixed"}
            winners = [item for item in scored if item[2].meta.outcome_class.value not in mistake_classes]
            mistakes = [item for item in scored if item[2].meta.outcome_class.value in mistake_classes]
            n_mistakes = max(1, limit // 2) if mistakes else 0
            n_winners = limit - n_mistakes
            primary_hits = winners[:n_winners] + mistakes[:n_mistakes]
            if len(primary_hits) < limit:
                picked_ids = {item[2].case_id for item in primary_hits}
                for item in scored:
                    if item[2].case_id not in picked_ids:
                        primary_hits.append(item)
                        picked_ids.add(item[2].case_id)
                        if len(primary_hits) >= limit:
                            break
            primary_hits.sort(key=lambda item: (-item[0], item[2].case_id))
        else:
            primary_hits = scored[:limit]

        # Hop 2: traverse explicit edges (especially COUNTER_EXAMPLE_OF) for matched cases
        matched_ids = {c.case_id for _, _, c in primary_hits}
        counter_examples: list[dict[str, Any]] = []
        seen_counter_pairs: set[tuple[str, str]] = set()
        results: list[dict[str, Any]] = []

        for score, reasons, case in primary_hits:
            edges = self.get_neighbors(case.case_id)
            for edge in edges:
                if edge["relation"] in (
                    RelationType.COUNTER_EXAMPLE_OF.value,
                    RelationType.CONTRASTS_WITH.value,
                ):
                    pair = (case.case_id, edge["neighbor_case_id"])
                    if pair not in seen_counter_pairs:
                        seen_counter_pairs.add(pair)
                        counter_examples.append(
                            {
                                "from_case": case.case_id,
                                "relation": edge["relation"],
                                "counter_case_id": edge["neighbor_case_id"],
                                "counter_title": edge["neighbor_title"],
                                "counter_outcome": edge["neighbor_outcome"],
                                "rationale": edge["rationale"],
                                "already_in_primary_hits": edge["neighbor_case_id"] in matched_ids,
                                "audit_questions": [
                                    c["audit_question"] for c in edge["neighbor_checks"]
                                ],
                            }
                        )

            results.append(
                {
                    "case_id": case.case_id,
                    "title": case.title,
                    "investor": case.investor,
                    "game_modes": [m.value for m in infer_case_game_modes(case)],
                    "score": round(score, 2),
                    "match_reasons": reasons,
                    "outcome_class": case.meta.outcome_class.value,
                    "capital_constraint": case.meta.capital_constraint,
                    "consensus_vs_variant": case.consensus_vs_variant.model_dump(),
                    "payoff_structure": case.payoff_structure.model_dump(),
                    "failure_taxonomy": case.outcome_and_failure.failure_taxonomy,
                    "reusable_checks": [c.model_dump() for c in case.reusable_checks],
                    "relations": edges,
                    "provenance_warnings": [
                        f"{path} [{claim.tier.value}]: {claim.note or claim.source or ''}".strip()
                        for path, claim in case.collect_claims()
                        if claim.tier in (EvidenceTier.DISPUTED, EvidenceTier.UNVERIFIED)
                    ],
                }
            )

        out: dict[str, Any] = {
            "query": {
                "tags": sorted(norm_tags),
                "failure_mode": norm_failure,
                "instrument": norm_instrument,
                "keyword": norm_kw,
                "game_mode": norm_mode,
            },
            "hop1_matches": results,
            "hop2_counter_examples": counter_examples,
        }
        if mode_profile is not None:
            out["game_mode_rubric"] = {
                "game_mode": mode_profile["game_mode"],
                "label_zh": mode_profile["label_zh"],
                "wrong_ruler_warning": mode_profile["wrong_ruler_warning"],
                "sizing_and_exit_discipline": mode_profile["sizing_and_exit_discipline"],
                "mandatory_redteam_questions": mode_profile["mandatory_redteam_questions"],
            }
        return out

    def audit_gaps(self) -> dict[str, Any]:
        """Audit macro enrichment TODOs and disputed/unverified claims across the entire graph."""
        cases = self.list_cases()
        macro_todos: list[dict[str, str]] = []
        disputed_claims: list[dict[str, Any]] = []
        unverified_claims: list[dict[str, Any]] = []
        tier_counts = {t.value: 0 for t in EvidenceTier}

        for case in cases:
            if case.state_at_entry.macro_regime.status == "todo_enrich":
                macro_todos.append(
                    {
                        "case_id": case.case_id,
                        "entry_window": case.state_at_entry.entry_window,
                        "summary": case.state_at_entry.macro_regime.summary,
                    }
                )
            for path, claim in case.collect_claims():
                tier_counts[claim.tier.value] += 1
                if claim.tier == EvidenceTier.DISPUTED:
                    disputed_claims.append(
                        {
                            "case_id": case.case_id,
                            "field": path,
                            "value": claim.value,
                            "alternatives": claim.alternatives,
                            "note": claim.note,
                        }
                    )
                elif claim.tier == EvidenceTier.UNVERIFIED:
                    unverified_claims.append(
                        {
                            "case_id": case.case_id,
                            "field": path,
                            "value": claim.value,
                            "note": claim.note,
                        }
                    )

        edge_count = self.conn.execute("SELECT COUNT(*) FROM case_edges").fetchone()[0]
        return {
            "total_cases": len(cases),
            "total_edges": edge_count,
            "claim_tier_counts": tier_counts,
            "macro_todo_enrich_count": len(macro_todos),
            "macro_todos": macro_todos,
            "disputed_claims_count": len(disputed_claims),
            "disputed_claims": disputed_claims,
            "unverified_claims_count": len(unverified_claims),
            "unverified_claims": unverified_claims,
        }
