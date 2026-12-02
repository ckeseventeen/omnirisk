"""Dual-frequency multi-market monitoring, regime synthesis, meta-labeling, and live IC telemetry."""

from omnirisk.monitor.calendar import check_event_risk_flags, is_market_open
from omnirisk.monitor.notifier import dispatch_alert_webhooks, format_decision_packet_text
from omnirisk.monitor.runner import load_watchlist_config, run_scan_once, run_watch_loop
from omnirisk.monitor.synthesis import (
    compute_composite_series,
    compute_walkforward_meta_filter,
    synthesize_signal_packet,
)
from omnirisk.monitor.telemetry import compute_factor_ic_report, settle_pending_signals

__all__ = [
    "is_market_open",
    "check_event_risk_flags",
    "compute_composite_series",
    "compute_walkforward_meta_filter",
    "synthesize_signal_packet",
    "settle_pending_signals",
    "compute_factor_ic_report",
    "format_decision_packet_text",
    "dispatch_alert_webhooks",
    "load_watchlist_config",
    "run_scan_once",
    "run_watch_loop",
]
