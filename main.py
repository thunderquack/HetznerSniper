"""Monitor Hetzner Cloud server type availability and notify Telegram."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


LOG = logging.getLogger("hetzner_sniper")
API_BASE_URL = "https://api.hetzner.cloud/v1"
STATE_FILE = Path(os.environ.get("STATE_FILE", "/data/state.json"))
CHECK_INTERVAL_SECONDS = 30
HTTP_TIMEOUT_SECONDS = 20


def required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Required environment variable {name} is not set")
    return value


def get_json(url: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
    request = Request(url, headers=headers or {}, method="GET")
    with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object from the HTTP API")
    return data


def get_server_type_availability(token: str, server_type: str, location: str) -> bool:
    """Return current availability from the Server Types API."""
    normalized_server_type = server_type.strip().casefold()
    normalized_location = location.strip().casefold()
    page_size = 50
    url = f"{API_BASE_URL}/server_types?{urlencode({'name': normalized_server_type, 'per_page': page_size})}"
    headers = {"Authorization": f"Bearer {token}"}

    while url:
        payload = get_json(url, headers)
        for item in payload.get("server_types", []):
            if str(item.get("name", "")).casefold() != normalized_server_type:
                continue
            for entry in item.get("locations", []):
                location_data = entry.get("location", entry)
                if str(location_data.get("name", "")).casefold() == normalized_location:
                    return entry.get("available") is True
            raise RuntimeError(
                f"Server type {server_type} has no availability entry for location {location}"
            )

        pagination = payload.get("meta", {}).get("pagination", {})
        next_page = pagination.get("next_page")
        if next_page:
            url = f"{API_BASE_URL}/server_types?{urlencode({'page': next_page, 'per_page': page_size})}"
        else:
            url = ""

    raise RuntimeError(f"Hetzner server type {server_type} was not found")


def send_telegram_message(bot_token: str, chat_id: str, message: str) -> None:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    body = json.dumps({"chat_id": chat_id, "text": message}).encode("utf-8")
    request = Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise RuntimeError("Telegram API did not accept the message")


def load_previous_availability() -> bool | None:
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as error:
        LOG.warning("Cannot read saved state; treating availability as unknown: %s", error)
        return None

    value = state.get("available") if isinstance(state, dict) else None
    return value if isinstance(value, bool) else None


def save_availability(available: bool) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary_file = STATE_FILE.with_suffix(".tmp")
    temporary_file.write_text(
        json.dumps({"available": available}) + "\n", encoding="utf-8"
    )
    os.replace(temporary_file, STATE_FILE)


def run() -> None:
    hetzner_token = required_env("HETZNER_API_TOKEN")
    server_type = required_env("SERVER_TYPE")
    location = required_env("LOCATION")
    telegram_token = required_env("TELEGRAM_BOT_TOKEN")
    telegram_chat_id = required_env("TELEGRAM_CHAT_ID")

    # Startup notification is required: let the container fail and restart if
    # Telegram is temporarily unreachable, so a later attempt can deliver it.
    send_telegram_message(
        telegram_token,
        telegram_chat_id,
        f"HetznerSniper запущен. Проверяю {server_type.upper()} в {location.upper()} каждые {CHECK_INTERVAL_SECONDS} сек.",
    )
    LOG.info("Startup message sent to Telegram chat %s", telegram_chat_id)

    previous_available = load_previous_availability()
    while True:
        try:
            available = get_server_type_availability(
                hetzner_token, server_type, location
            )
            LOG.info(
                "%s in %s is %s",
                server_type.upper(),
                location.upper(),
                "available" if available else "unavailable",
            )

            if available and previous_available is not True:
                send_telegram_message(
                    telegram_token,
                    telegram_chat_id,
                    f"Доступен Hetzner Cloud {server_type.upper()} в локации {location.upper()}.",
                )
                LOG.info("Availability message sent to Telegram")

            save_availability(available)
            previous_available = available
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError) as error:
            LOG.error("Availability check failed: %s", error)

        time.sleep(CHECK_INTERVAL_SECONDS)


if __name__ == "__main__":
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        run()
    except Exception:
        LOG.exception("HetznerSniper failed to start")
        raise
