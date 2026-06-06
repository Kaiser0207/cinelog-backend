"""Best-effort Discord webhook alerts.

Set DISCORD_WEBHOOK_URL in the environment (e.g. on Render) to enable.
If it is unset or empty, all calls become no-ops, so this is safe to keep
in the code without any secret committed.
"""

import os
import logging

import httpx

logger = logging.getLogger("cinelog.notify")

# Read once at import; Render injects it as an environment variable.
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()

# CineRooms accent red, just so the embed matches the site.
_EMBED_COLOR = 0xFE494A


async def send_discord_alert(title: str, description: str) -> None:
    """POST a single embed to the configured Discord webhook.

    Never raises — a failure to notify must never break the request that
    triggered it. Silently no-ops when no webhook URL is configured.
    """
    if not DISCORD_WEBHOOK_URL:
        return

    payload = {
        "embeds": [
            {
                "title": title[:256],
                "description": description[:4000],
                "color": _EMBED_COLOR,
            }
        ]
    }

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(DISCORD_WEBHOOK_URL, json=payload)
    except Exception as e:  # noqa: BLE001 - alerting must not cascade
        logger.warning("Discord alert failed: %s", e)
