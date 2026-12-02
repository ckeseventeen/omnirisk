"""Zero-key public US equity & ETF feed (Yahoo Chart v8 -> Tencent US qfq -> Stooq CSV; hot-swappable to LongPort/IBKR)."""

from __future__ import annotations

import io

import httpx
import pandas as pd

from omnirisk.feeds.base import MarketFeedAdapter


class USPublicFeed(MarketFeedAdapter):
    """Lightweight public US OHLCV feed with automatic multi-source fallback."""

    market = "US"

    def __init__(self, timeout: float = 10.0) -> None:
        self.timeout = timeout

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.timeout,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
                )
            },
            follow_redirects=True,
        )

    def fetch_bars(
        self,
        feed_symbol: str,
        timeframe: str = "15m",
        limit: int = 240,
    ) -> pd.DataFrame:
        sym = feed_symbol.strip().upper()
        is_daily = timeframe in ("1d", "daily", "D")

        with self._client() as client:
            # 1. Try Yahoo Chart v8 across query1 & query2 (supports intraday + daily)
            df = self._fetch_yahoo(client, sym, timeframe, limit)
            if not df.empty:
                return df

            # 2. Daily fallback: Tencent US qfq kline (reliable from CN networks)
            if is_daily:
                df = self._fetch_tencent_us_daily(client, sym, limit)
                if not df.empty:
                    return df
                # 3. Daily fallback: Stooq public CSV
                df = self._fetch_stooq_daily(client, sym, limit)
                if not df.empty:
                    return df

        return pd.DataFrame()

    def _fetch_yahoo(
        self,
        client: httpx.Client,
        sym: str,
        timeframe: str,
        limit: int,
    ) -> pd.DataFrame:
        if timeframe in ("1d", "daily", "D"):
            interval, rng = "1d", "2y"
        elif timeframe == "5m":
            interval, rng = "5m", "5d"
        elif timeframe == "15m":
            interval, rng = "15m", "1mo"
        else:
            interval, rng = "60m", "3mo"

        for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
            url = f"https://{host}/v8/finance/chart/{sym}"
            try:
                resp = client.get(url, params={"interval": interval, "range": rng, "includePrePost": "false"})
                if resp.status_code != 200:
                    continue
                result = resp.json().get("chart", {}).get("result", [])
                if not result:
                    continue
                block = result[0]
                timestamps = block.get("timestamp") or []
                quote = (block.get("indicators", {}).get("quote") or [{}])[0]
                if not timestamps or not quote:
                    continue

                rows = []
                for ts_i, o, h, lo, c, v in zip(
                    timestamps,
                    quote.get("open", []),
                    quote.get("high", []),
                    quote.get("low", []),
                    quote.get("close", []),
                    quote.get("volume", []),
                ):
                    if c is None or o is None or h is None or lo is None:
                        continue
                    vf = float(v or 0.0)
                    cf = float(c)
                    rows.append(
                        {
                            "ts": pd.to_datetime(int(ts_i), unit="s", utc=True).tz_localize(None),
                            "open": float(o),
                            "high": float(h),
                            "low": float(lo),
                            "close": cf,
                            "volume": vf,
                            "quote_volume": cf * vf,
                        }
                    )
                if rows:
                    df = pd.DataFrame(rows).drop_duplicates("ts").sort_values("ts").set_index("ts")
                    return df.tail(limit)
            except Exception:
                continue
        return pd.DataFrame()

    def _fetch_tencent_us_daily(self, client: httpx.Client, sym: str, limit: int) -> pd.DataFrame:
        for suffix in (".OQ", ".N", ".AM", ""):
            code = f"us{sym}{suffix}"
            url = f"https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get?param={code},day,,,{min(limit, 500)},qfq"
            try:
                resp = client.get(url)
                if resp.status_code != 200:
                    continue
                payload = resp.json().get("data", {}).get(code, {})
                raw = payload.get("qfqday") or payload.get("day") or []
                if not raw:
                    continue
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
                            "quote_volume": c * vol,
                        }
                    )
                if rows:
                    return pd.DataFrame(rows).drop_duplicates("ts").sort_values("ts").set_index("ts").tail(limit)
            except Exception:
                continue
        return pd.DataFrame()

    def _fetch_stooq_daily(self, client: httpx.Client, sym: str, limit: int) -> pd.DataFrame:
        url = f"https://stooq.com/q/d/l/?s={sym.lower()}.us&i=d"
        try:
            resp = client.get(url)
            if resp.status_code != 200 or "Date,Open,High,Low,Close" not in resp.text:
                return pd.DataFrame()
            raw = pd.read_csv(io.StringIO(resp.text))
            if raw.empty:
                return pd.DataFrame()
            raw = raw.rename(
                columns={"Date": "ts", "Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"}
            )
            raw["ts"] = pd.to_datetime(raw["ts"])
            if "volume" not in raw.columns:
                raw["volume"] = 0.0
            raw["volume"] = pd.to_numeric(raw["volume"], errors="coerce").fillna(0.0)
            raw["quote_volume"] = raw["close"].astype(float) * raw["volume"]
            cols = ["open", "high", "low", "close", "volume", "quote_volume"]
            return raw.drop_duplicates("ts").sort_values("ts").set_index("ts")[cols].tail(limit)
        except Exception:
            return pd.DataFrame()
