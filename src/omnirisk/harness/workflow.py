"""Auditable 5-stage Harness Decision State Machine backed by local SQLite (~/.omnirisk/harness.db)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from omnirisk.harness.context_compiler import compile_decision_context
from omnirisk.harness.policy_gate import DecisionDraft, GateVerdict, evaluate_policy_gates, load_policy_config
from omnirisk.ledger import DecisionLedger
from omnirisk.schema import DecisionRecord

DEFAULT_HARNESS_DB = Path.home() / ".omnirisk" / "harness.db"
DEFAULT_LEDGER_DB = Path.home() / ".omnirisk" / "ledger.db"


class HarnessSessionStore:
    """Persists 5-stage decision sessions and every Policy Gate verdict for audit & Workbench Tab 6."""

    def __init__(self, db_path: Path | str = DEFAULT_HARNESS_DB) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS harness_sessions (
                session_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                symbol TEXT NOT NULL,
                market TEXT NOT NULL,
                game_mode TEXT NOT NULL,
                stage TEXT NOT NULL,
                context_json TEXT NOT NULL,
                draft_json TEXT,
                verdict_json TEXT,
                decision_id TEXT
            );

            CREATE TABLE IF NOT EXISTS gate_audit_log (
                audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                session_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                action TEXT NOT NULL,
                game_mode TEXT NOT NULL,
                planned_weight REAL NOT NULL,
                effective_weight_cap REAL NOT NULL,
                verdict_status TEXT NOT NULL,
                hard_blocks_json TEXT NOT NULL,
                warnings_json TEXT NOT NULL,
                override_applied INTEGER NOT NULL,
                override_rationale TEXT
            );
            """
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def create_session(self, symbol: str, market: str, game_mode: str, context: dict[str, Any]) -> str:
        sid = f"hs_{uuid.uuid4().hex[:10]}"
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            """
            INSERT INTO harness_sessions (
                session_id, created_at, updated_at, symbol, market, game_mode, stage, context_json
            ) VALUES (?, ?, ?, ?, ?, ?, 'CONTEXT_COMPILED', ?)
            """,
            (sid, now, now, symbol, market.upper(), game_mode, json.dumps(context, ensure_ascii=False)),
        )
        self.conn.commit()
        return sid

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM harness_sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["context"] = json.loads(d["context_json"])
        d["draft"] = json.loads(d["draft_json"]) if d["draft_json"] else None
        d["verdict"] = json.loads(d["verdict_json"]) if d["verdict_json"] else None
        return d

    def update_proposal(
        self,
        session_id: str,
        draft: DecisionDraft,
        verdict: GateVerdict,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        stage = "GATE_CHECKED" if verdict.status != "BLOCKED" else "REDTEAM_AUDITED"
        self.conn.execute(
            """
            UPDATE harness_sessions
            SET updated_at = ?, stage = ?, draft_json = ?, verdict_json = ?
            WHERE session_id = ?
            """,
            (
                now,
                stage,
                draft.model_dump_json(),
                verdict.model_dump_json(),
                session_id,
            ),
        )
        self.conn.execute(
            """
            INSERT INTO gate_audit_log (
                created_at, session_id, symbol, action, game_mode, planned_weight,
                effective_weight_cap, verdict_status, hard_blocks_json, warnings_json,
                override_applied, override_rationale
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now,
                session_id,
                draft.symbol,
                draft.action.value,
                draft.game_mode.value,
                draft.planned_weight,
                verdict.effective_weight_cap,
                verdict.status,
                json.dumps(verdict.hard_blocks, ensure_ascii=False),
                json.dumps(verdict.warnings, ensure_ascii=False),
                int(verdict.override_applied),
                verdict.override_rationale,
            ),
        )
        self.conn.commit()

    def mark_committed(self, session_id: str, decision_id: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "UPDATE harness_sessions SET updated_at = ?, stage = 'COMMITTED_T0', decision_id = ? WHERE session_id = ?",
            (now, decision_id, session_id),
        )
        self.conn.commit()

    def list_gate_audits(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM gate_audit_log ORDER BY audit_id DESC LIMIT ?", (int(limit),)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["hard_blocks"] = json.loads(d["hard_blocks_json"])
            d["warnings"] = json.loads(d["warnings_json"])
            out.append(d)
        return out


def start_harness_audit(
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
    cases_dir: Path | None = None,
    harness_db_path: Path | str | None = None,
    ledger_db_path: Path | str | None = None,
    feature_db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Stage 1->2: Compile DecisionContext and open a tracked Harness session."""
    ctx = compile_decision_context(
        symbol=symbol,
        market=market,
        game_mode=game_mode,
        bars=bars,
        benchmark_bars=benchmark_bars,
        leader_bars=leader_bars,
        derivatives=derivatives,
        tags=tags,
        keyword=keyword,
        stop_loss_pct=stop_loss_pct,
        cases_dir=cases_dir,
        ledger_db_path=ledger_db_path,
        feature_db_path=feature_db_path,
    )
    store = HarnessSessionStore(harness_db_path or DEFAULT_HARNESS_DB)
    try:
        sid = store.create_session(symbol, market, game_mode, ctx)
    finally:
        store.close()
    return {
        "session_id": sid,
        "stage": "CONTEXT_COMPILED",
        "context": ctx,
        "next_step": "完成红队对抗审问后，调用 harness_submit_proposal 提交 DecisionDraft 接受代码级硬门禁裁决。",
    }


def submit_harness_proposal(
    session_id: str,
    draft: DecisionDraft,
    policy_path: Path | str | None = None,
    harness_db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Stage 3->4: Evaluate DecisionDraft against deterministic Hard Policy Gates & persist audit log."""
    store = HarnessSessionStore(harness_db_path or DEFAULT_HARNESS_DB)
    try:
        sess = store.get_session(session_id)
        if sess is None:
            raise KeyError(f"Harness session '{session_id}' not found.")
        policy = load_policy_config(policy_path)
        verdict = evaluate_policy_gates(draft=draft, context=sess["context"], policy=policy)
        store.update_proposal(session_id, draft, verdict)
        return {
            "session_id": session_id,
            "stage": "GATE_CHECKED" if verdict.status != "BLOCKED" else "REDTEAM_AUDITED",
            "verdict": verdict.model_dump(mode="json"),
            "can_commit": verdict.status in ("PASS", "WARN", "OVERRIDDEN"),
            "next_step": (
                "门禁已放行，可调用 harness_commit_session 将 T0 决策契约永久冻结进 ledger.db。"
                if verdict.status != "BLOCKED"
                else "门禁拦截 (BLOCKED)！请按 hard_blocks 补齐一手证据/证伪条件或缩仓后重提；若坚持覆写，必须传 override_ack=True 且写明 >=8 字的 override_rationale（合规词门禁不可覆写）。"
            ),
        }
    finally:
        store.close()


def commit_harness_session(
    session_id: str,
    decision_id: str | None = None,
    override_ack: bool = False,
    override_rationale: str | None = None,
    policy_path: Path | str | None = None,
    harness_db_path: Path | str | None = None,
    ledger_db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Stage 4->5: Freeze a gate-approved (or explicitly overridden) Harness proposal into immutable ledger.db."""
    store = HarnessSessionStore(harness_db_path or DEFAULT_HARNESS_DB)
    try:
        sess = store.get_session(session_id)
        if sess is None:
            raise KeyError(f"Harness session '{session_id}' not found.")
        if sess["draft"] is None:
            raise ValueError("Cannot commit session before calling submit_harness_proposal.")

        draft = DecisionDraft.model_validate(sess["draft"])
        if override_ack or override_rationale:
            draft = draft.model_copy(
                update={"override_ack": override_ack, "override_rationale": override_rationale}
            )
        policy = load_policy_config(policy_path)
        verdict = evaluate_policy_gates(draft=draft, context=sess["context"], policy=policy)
        store.update_proposal(session_id, draft, verdict)

        if verdict.status == "BLOCKED":
            return {
                "status": "BLOCKED",
                "session_id": session_id,
                "verdict": verdict.model_dump(mode="json"),
                "error": f"Hard Policy Gates blocked commit: {verdict.hard_blocks}",
            }

        dec_id = decision_id or draft.decision_id or f"dec_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{draft.symbol.replace('.', '_')}"
        db_file = Path(ledger_db_path).expanduser().resolve() if ledger_db_path else DEFAULT_LEDGER_DB
        ledger = DecisionLedger(db_file)
        try:
            rec = DecisionRecord(
                decision_id=dec_id,
                created_at=datetime.now(timezone.utc),
                asset_urn=draft.asset_urn,
                action=draft.action,
                game_mode=draft.game_mode,
                entry_price=draft.entry_price,
                planned_weight=draft.planned_weight,
                thesis=draft.thesis,
                market_priced_in=draft.market_priced_in,
                falsification_conditions=draft.falsification_conditions or ["PASS 观望记录"],
                subjective_prob=draft.subjective_prob,
                stop_loss_pct=draft.stop_loss_pct,
                referenced_case_ids=draft.referenced_case_ids,
                redteam_warnings=verdict.warnings,
                redteam_overridden=verdict.override_applied,
                violated_gates=verdict.hard_blocks if verdict.override_applied else [],
                override_rationale=verdict.override_rationale if verdict.override_applied else None,
                control_snapshot={
                    "session_id": session_id,
                    "left_brain": sess["context"].get("left_brain", {}),
                    "factor_signal": sess["context"].get("factor_signal", {}),
                    "gate_verdict_status": verdict.status,
                    "effective_weight_cap": verdict.effective_weight_cap,
                },
            )
            ledger.commit_decision(rec)
            export_dir = db_file.parent / "exports"
            export_dir.mkdir(parents=True, exist_ok=True)
            export_path = export_dir / f"{dec_id}.md"
            export_path.write_text(ledger.export_decision_markdown(dec_id), encoding="utf-8")
        finally:
            ledger.close()

        store.mark_committed(session_id, dec_id)
        return {
            "status": "committed",
            "session_id": session_id,
            "stage": "COMMITTED_T0",
            "decision_id": dec_id,
            "verdict": verdict.model_dump(mode="json"),
            "ledger_db": str(db_file),
            "markdown_export": str(export_path),
        }
    finally:
        store.close()
