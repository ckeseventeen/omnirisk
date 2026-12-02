"""Zero-key public A-share & ETF feed (Tencent daily qfq + 5m/15m klines + real-time quote snapshot)."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pandas as pd

from omnirisk.feeds.base import MarketFeedAdapter


def normalize_cn_symbol(symbol: str) -> str:
    s = symbol.strip().lower()
    if s.startswith(("sh", "sz", "bj")):
        return s
    if s.endswith(".sh"):
        return "sh" + s[:-3]
    if s.endswith(".sz"):
        return "sz" + s[:-3]
    if s.startswith(("6", "5")):
        return "sh" + s
    return "sz" + s


class CNPublicFeed(MarketFeedAdapter):
    """Fetches A-share/ETF daily qfq & intraday 5m/15m klines via Tencent public endpoints."""

    market = "CN"

    def __init__(self, timeout: float = 10.0) -> None:
        self.timeout = timeout

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.timeout,
            headers={"User-Agent": "Mozilla/5.0 OmniRisk/0.4"},
            follow_redirects=True,
        )

    def fetch_bars(
        self,
        feed_symbol: str,
        timeframe: str = "15m",
        limit: int = 240,
    ) -> pd.DataFrame:
        code = normalize_cn_symbol(feed_symbol)
        with self._client() as client:
            if timeframe in ("1d", "daily", "D"):
                return self._fetch_daily(client, code, limit)
            return self._fetch_intraday(client, code, timeframe, limit)

    def _fetch_daily(self, client: httpx.Client, code: str, limit: int) -> pd.DataFrame:
        url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={code},day,,,{min(limit, 640)},qfq"
        try:
            resp = client.get(url)
            if resp.status_code != 200:
                return pd.DataFrame()
            payload = resp.json().get("data", {}).get(code, {})
            raw = payload.get("qfqday") or payload.get("day") or []
            if not raw:
                return pd.DataFrame()
            rows = []
            for k in raw:
                o, c, h, lo = float(k[1]), float(k[2]), float(k[3]), float(k[4])
                vol = float(k[5]) if len(k) > 5 else 0.0
                rows.append(
                    {
                        "ts": pd.to_datetime(k[0]),
                        "open": o,
                        "high": h,
                        "low": lo,
                        "close": c,
                        "volume": vol,
                        "quote_volume": c * vol * 100.0,  # Tencent vol is in lots (100 shares)
                    }
                )
            return pd.DataFrame(rows).drop_duplicates("ts").sort_values("ts").set_index("ts")
        except Exception:
            return pd.DataFrame()

    def _fetch_intraday(
        self,
        client: httpx.Client,
        code: str,
        timeframe: str,
        limit: int,
    ) -> pd.DataFrame:
        tf_map = {"5m": "m5", "15m": "m15", "30m": "m30", "60m": "m60", "1h": "m60"}
        tk = tf_map.get(timeframe, "m15")
        url = f"https://ifzq.gtimg.cn/appstock/app/kline/mkline?param={code},{tk},,{min(limit, 320)}"
        try:
            resp = client.get(url)
            if resp.status_code == 200:
                raw = resp.json().get("data", {}).get(code, {}).get(tk, [])
                if raw:
                    rows = []
                    for k in raw:
                        ts = pd.to_datetime(str(k[0]), format="%Y%m%d%H%M")
                        o, c, h, lo = float(k[1]), float(k[2]), float(k[3]), float(k[4])
                        vol = float(k[5]) if len(k) > 5 else 0.0
                        rows.append(
                            {
                                "ts": ts,
                                "open": o,
                                "high": h,
                                "low": lo,
                                "close": c,
                                "volume": vol,
                                "quote_volume": c * vol * 100.0,
                            }
                        )
                    return pd.DataFrame(rows).drop_duplicates("ts").sort_values("ts").set_index("ts")
        except Exception:
            pass
        return pd.DataFrame()

    def fetch_derivatives(self, feed_symbol: str, limit: int = 20) -> pd.DataFrame:
        """Fetch real-time A-share quote metadata (turnover rate / ETF IOPV if published)."""
        code = normalize_cn_symbol(feed_symbol)
        try:
            with self._client() as client:
                resp = client.get(f"https://qt.gtimg.cn/q={code}")
                if resp.status_code != 200 or "~" not in resp.text:
                    return pd.DataFrame()
                parts = resp.text.split("~")
                if len(parts) < 40:
                    return pd.DataFrame()
                # Field 38 is turnover rate % when available
                turnover_pct = float(parts[38]) / 100.0 if parts[38] else None
                now_ts = pd.Timestamp(datetime.now(timezone.utc).replace(tzinfo=None, second=0, microsecond=0))
                df = pd.DataFrame([{"crowding_share": turnover_pct}], index=[now_ts])
                df.index.name = "ts"
                return df
        except Exception:
            return pd.DataFrame()
