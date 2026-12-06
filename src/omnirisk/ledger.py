"""Append-Only Point-in-Time T0 Decision Ledger backed by local SQLite."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from omnirisk.schema import AttributionQuadrant, DecisionRecord


class DecisionLedger:
    """Immutable T0 decision journal that separates T0 commitment from T1 post-hoc reviews."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS decisions (
                decision_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                asset_urn TEXT NOT NULL,
                action TEXT NOT NULL,
                entry_price REAL NOT NULL,
                planned_weight REAL NOT NULL,
                subjective_prob REAL NOT NULL,
                redteam_overridden INTEGER NOT NULL,
                payload_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS reviews (
                review_id INTEGER PRIMARY KEY AUTOINCREMENT,
                decision_id TEXT NOT NULL,
                reviewed_at TEXT NOT NULL,
                horizon_days INTEGER NOT NULL,
                realized_return REAL NOT NULL,
                mfe_return REAL NOT NULL,
                mae_return REAL NOT NULL,
                stop_hit_intraday INTEGER NOT NULL,
                thesis_outcome_bool INTEGER NOT NULL,
                logic_was_sound INTEGER NOT NULL,
                quadrant TEXT NOT NULL,
                brier_score REAL NOT NULL,
                notes TEXT NOT NULL,
                FOREIGN KEY (decision_id) REFERENCES decisions(decision_id)
            );
            """
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def commit_decision(self, record: DecisionRecord) -> str:
        """Insert an immutable T0 decision. Fails if decision_id already exists."""
        self.conn.execute(
            """
            INSERT INTO decisions (
                decision_id, created_at, asset_urn, action, entry_price,
                planned_weight, subjective_prob, redteam_overridden, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.decision_id,
                record.created_at.isoformat(),
                record.asset_urn,
                record.action.value,
                record.entry_price,
                record.planned_weight,
                record.subjective_prob,
                int(record.redteam_overridden),
                record.model_dump_json(),
            ),
        )
        self.conn.commit()
        return record.decision_id

    def get_decision(self, decision_id: str) -> DecisionRecord | None:
        row = self.conn.execute(
            "SELECT payload_json FROM decisions WHERE decision_id = ?", (decision_id,)
        ).fetchone()
        if not row:
            return None
        return DecisionRecord.model_validate_json(row["payload_json"])

    def list_decisions(self) -> list[DecisionRecord]:
        rows = self.conn.execute(
            "SELECT payload_json FROM decisions ORDER BY created_at DESC"
        ).fetchall()
        return [DecisionRecord.model_validate_json(r["payload_json"]) for r in rows]

    def record_review(
        self,
        decision_id: str,
        horizon_days: int,
        realized_return: float,
        mfe_return: float,
        mae_return: float,
        stop_hit_intraday: bool,
        thesis_outcome_bool: bool,
        logic_was_sound: bool,
        quadrant: AttributionQuadrant,
        brier_score: float,
        notes: str = "",
        reviewed_at: datetime | None = None,
    ) -> int:
        ts = (reviewed_at or datetime.now(timezone.utc)).isoformat()
        cur = self.conn.execute(
            """
            INSERT INTO reviews (
                decision_id, reviewed_at, horizon_days, realized_return,
                mfe_return, mae_return, stop_hit_intraday, thesis_outcome_bool,
                logic_was_sound, quadrant, brier_score, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                decision_id,
                ts,
                horizon_days,
                realized_return,
                mfe_return,
                mae_return,
                int(stop_hit_intraday),
                int(thesis_outcome_bool),
                int(logic_was_sound),
                quadrant.value,
                brier_score,
                notes,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def list_reviews(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT r.*, d.asset_urn, d.action, d.subjective_prob, d.redteam_overridden
            FROM reviews r
            JOIN decisions d ON r.decision_id = d.decision_id
            ORDER BY r.reviewed_at DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def export_decision_markdown(self, decision_id: str) -> str:
        rec = self.get_decision(decision_id)
        if rec is None:
            raise KeyError(f"Decision not found: {decision_id}")
        mode_str = f" | **游戏模式**：`{rec.game_mode.value}`" if rec.game_mode else ""
        lines = [
            f"# 决策契约：{rec.decision_id}",
            "",
            f"- **冻结时间 (T0)**：`{rec.created_at.isoformat()}`",
            f"- **标的**：`{rec.asset_urn}` | **动作**：`{rec.action.value}`{mode_str}",
            f"- **入场参考价**：`{rec.entry_price}` | **计划仓位**：`{rec.planned_weight:.1%}`",
            f"- **主观胜率**：`{rec.subjective_prob:.0%}` | **忽略红队警告**：`{rec.redteam_overridden}`",
            *(
                [
                    f"- **覆写门禁**：`{', '.join(rec.violated_gates)}` | **覆写理由**：{rec.override_rationale or '未填'}"
                ]
                if rec.violated_gates or rec.override_rationale
                else []
            ),
            "",
            "## 核心逻辑与预期差",
            f"- **市场已定价共识**：{rec.market_priced_in}",
            f"- **我的非共识论点**：{rec.thesis}",
            "",
            "## 强制证伪条件",
            *[f"- {c}" for c in rec.falsification_conditions],
            "",
            "## 红队警告与引用历史案例",
            f"- **关联案例**：{', '.join(rec.referenced_case_ids) or '无'}",
            *[f"- ⚠️ {w}" for w in rec.redteam_warnings],
            "",
            "## T0 左脑风控快照",
            "```json",
            json.dumps(rec.control_snapshot, ensure_ascii=False, indent=2),
            "```",
        ]
        return "\n".join(lines)
