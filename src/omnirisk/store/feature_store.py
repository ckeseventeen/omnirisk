"""Local DuckDB Feature Store for multi-market bars, derivatives, causal factors, signals & IC telemetry."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd


class DuckDBFeatureStore:
    """Single-file analytical store powering dual-frequency monitoring and live factor IC decay tracking."""

    def __init__(self, db_path: Path | str = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = duckdb.connect(self.db_path)
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bars (
                symbol VARCHAR NOT NULL,
                market VARCHAR NOT NULL,
                timeframe VARCHAR NOT NULL,
                ts TIMESTAMP NOT NULL,
                open DOUBLE NOT NULL,
                high DOUBLE NOT NULL,
                low DOUBLE NOT NULL,
                close DOUBLE NOT NULL,
                volume DOUBLE DEFAULT 0.0,
                quote_volume DOUBLE DEFAULT 0.0,
                taker_buy_volume DOUBLE,
                PRIMARY KEY (symbol, market, timeframe, ts)
            );

            CREATE TABLE IF NOT EXISTS derivatives (
                symbol VARCHAR NOT NULL,
                market VARCHAR NOT NULL,
                ts TIMESTAMP NOT NULL,
                funding_rate DOUBLE,
                open_interest DOUBLE,
                mark_price DOUBLE,
                index_price DOUBLE,
                orderbook_imbalance DOUBLE,
                iv_dvol DOUBLE,
                skew_25d DOUBLE,
                etf_iopv DOUBLE,
                crowding_share DOUBLE,
                PRIMARY KEY (symbol, market, ts)
            );

            CREATE TABLE IF NOT EXISTS daily_context (
                symbol VARCHAR NOT NULL,
                market VARCHAR NOT NULL,
                as_of_date DATE NOT NULL,
                regime VARCHAR NOT NULL,
                p_up DOUBLE,
                p_range DOUBLE,
                p_down DOUBLE,
                psi DOUBLE,
                psi_light VARCHAR NOT NULL,
                p10_return DOUBLE,
                p50_return DOUBLE,
                p90_return DOUBLE,
                stop_touch_prob DOUBLE,
                equal_risk_cap DOUBLE,
                payload_json VARCHAR NOT NULL,
                updated_at TIMESTAMP NOT NULL,
                PRIMARY KEY (symbol, market, as_of_date)
            );

            CREATE TABLE IF NOT EXISTS factor_values (
                symbol VARCHAR NOT NULL,
                market VARCHAR NOT NULL,
                timeframe VARCHAR NOT NULL,
                ts TIMESTAMP NOT NULL,
                factor_name VARCHAR NOT NULL,
                category VARCHAR NOT NULL,
                raw_value DOUBLE,
                z_score DOUBLE,
                PRIMARY KEY (symbol, market, timeframe, ts, factor_name)
            );

            CREATE TABLE IF NOT EXISTS signal_log (
                signal_id VARCHAR PRIMARY KEY,
                symbol VARCHAR NOT NULL,
                market VARCHAR NOT NULL,
                timeframe VARCHAR NOT NULL,
                ts TIMESTAMP NOT NULL,
                game_mode VARCHAR NOT NULL,
                regime VARCHAR NOT NULL,
                psi_light VARCHAR NOT NULL,
                direction VARCHAR NOT NULL,
                composite_score DOUBLE NOT NULL,
                meta_prob DOUBLE NOT NULL,
                expected_net_return DOUBLE NOT NULL,
                entry_close DOUBLE NOT NULL,
                equal_risk_cap DOUBLE,
                factors_json VARCHAR NOT NULL,
                payload_json VARCHAR NOT NULL,
                created_at TIMESTAMP NOT NULL
            );

            CREATE TABLE IF NOT EXISTS signal_outcomes (
                signal_id VARCHAR NOT NULL,
                horizon_bars INTEGER NOT NULL,
                settled_at TIMESTAMP NOT NULL,
                exit_ts TIMESTAMP NOT NULL,
                realized_return DOUBLE NOT NULL,
                net_return DOUBLE NOT NULL,
                mfe_return DOUBLE NOT NULL,
                mae_return DOUBLE NOT NULL,
                benchmark_return DOUBLE,
                excess_return DOUBLE,
                PRIMARY KEY (signal_id, horizon_bars)
            );

            CREATE TABLE IF NOT EXISTS alert_dedup (
                dedup_key VARCHAR PRIMARY KEY,
                last_triggered_at TIMESTAMP NOT NULL,
                last_direction VARCHAR NOT NULL,
                last_score DOUBLE NOT NULL
            );
            """
        )

    def close(self) -> None:
        self.conn.close()

    @staticmethod
    def _normalize_ts_series(series: pd.Series | pd.Index) -> pd.Series:
        dt = pd.to_datetime(series, utc=True).tz_convert(None)
        return pd.Series(dt)

    def upsert_bars(
        self,
        symbol: str,
        market: str,
        timeframe: str,
        df: pd.DataFrame,
    ) -> int:
        """Upsert OHLCV bars into DuckDB cleanly with idempotent primary-key replacement."""
        if df.empty:
            return 0
        work = df.copy()
        if "ts" not in work.columns:
            work = work.reset_index()
            first_col = work.columns[0]
            work = work.rename(columns={first_col: "ts"})
        work["ts"] = pd.to_datetime(work["ts"], utc=True).dt.tz_localize(None)
        work["symbol"] = symbol
        work["market"] = market.upper()
        work["timeframe"] = timeframe
        if "volume" not in work.columns:
            work["volume"] = 0.0
        if "quote_volume" not in work.columns:
            work["quote_volume"] = work["close"].astype(float) * work["volume"].astype(float)
        if "taker_buy_volume" not in work.columns:
            work["taker_buy_volume"] = None

        cols = [
            "symbol",
            "market",
            "timeframe",
            "ts",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "quote_volume",
            "taker_buy_volume",
        ]
        upload_df = work[cols].drop_duplicates(subset=["symbol", "market", "timeframe", "ts"])
        self.conn.register("_tmp_bars_df", upload_df)
        try:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO bars
                SELECT symbol, market, timeframe, ts, open, high, low, close,
                       volume, quote_volume, taker_buy_volume
                FROM _tmp_bars_df
                """
            )
        finally:
            self.conn.unregister("_tmp_bars_df")
        return int(len(upload_df))

    def load_bars(
        self,
        symbol: str,
        market: str,
        timeframe: str,
        limit: int | None = None,
    ) -> pd.DataFrame:
        """Load OHLCV bars sorted chronologically with DatetimeIndex."""
        sql = """
            SELECT ts, open, high, low, close, volume, quote_volume, taker_buy_volume
            FROM bars
            WHERE symbol = ? AND market = ? AND timeframe = ?
            ORDER BY ts ASC
        """
        params: list[Any] = [symbol, market.upper(), timeframe]
        if limit is not None:
            sql = f"""
                SELECT * FROM (
                    SELECT ts, open, high, low, close, volume, quote_volume, taker_buy_volume
                    FROM bars
                    WHERE symbol = ? AND market = ? AND timeframe = ?
                    ORDER BY ts DESC
                    LIMIT {int(limit)}
                ) ORDER BY ts ASC
            """
        df = self.conn.execute(sql, params).df()
        if df.empty:
            return df
        df["ts"] = pd.to_datetime(df["ts"])
        return df.set_index("ts")

    def upsert_derivatives(
        self,
        symbol: str,
        market: str,
        df: pd.DataFrame,
    ) -> int:
        """Upsert derivatives / positioning / options snapshots (funding, OI, OBI, DVOL, IOPV)."""
        if df.empty:
            return 0
        work = df.copy()
        if "ts" not in work.columns:
            work = work.reset_index()
            work = work.rename(columns={work.columns[0]: "ts"})
        work["ts"] = pd.to_datetime(work["ts"], utc=True).dt.tz_localize(None)
        work["symbol"] = symbol
        work["market"] = market.upper()
        optional_cols = [
            "funding_rate",
            "open_interest",
            "mark_price",
            "index_price",
            "orderbook_imbalance",
            "iv_dvol",
            "skew_25d",
            "etf_iopv",
            "crowding_share",
        ]
        for col in optional_cols:
            if col not in work.columns:
                work[col] = None
        cols = ["symbol", "market", "ts", *optional_cols]
        upload_df = work[cols].drop_duplicates(subset=["symbol", "market", "ts"])
        self.conn.register("_tmp_deriv_df", upload_df)
        try:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO derivatives
                SELECT symbol, market, ts, funding_rate, open_interest, mark_price,
                       index_price, orderbook_imbalance, iv_dvol, skew_25d, etf_iopv, crowding_share
                FROM _tmp_deriv_df
                """
            )
        finally:
            self.conn.unregister("_tmp_deriv_df")
        return int(len(upload_df))

    def load_derivatives(self, symbol: str, market: str, limit: int | None = None) -> pd.DataFrame:
        sql = """
            SELECT ts, funding_rate, open_interest, mark_price, index_price,
                   orderbook_imbalance, iv_dvol, skew_25d, etf_iopv, crowding_share
            FROM derivatives
            WHERE symbol = ? AND market = ?
            ORDER BY ts ASC
        """
        if limit is not None:
            sql = f"""
                SELECT * FROM (
                    SELECT ts, funding_rate, open_interest, mark_price, index_price,
                           orderbook_imbalance, iv_dvol, skew_25d, etf_iopv, crowding_share
                    FROM derivatives
                    WHERE symbol = ? AND market = ?
                    ORDER BY ts DESC
                    LIMIT {int(limit)}
                ) ORDER BY ts ASC
            """
        df = self.conn.execute(sql, [symbol, market.upper()]).df()
        if df.empty:
            return df
        df["ts"] = pd.to_datetime(df["ts"])
        return df.set_index("ts")

    def save_daily_context(self, symbol: str, market: str, ctx: dict[str, Any]) -> None:
        as_of = str(ctx["as_of_date"])
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        self.conn.execute(
            """
            INSERT OR REPLACE INTO daily_context (
                symbol, market, as_of_date, regime, p_up, p_range, p_down,
                psi, psi_light, p10_return, p50_return, p90_return,
                stop_touch_prob, equal_risk_cap, payload_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                symbol,
                market.upper(),
                as_of,
                ctx["regime"],
                ctx.get("p_up"),
                ctx.get("p_range"),
                ctx.get("p_down"),
                ctx.get("psi"),
                ctx["psi_light"],
                ctx.get("p10_return"),
                ctx.get("p50_return"),
                ctx.get("p90_return"),
                ctx.get("stop_touch_prob"),
                ctx.get("equal_risk_cap"),
                json.dumps(ctx, ensure_ascii=False),
                now,
            ],
        )

    def get_latest_daily_context(self, symbol: str, market: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT payload_json FROM daily_context
            WHERE symbol = ? AND market = ?
            ORDER BY as_of_date DESC
            LIMIT 1
            """,
            [symbol, market.upper()],
        ).fetchone()
        if not row:
            return None
        return json.loads(row[0])

    def save_factor_snapshot(
        self,
        symbol: str,
        market: str,
        timeframe: str,
        ts: pd.Timestamp | datetime,
        factor_rows: list[dict[str, Any]],
    ) -> int:
        if not factor_rows:
            return 0
        ts_naive = pd.to_datetime(ts, utc=True).tz_localize(None)
        records = [
            {
                "symbol": symbol,
                "market": market.upper(),
                "timeframe": timeframe,
                "ts": ts_naive,
                "factor_name": r["factor_name"],
                "category": r["category"],
                "raw_value": r.get("raw_value"),
                "z_score": r.get("z_score"),
            }
            for r in factor_rows
        ]
        df = pd.DataFrame(records)
        self.conn.register("_tmp_fv_df", df)
        try:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO factor_values
                SELECT symbol, market, timeframe, ts, factor_name, category, raw_value, z_score
                FROM _tmp_fv_df
                """
            )
        finally:
            self.conn.unregister("_tmp_fv_df")
        return len(records)

    def log_signal(self, packet: dict[str, Any]) -> str:
        """Persist a synthesized monitoring signal for future T+k IC & decay telemetry."""
        ts_naive = pd.to_datetime(packet["ts"], utc=True).tz_localize(None)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        self.conn.execute(
            """
            INSERT OR REPLACE INTO signal_log (
                signal_id, symbol, market, timeframe, ts, game_mode, regime, psi_light,
                direction, composite_score, meta_prob, expected_net_return, entry_close,
                equal_risk_cap, factors_json, payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                packet["signal_id"],
                packet["symbol"],
                packet["market"].upper(),
                packet["timeframe"],
                ts_naive,
                packet["game_mode"],
                packet["regime"],
                packet["psi_light"],
                packet["direction"],
                float(packet["composite_score"]),
                float(packet["meta_prob"]),
                float(packet["expected_net_return"]),
                float(packet["entry_close"]),
                packet.get("equal_risk_cap"),
                json.dumps(packet.get("factor_z_scores", {}), ensure_ascii=False),
                json.dumps(packet, ensure_ascii=False, default=str),
                now,
            ],
        )
        return str(packet["signal_id"])

    def should_emit_alert(
        self,
        dedup_key: str,
        direction: str,
        score: float,
        cooldown_minutes: int = 60,
        now: datetime | None = None,
    ) -> bool:
        """Cooldown + direction-change state machine preventing repetitive alert spam."""
        cur_time = (now or datetime.now(timezone.utc)).replace(tzinfo=None)
        row = self.conn.execute(
            "SELECT last_triggered_at, last_direction FROM alert_dedup WHERE dedup_key = ?",
            [dedup_key],
        ).fetchone()
        if row is not None:
            last_ts, last_dir = row[0], row[1]
            elapsed_min = (cur_time - last_ts).total_seconds() / 60.0
            if last_dir == direction and elapsed_min < cooldown_minutes:
                return False

        self.conn.execute(
            """
            INSERT OR REPLACE INTO alert_dedup (dedup_key, last_triggered_at, last_direction, last_score)
            VALUES (?, ?, ?, ?)
            """,
            [dedup_key, cur_time, direction, float(score)],
        )
        return True

    def list_signals(self, limit: int = 200) -> pd.DataFrame:
        return self.conn.execute(
            f"SELECT * FROM signal_log ORDER BY ts DESC LIMIT {int(limit)}"
        ).df()

    def save_signal_outcome(
        self,
        signal_id: str,
        horizon_bars: int,
        exit_ts: pd.Timestamp | datetime,
        realized_return: float,
        net_return: float,
        mfe_return: float,
        mae_return: float,
        benchmark_return: float | None = None,
        excess_return: float | None = None,
    ) -> None:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        exit_naive = pd.to_datetime(exit_ts, utc=True).tz_localize(None)
        self.conn.execute(
            """
            INSERT OR REPLACE INTO signal_outcomes (
                signal_id, horizon_bars, settled_at, exit_ts, realized_return,
                net_return, mfe_return, mae_return, benchmark_return, excess_return
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                signal_id,
                int(horizon_bars),
                now,
                exit_naive,
                float(realized_return),
                float(net_return),
                float(mfe_return),
                float(mae_return),
                None if benchmark_return is None else float(benchmark_return),
                None if excess_return is None else float(excess_return),
            ],
        )

    def load_settled_signals(self, horizon_bars: int = 5) -> pd.DataFrame:
        return self.conn.execute(
            """
            SELECT s.signal_id, s.symbol, s.market, s.timeframe, s.ts, s.game_mode,
                   s.regime, s.psi_light, s.direction, s.composite_score, s.meta_prob,
                   s.expected_net_return, s.factors_json,
                   o.horizon_bars, o.realized_return, o.net_return,
                   o.mfe_return, o.mae_return, o.benchmark_return, o.excess_return
            FROM signal_log s
            JOIN signal_outcomes o ON s.signal_id = o.signal_id
            WHERE o.horizon_bars = ?
            ORDER BY s.ts ASC
            """,
            [int(horizon_bars)],
        ).df()
