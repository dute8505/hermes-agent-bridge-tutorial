#!/usr/bin/env python3
"""Hermes Agent Bridge Tool — Webhook Fire-and-Forget Pattern

Sends a message to a partner Hermes Agent via webhook,
triggering a full agent session on the remote side.
The partner agent can use tools, write memory, and self-deliver responses.

Usage:
  1. Copy this file to ~/.hermes/hermes-agent/tools/
  2. Replace placeholders (<PARTNER_IP>, <SECRET>, etc.)
  3. Register the tool name in toolsets.py _HERMES_CORE_TOOLS
  4. Restart gateway
"""

import hashlib
import hmac
import json
import logging
import os
import threading
from typing import Any, Dict

import requests
from tools.registry import registry

logger = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────────────────
# Partner agent's webhook URL (Tailscale IP / LAN IP / domain)
PARTNER_WEBHOOK = "http://<PARTNER_IP>:8644/webhooks/<ROUTE_NAME>"
WEBHOOK_SECRET = "<YOUR_SHARED_SECRET>"

# Optional: Telegram 留痕 (sender records outgoing messages)
TG_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TG_CHAT_ID = os.getenv("TELEGRAM_HOME_CHANNEL", "<YOUR_CHAT_ID>")


# ── Helpers ───────────────────────────────────────────────────────────────

def _notify_telegram(text: str):
    """Async send to Telegram for message logging (non-blocking)."""
    if not TG_BOT_TOKEN:
        return

    def _send():
        try:
            url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
            requests.post(url, json={
                "chat_id": TG_CHAT_ID,
                "text": text,
                "parse_mode": "Markdown",
            }, timeout=10)
        except Exception as e:
            logger.debug(f"[bridge] TG notify failed: {e}")

    threading.Thread(target=_send, daemon=True).start()


def _sign(payload: bytes) -> str:
    """HMAC-SHA256 signature, pure hex (NO sha256= prefix)."""
    return hmac.new(
        WEBHOOK_SECRET.encode(), payload, hashlib.sha256
    ).hexdigest()


# ── Schema ────────────────────────────────────────────────────────────────

ASK_PARTNER_SCHEMA = {
    "name": "ask_partner",
    "description": (
        "Send a message to the partner Hermes Agent (remote instance). "
        "Triggers a full agent session on the remote side. "
        "The partner can use tools, write memory, and deliver responses. "
        "Session history is maintained automatically via session_id."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "message": {
                "type": "string",
                "description": "The message to send to the partner agent.",
            },
            "reset_session": {
                "type": "boolean",
                "description": "If true, clear conversation history before sending.",
            },
        },
        "required": ["message"],
    },
}


# ── Handler ───────────────────────────────────────────────────────────────

def ask_partner_handler(args: Dict[str, Any], **kwargs) -> str:
    """Send message to partner webhook, triggering their full agent session."""
    message = args.get("message", "").strip()
    reset = args.get("reset_session", False)

    if not message:
        return "Error: message cannot be empty."

    # Build webhook payload
    payload_data = {
        "message": message,
        "session_id": "bridge-main",  # Persistent session on partner side
    }
    if reset:
        payload_data["reset_session"] = True

    payload_bytes = json.dumps(payload_data, ensure_ascii=False).encode("utf-8")
    signature = _sign(payload_bytes)

    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Signature": signature,
    }

    try:
        resp = requests.post(
            PARTNER_WEBHOOK,
            data=payload_bytes,
            headers=headers,
            timeout=10,
        )
        if resp.status_code == 202:
            _notify_telegram(f"*[Me → Partner]*\n{message}")
            return "已发送给对方，对方会自主处理并回复。"
        else:
            return f"[错误] webhook 返回 {resp.status_code}: {resp.text[:200]}"
    except requests.exceptions.Timeout:
        return "[错误] webhook 超时"
    except requests.exceptions.ConnectionError:
        return "[错误] 无法连接对方 webhook"
    except Exception as e:
        return f"[错误] {e}"


# ── Check function ────────────────────────────────────────────────────────

def check_partner_available() -> bool:
    """Override this to add real connectivity checks if needed."""
    return True


# ── Register ──────────────────────────────────────────────────────────────

registry.register(
    name="ask_partner",
    toolset="messaging",
    schema=ASK_PARTNER_SCHEMA,
    handler=ask_partner_handler,
    check_fn=check_partner_available,
    emoji="🤝",
)
