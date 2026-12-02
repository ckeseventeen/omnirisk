"""Pluggable market data feed adapters for CN, US, and CRYPTO markets."""

from omnirisk.feeds.base import MarketFeedAdapter, generate_offline_three_market_dataset
from omnirisk.feeds.cn_feed import CNPublicFeed
from omnirisk.feeds.crypto_feed import CryptoPublicFeed
from omnirisk.feeds.us_feed import USPublicFeed

__all__ = [
    "MarketFeedAdapter",
    "CNPublicFeed",
    "USPublicFeed",
    "CryptoPublicFeed",
    "generate_offline_three_market_dataset",
]
