"""Monitor Hetzner Cloud availability and optionally create one server."""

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
MANAGED_BY_LABEL = "managed_by"
MANAGED_BY_VALUE = "hetzner-sniper"
CYCLE_LABEL = "provisioning_cycle"


def required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Required environment variable {name} is not set")
    return value


def request_json(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    request_body = json.dumps(body).encode("utf-8") if body is not None else None
    request_headers = dict(headers or {})
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    request = Request(url, data=request_body, headers=request_headers, method=method)
    with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object from the HTTP API")
    return data


def get_json(url: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
    return request_json(url, headers=headers)


def api_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def get_server_type_availability(token: str, server_type: str, location: str) -> bool:
    """Return current availability from the Server Types API."""
    normalized_server_type = server_type.strip().casefold()
    normalized_location = location.strip().casefold()
    page_size = 50
    query = urlencode({"name": normalized_server_type, "per_page": page_size})
    url = f"{API_BASE_URL}/server_types?{query}"
    headers = api_headers(token)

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
            query = urlencode({"name": normalized_server_type, "page": next_page, "per_page": page_size})
            url = f"{API_BASE_URL}/server_types?{query}"
        else:
            url = ""

    raise RuntimeError(f"Hetzner server type {server_type} was not found")


def find_server_by_name(token: str, server_name: str) -> dict[str, Any] | None:
    """Find the exact name in the token's project, following pagination."""
    page_size = 50
    page = 1
    headers = api_headers(token)
    while True:
        query = urlencode({"name": server_name, "page": page, "per_page": page_size})
        payload = get_json(f"{API_BASE_URL}/servers?{query}", headers)
        for server in payload.get("servers", []):
            if str(server.get("name", "")).casefold() == server_name.casefold():
                return server
        pagination = payload.get("meta", {}).get("pagination", {})
        next_page = pagination.get("next_page")
        if not next_page:
            return None
        page = int(next_page)


def create_server(
    token: str,
    server_type: str,
    location: str,
    server_name: str,
    image: str,
    ssh_key_name: str,
    provisioning_cycle: str,
) -> dict[str, Any]:
    body = {
        "name": server_name,
        "server_type": server_type.casefold(),
        "location": location.casefold(),
        "image": image,
        "ssh_keys": [ssh_key_name],
        "start_after_create": True,
        "labels": {
            MANAGED_BY_LABEL: MANAGED_BY_VALUE,
            CYCLE_LABEL: provisioning_cycle,
        },
    }
    payload = request_json(
        f"{API_BASE_URL}/servers",
        method="POST",
        headers=api_headers(token),
        body=body,
    )
    server = payload.get("server")
    if not isinstance(server, dict):
        raise ValueError("Hetzner create-server response did not contain a server")
    return server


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


def load_state() -> dict[str, Any]:
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as error:
        LOG.warning("Cannot read saved state; reconciling with Hetzner API: %s", error)
        return {}
    if not isinstance(state, dict):
        LOG.warning("Saved state is not an object; reconciling with Hetzner API")
        return {}
    return state


def save_state(state: dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary_file = STATE_FILE.with_suffix(".tmp")
    temporary_file.write_text(json.dumps(state) + "\n", encoding="utf-8")
    os.replace(temporary_file, STATE_FILE)


def server_summary(server: dict[str, Any]) -> dict[str, Any]:
    public_net = server.get("public_net", {})
    ipv4 = public_net.get("ipv4", {}) if isinstance(public_net, dict) else {}
    return {
        "id": server.get("id"),
        "name": server.get("name"),
        "ipv4": ipv4.get("ip") if isinstance(ipv4, dict) else None,
    }


def send_pending_purchase_message(
    state: dict[str, Any], telegram_token: str, telegram_chat_id: str
) -> None:
    purchase = state.get("purchase", {})
    if not purchase.get("telegram_pending"):
        return
    message = purchase.get("telegram_message")
    if not message:
        server = purchase.get("server", {})
        ip_text = f"\nIPv4: {server['ipv4']}" if server.get("ipv4") else ""
        message = (
            f"Создан сервер Hetzner: {server.get('name')} "
            f"(ID: {server.get('id')}).{ip_text}"
        )
    send_telegram_message(
        telegram_token,
        telegram_chat_id,
        message,
    )
    purchase["telegram_pending"] = False
    purchase.pop("telegram_message", None)
    state["purchase"] = purchase
    save_state(state)


def mark_purchase_complete(
    state: dict[str, Any], cycle: str, server: dict[str, Any]
) -> None:
    state["purchase"] = {
        "cycle": cycle,
        "status": "complete",
        "server": server_summary(server),
        "telegram_pending": True,
    }
    save_state(state)


def purchase_error_text(error: Exception) -> str:
    if isinstance(error, HTTPError):
        response_body = error.read().decode("utf-8", errors="replace")
        try:
            details = json.loads(response_body).get("error", {})
        except (json.JSONDecodeError, AttributeError):
            details = {}
        code = details.get("code") if isinstance(details, dict) else None
        message = details.get("message") if isinstance(details, dict) else None
        parts = [f"HTTP {error.code}"]
        if code:
            parts.append(str(code))
        if message:
            parts.append(str(message))
        elif response_body:
            parts.append(response_body[:500])
        return ": ".join(parts)
    return str(error)[:700] or error.__class__.__name__


def record_purchase_failure(
    state: dict[str, Any],
    cycle: str,
    server_name: str,
    error: Exception,
    telegram_token: str,
    telegram_chat_id: str,
) -> None:
    error_text = purchase_error_text(error)
    previous = state.get("purchase", {})
    same_failure = (
        previous.get("cycle") == cycle
        and previous.get("status") == "failed"
        and previous.get("error") == error_text
    )
    state["purchase"] = {
        "cycle": cycle,
        "status": "failed",
        "error": error_text,
        "telegram_pending": (
            previous.get("telegram_pending", False) if same_failure else True
        ),
        "telegram_message": (
            f"Не удалось создать сервер {server_name}. Ошибка Hetzner: {error_text}"
        ),
    }
    save_state(state)
    LOG.error("Server creation attempt failed: %s", error_text)
    send_pending_purchase_message(state, telegram_token, telegram_chat_id)


def maybe_create_server(
    state: dict[str, Any],
    token: str,
    server_type: str,
    location: str,
    server_name: str,
    image: str,
    ssh_key_name: str,
    cycle: str,
    telegram_token: str,
    telegram_chat_id: str,
) -> None:
    purchase = state.get("purchase", {})
    if purchase.get("cycle") == cycle and purchase.get("status") == "complete":
        send_pending_purchase_message(state, telegram_token, telegram_chat_id)
        return
    if purchase.get("cycle") == cycle and purchase.get("telegram_pending"):
        send_pending_purchase_message(state, telegram_token, telegram_chat_id)

    try:
        existing = find_server_by_name(token, server_name)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError) as error:
        record_purchase_failure(
            state, cycle, server_name, error, telegram_token, telegram_chat_id
        )
        return
    if existing is not None:
        labels = existing.get("labels", {})
        is_ours = (
            isinstance(labels, dict)
            and labels.get(MANAGED_BY_LABEL) == MANAGED_BY_VALUE
            and labels.get(CYCLE_LABEL) == cycle
        )
        if is_ours:
            mark_purchase_complete(state, cycle, existing)
            send_pending_purchase_message(state, telegram_token, telegram_chat_id)
            LOG.info("Found existing managed server %s (ID: %s)", server_name, existing.get("id"))
            return

        is_same_block = (
            purchase.get("cycle") == cycle
            and purchase.get("status") == "blocked"
            and purchase.get("server_id") == existing.get("id")
        )
        state["purchase"] = {
            "cycle": cycle,
            "status": "blocked",
            "server_id": existing.get("id"),
            "telegram_pending": (
                purchase.get("telegram_pending", False) if is_same_block else True
            ),
            "telegram_message": (
                f"Сервер с именем {server_name} уже существует "
                f"(ID: {existing.get('id')}); автосоздание пропущено."
            ),
        }
        save_state(state)
        send_pending_purchase_message(state, telegram_token, telegram_chat_id)
        LOG.warning(
            "Server name %s already exists (ID: %s); automatic creation skipped",
            server_name,
            existing.get("id"),
        )
        return

    try:
        server = create_server(
            token,
            server_type,
            location,
            server_name,
            image,
            ssh_key_name,
            cycle,
        )
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError) as error:
        record_purchase_failure(
            state, cycle, server_name, error, telegram_token, telegram_chat_id
        )
        return
    mark_purchase_complete(state, cycle, server)
    LOG.info("Created server %s (ID: %s)", server_name, server.get("id"))
    send_pending_purchase_message(state, telegram_token, telegram_chat_id)


def run() -> None:
    hetzner_token = required_env("HETZNER_API_TOKEN")
    server_type = required_env("SERVER_TYPE")
    location = required_env("LOCATION")
    telegram_token = required_env("TELEGRAM_BOT_TOKEN")
    telegram_chat_id = required_env("TELEGRAM_CHAT_ID")
    cycle = os.environ.get("PROVISIONING_CYCLE", "1").strip()
    if not cycle:
        raise RuntimeError("PROVISIONING_CYCLE must not be empty")

    server_name = os.environ.get("SERVER_NAME", "sniper-cx33-hel1").strip()
    image = os.environ.get("SERVER_IMAGE", "ubuntu-24.04").strip()
    ssh_key_name = os.environ.get("SSH_KEY_NAME", "egor@T853").strip()

    startup_mode = f"auto-creation enabled; cycle {cycle}"
    send_telegram_message(
        telegram_token,
        telegram_chat_id,
        f"HetznerSniper запущен. Проверяю {server_type.upper()} в {location.upper()} каждые {CHECK_INTERVAL_SECONDS} сек.\n{startup_mode}.",
    )
    LOG.info("Startup message sent to Telegram chat %s; %s", telegram_chat_id, startup_mode)

    state = load_state()
    previous_available = state.get("available")
    while True:
        try:
            available = get_server_type_availability(hetzner_token, server_type, location)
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

            state["available"] = available
            save_state(state)
            previous_available = available

            if available:
                maybe_create_server(
                    state,
                    hetzner_token,
                    server_type,
                    location,
                    server_name,
                    image,
                    ssh_key_name,
                    cycle,
                    telegram_token,
                    telegram_chat_id,
                )
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError) as error:
            LOG.error("Availability/provisioning check failed: %s", error)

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
