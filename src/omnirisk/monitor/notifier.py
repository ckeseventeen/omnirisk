"""Webhook notifiers (DingTalk w/ HMAC-SHA256 signing, Feishu Card, WeCom, Telegram) with zero plaintext secrets."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
import urllib.parse
from pathlib import Path
from typing import Any

import httpx


def _get_notifier_env(var_name: str, env_file: Path | None = None) -> str:
    """Read webhook secret from process env first, falling back to ~/.omnirisk/notify.env for GUI MCP hosts."""
    val = os.environ.get(var_name, "").strip()
    if val:
        return val
    path = env_file or (Path.home() / ".omnirisk" / "notify.env")
    if not path.exists():
        return ""
    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == var_name:
                return v.strip().strip('"').strip("'")
    except Exception:
        return ""
    return ""


def sign_dingtalk_webhook_url(webhook_url: str, secret: str, timestamp_ms: int | None = None) -> str:
    """Append DingTalk HMAC-SHA256 `timestamp` and `sign` query params when a SEC secret is configured."""
    ts = int(timestamp_ms if timestamp_ms is not None else time.time() * 1000)
    string_to_sign = f"{ts}\n{secret}".encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), string_to_sign, digestmod=hashlib.sha256).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(digest).decode("utf-8"))
    sep = "&" if "?" in webhook_url else "?"
    return f"{webhook_url}{sep}timestamp={ts}&sign={sign}"


def format_decision_packet_text(packet: dict[str, Any]) -> str:
    """Render an actionable semi-auto decision card in crisp Chinese plain text/markdown."""
    dir_icon = {
        "LONG_BIAS": "🟢 多头共振",
        "RISK_OFF_OR_SHORT": "🔴 风险预警 / 空头共振",
        "NEUTRAL": "⚪ 中性观望",
    }.get(packet["direction"], packet["direction"])

    lines = [
        f"【OmniRisk 多因子监控】{packet['symbol']} ({packet['market']} · {packet['timeframe']}) | {dir_icon}",
        f"• 价格: {packet['entry_close']} | 游戏模式: {packet['game_mode']} | 因果三态: {packet['regime']} | PSI: {packet['psi_light']}",
        f"• 综合得分: {packet['composite_score']:+.2f} | 元标签校准胜率: {packet['meta_prob']:.1%} ({packet['meta_model_mode']})",
        f"• 有效独立因子维度: {packet['orthogonality']['effective_independent_factors']} / {packet['orthogonality']['n_active_factors']}",
    ]
    if packet.get("equal_risk_cap") is not None:
        p10_str = f"{packet['p10_return']:.1%}" if packet.get("p10_return") is not None else "N/A"
        stop_str = f"{packet['stop_touch_prob']:.1%}" if packet.get("stop_touch_prob") is not None else "N/A"
        lines.append(
            f"• 左脑风控: 等风险上限 {packet['equal_risk_cap']:.1%} | 20日P10 {p10_str} | 止损盘中洗出率 {stop_str}"
        )
    if packet.get("top_drivers"):
        top_str = " / ".join(f"{d['factor_name']}({d['z_score']:+.2f}σ)" for d in packet["top_drivers"][:4])
        lines.append(f"• 核心驱动因子: {top_str}")
    for pa in packet.get("position_alerts", []):
        lines.append(f"• {pa}")
    for w in packet.get("warnings", []):
        lines.append(f"• ⚠️ {w}")
    lines.append("（纯定量风控与信号审计，不构成投资建议）")
    return "\n".join(lines)


def dispatch_alert_webhooks(
    packet: dict[str, Any],
    notifier_cfg: dict[str, Any] | None = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Send rich alert cards to any configured env-var webhooks (Feishu / WeCom / Telegram)."""
    cfg = notifier_cfg or {}
    sent: list[str] = []
    errors: list[str] = []
    text = format_decision_packet_text(packet)

    with httpx.Client(timeout=timeout) as client:
        # 0. DingTalk Custom Robot (supports Keyword "OmniRisk" OR HMAC-SHA256 SEC secret signing)
        dt_url = _get_notifier_env(str(cfg.get("dingtalk_webhook_env", "OMNIRISK_DINGTALK_WEBHOOK")))
        dt_secret = _get_notifier_env(str(cfg.get("dingtalk_secret_env", "OMNIRISK_DINGTALK_SECRET")))
        if dt_url:
            target_url = sign_dingtalk_webhook_url(dt_url, dt_secret) if dt_secret else dt_url
            md_text = "\n\n".join(text.splitlines())
            payload = {
                "msgtype": "markdown",
                "markdown": {
                    "title": f"OmniRisk 雷达 · {packet['symbol']} ({packet['direction']})",
                    "text": f"### 🛡️ OmniRisk 雷达 · {packet['symbol']}\n\n{md_text}",
                },
            }
            try:
                r = client.post(target_url, json=payload)
                body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
                if r.status_code < 300 and body.get("errcode", 0) == 0:
                    sent.append("dingtalk")
                else:
                    errors.append(f"dingtalk:{r.status_code}:{body.get('errmsg', '')}")
            except Exception as exc:
                errors.append(f"dingtalk:{exc}")

        # 1. Feishu Interactive Card
        feishu_url = _get_notifier_env(str(cfg.get("feishu_webhook_env", "OMNIRISK_FEISHU_WEBHOOK")))
        if feishu_url:
            template_color = (
                "red"
                if packet.get("position_alerts") or packet["direction"] == "RISK_OFF_OR_SHORT"
                else ("green" if packet["direction"] == "LONG_BIAS" else "blue")
            )
            payload = {
                "msg_type": "interactive",
                "card": {
                    "header": {
                        "title": {
                            "tag": "plain_text",
                            "content": f"OmniRisk 雷达 · {packet['symbol']} ({packet['direction']})",
                        },
                        "template": template_color,
                    },
                    "elements": [{"tag": "markdown", "content": text}],
                },
            }
            try:
                r = client.post(feishu_url, json=payload)
                if r.status_code < 300:
                    sent.append("feishu")
                else:
                    errors.append(f"feishu:{r.status_code}")
            except Exception as exc:
                errors.append(f"feishu:{exc}")

        # 2. WeCom Markdown
        wecom_url = _get_notifier_env(str(cfg.get("wecom_webhook_env", "OMNIRISK_WECOM_WEBHOOK")))
        if wecom_url:
            try:
                r = client.post(wecom_url, json={"msgtype": "markdown", "markdown": {"content": text}})
                if r.status_code < 300:
                    sent.append("wecom")
                else:
                    errors.append(f"wecom:{r.status_code}")
            except Exception as exc:
                errors.append(f"wecom:{exc}")

        # 3. Telegram Bot
        tg_token = _get_notifier_env(str(cfg.get("telegram_bot_token_env", "OMNIRISK_TELEGRAM_TOKEN")))
        tg_chat = _get_notifier_env(str(cfg.get("telegram_chat_id_env", "OMNIRISK_TELEGRAM_CHAT_ID")))
        if tg_token and tg_chat:
            try:
                r = client.post(
                    f"https://api.telegram.org/bot{tg_token}/sendMessage",
                    json={"chat_id": tg_chat, "text": text},
                )
                if r.status_code < 300:
                    sent.append("telegram")
                else:
                    errors.append(f"telegram:{r.status_code}")
            except Exception as exc:
                errors.append(f"telegram:{exc}")

    return {"sent": sent, "errors": errors, "preview_text": text}
