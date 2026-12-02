"""Zero-key public Crypto market & derivatives feed (Binance Futures/Spot + OKX fallback + Deribit DVOL)."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pandas as pd

from omnirisk.feeds.base import MarketFeedAdapter


class CryptoPublicFeed(MarketFeedAdapter):
    """Fetches real-time klines (with exact taker_buy_volume), funding rate, OI, L2 OBI, and Deribit DVOL."""

    market = "CRYPTO"

    def __init__(self, timeout: float = 10.0) -> None:
        self.timeout = timeout

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.timeout,
            headers={"User-Agent": "OmniRisk-QuantMonitor/0.4"},
            follow_redirects=True,
        )

    def fetch_bars(
        self,
        feed_symbol: str,
        timeframe: str = "15m",
        limit: int = 240,
    ) -> pd.DataFrame:
        sym = feed_symbol.upper().replace("-", "").replace("/", "")
        interval = "1d" if timeframe in ("1d", "daily", "D") else timeframe

        # 1. Try Binance Futures (includes exact taker_buy_volume for CVD)
        endpoints = [
            f"https://fapi.binance.com/fapi/v1/klines?symbol={sym}&interval={interval}&limit={min(limit, 1000)}",
            f"https://api.binance.com/api/v3/klines?symbol={sym}&interval={interval}&limit={min(limit, 1000)}",
        ]
        with self._client() as client:
            for url in endpoints:
                try:
                    resp = client.get(url)
                    if resp.status_code == 200:
                        raw = resp.json()
                        if isinstance(raw, list) and raw:
                            rows = [
                                {
                                    "ts": pd.to_datetime(int(k[0]), unit="ms", utc=True).tz_localize(None),
                                    "open": float(k[1]),
                                    "high": float(k[2]),
                                    "low": float(k[3]),
                                    "close": float(k[4]),
                                    "volume": float(k[5]),
                                    "quote_volume": float(k[7]),
                                    "taker_buy_volume": float(k[9]),
                                }
                                for k in raw
                            ]
                            return pd.DataFrame(rows).drop_duplicates("ts").sort_values("ts").set_index("ts")
                except Exception:
                    continue

            # 2. Fallback: OKX public candles
            okx_inst = f"{sym[:-4]}-USDT" if sym.endswith("USDT") else sym
            okx_bar = {"1d": "1D", "15m": "15m", "5m": "5m", "1h": "1H"}.get(interval, "15m")
            try:
                resp = client.get(
                    f"https://www.okx.com/api/v5/market/candles?instId={okx_inst}&bar={okx_bar}&limit={min(limit, 300)}"
                )
                if resp.status_code == 200:
                    data = resp.json().get("data", [])
                    if data:
                        rows = [
                            {
                                "ts": pd.to_datetime(int(k[0]), unit="ms", utc=True).tz_localize(None),
                                "open": float(k[1]),
                                "high": float(k[2]),
                                "low": float(k[3]),
                                "close": float(k[4]),
                                "volume": float(k[5]),
                                "quote_volume": float(k[7]) if len(k) > 7 else float(k[4]) * float(k[5]),
                                "taker_buy_volume": None,
                            }
                            for k in data
                        ]
                        return pd.DataFrame(rows).drop_duplicates("ts").sort_values("ts").set_index("ts")
            except Exception:
                pass

        return pd.DataFrame()

    def fetch_derivatives(self, feed_symbol: str, limit: int = 60) -> pd.DataFrame:
        """Fetch historical funding rate, current OI, 20-level L2 orderbook imbalance, and Deribit DVOL."""
        sym = feed_symbol.upper().replace("-", "").replace("/", "")
        rows_by_ts: dict[pd.Timestamp, dict[str, float | None]] = {}

        with self._client() as client:
            # Historical funding rates from Binance Futures
            try:
                fr_resp = client.get(
                    f"https://fapi.binance.com/fapi/v1/fundingRate?symbol={sym}&limit={min(limit, 100)}"
                )
                if fr_resp.status_code == 200:
                    for item in fr_resp.json():
                        ts = pd.to_datetime(int(item["fundingTime"]), unit="ms", utc=True).tz_localize(None)
                        rows_by_ts[ts] = {"funding_rate": float(item["fundingRate"])}
            except Exception:
                pass

            # Current snapshot: OI + Mark/Index + L2 depth OBI + Deribit DVOL
            now_ts = pd.Timestamp(datetime.now(timezone.utc).replace(tzinfo=None, second=0, microsecond=0))
            snap: dict[str, float | None] = {}
            try:
                oi_r = client.get(f"https://fapi.binance.com/fapi/v1/openInterest?symbol={sym}")
                if oi_r.status_code == 200:
                    snap["open_interest"] = float(oi_r.json()["openInterest"])
            except Exception:
                pass

            try:
                prem_r = client.get(f"https://fapi.binance.com/fapi/v1/premiumIndex?symbol={sym}")
                if prem_r.status_code == 200:
                    pd_json = prem_r.json()
                    snap["mark_price"] = float(pd_json["markPrice"])
                    snap["index_price"] = float(pd_json["indexPrice"])
                    snap["funding_rate"] = float(pd_json["lastFundingRate"])
            except Exception:
                pass

            try:
                dep_r = client.get(f"https://fapi.binance.com/fapi/v1/depth?symbol={sym}&limit=20")
                if dep_r.status_code == 200:
                    dep = dep_r.json()
                    bid_vol = sum(float(b[1]) for b in dep.get("bids", []))
                    ask_vol = sum(float(a[1]) for a in dep.get("asks", []))
                    if bid_vol + ask_vol > 0:
                        snap["orderbook_imbalance"] = (bid_vol - ask_vol) / (bid_vol + ask_vol)
            except Exception:
                pass

            # Deribit public DVOL for BTC / ETH
            base_ccy = "BTC" if sym.startswith("BTC") else ("ETH" if sym.startswith("ETH") else None)
            if base_ccy:
                try:
                    end_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
                    start_ms = end_ms - 3600 * 1000 * 6
                    dv_r = client.get(
                        "https://www.deribit.com/api/v2/public/get_volatility_index_data",
                        params={
                            "currency": base_ccy,
                            "start_timestamp": start_ms,
                            "end_timestamp": end_ms,
                            "resolution": "3600",
                        },
                    )
                    if dv_r.status_code == 200:
                        dv_data = dv_r.json().get("result", {}).get("data", [])
                        if dv_data:
                            snap["iv_dvol"] = float(dv_data[-1][4])
                except Exception:
                    pass

            if snap:
                rows_by_ts[now_ts] = {**rows_by_ts.get(now_ts, {}), **snap}

        if not rows_by_ts:
            return pd.DataFrame()
        df = pd.DataFrame.from_dict(rows_by_ts, orient="index").sort_index()
        df.index.name = "ts"
        return df
