import asyncio
import re
from collections.abc import Callable
from datetime import datetime
from urllib.parse import urlsplit

import httpx

from .playback import Artwork

IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_ARTWORK_BYTES = 2 * 1024 * 1024


class JellyfinError(Exception):
    pass


def http_url(value: str) -> str:
    url = urlsplit(value.strip())
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
    ):
        raise ValueError(
            "Enter a valid HTTP(S) address without credentials, query parameters or a fragment."
        )
    try:
        return str(httpx.URL(url.geturl()))
    except httpx.InvalidURL:
        raise ValueError("Enter a valid HTTP(S) address.") from None


def client(url: str, device_id: str, token: str | None = None) -> httpx.AsyncClient:
    if not re.fullmatch(r"[a-zA-Z0-9._~-]+", device_id):
        raise ValueError("Invalid Jellyfin Display device ID.")
    auth = f'MediaBrowser Client="Jellyfin Display", Device="Now Playing Display", DeviceId="{device_id}", Version="0.1.0"'
    if token:
        if not re.fullmatch(r"[a-zA-Z0-9._~-]+", token):
            raise ValueError("Invalid Jellyfin access token format.")
        auth += f', Token="{token}"'
    return httpx.AsyncClient(
        base_url=http_url(url).rstrip("/"),
        headers={"Authorization": auth, "Accept": "application/json"},
        timeout=5,
        trust_env=False,
    )


async def quick_connect(
    url: str,
    device_id: str,
    shared: bool,
    show_code: Callable[[str], None],
    *,
    allow_admin: bool = False,
) -> dict:
    async with client(url, device_id) as jellyfin, asyncio.timeout(300):
        response = await jellyfin.post("QuickConnect/Initiate")
        if response.status_code in {401, 403}:
            raise JellyfinError(
                "Enable Quick Connect on Jellyfin and check the server’s remote access settings."
            )
        response.raise_for_status()
        request = response.json()
        secret, code = request["Secret"], request["Code"]
        if not isinstance(secret, str) or not re.fullmatch(r"[0-9]{6}", str(code)):
            raise JellyfinError("Jellyfin returned an invalid Quick Connect code.")
        show_code(str(code))
        while True:
            await asyncio.sleep(3)
            try:
                response = await jellyfin.get(
                    "QuickConnect/Connect", params={"secret": secret}
                )
            except httpx.TransportError:
                continue
            if response.status_code == 404:
                raise JellyfinError(
                    "The Quick Connect code expired. Request a new code."
                )
            response.raise_for_status()
            if response.json().get("Authenticated") is True:
                break
        response = await jellyfin.post(
            "Users/AuthenticateWithQuickConnect", json={"Secret": secret}
        )
        response.raise_for_status()
        data = response.json()

    token = data["AccessToken"]
    user = data.get("User") or {}
    async with client(url, device_id, token) as jellyfin:
        try:
            policy = user.get("Policy") or {}
            if not isinstance(policy.get("IsAdministrator"), bool) or (
                shared
                and policy.get("IsAdministrator") is False
                and not isinstance(policy.get("EnableRemoteControlOfOtherUsers"), bool)
            ):
                try:
                    response = await jellyfin.get("Users/Me")
                    response.raise_for_status()
                    user = response.json()
                    policy = user.get("Policy") or {}
                except (httpx.HTTPError, ValueError, AttributeError):
                    raise JellyfinError(
                        "Could not verify the account’s permissions with Jellyfin. Try a new code."
                    ) from None
            is_admin = policy.get("IsAdministrator")
            if is_admin is True and not allow_admin:
                raise JellyfinError(
                    "An administrator approved this code. Enable administrator sign-in and request a new code."
                )
            if not isinstance(is_admin, bool):
                raise JellyfinError(
                    "Jellyfin did not report whether this account is an administrator."
                )
            if (
                shared
                and not is_admin
                and policy.get("EnableRemoteControlOfOtherUsers") is not True
            ):
                raise JellyfinError(
                    "Enable “Allow remote control of other users” on this account, or turn off shared device discovery."
                )
        except JellyfinError:
            try:
                await jellyfin.post("Sessions/Logout")
            except httpx.TransportError:
                pass
            raise
    return {
        "url": http_url(url).rstrip("/"),
        "device_id": device_id,
        "token": token,
        "user_id": user["Id"],
        "shared_sessions": shared,
        "is_admin": is_admin,
    }


def user_sessions(rows: list, user_id: str) -> list:
    user_id = user_id.replace("-", "").lower()
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        owner = str(row.get("UserId") or "").replace("-", "").lower()
        additional = row.get("AdditionalUsers") or []
        if owner in {"", "0" * 32, user_id} or any(
            str(entry.get("UserId") or "").replace("-", "").lower() == user_id
            for entry in additional
            if isinstance(entry, dict)
        ):
            result.append(row)
    return result


async def sessions(jellyfin: httpx.AsyncClient, config: dict) -> tuple[str, list]:
    shared = config.get("shared_sessions")
    query = (
        {"controllableByUserId": config["user_id"]}
        if shared and not config.get("is_admin")
        else None
    )
    try:
        async with asyncio.timeout(6):
            response = await jellyfin.get("Sessions", params=query)
        if response.status_code == 401:
            return "unauthenticated", []
        if response.status_code == 403:
            return "forbidden", []
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, list):
            return "ready", payload if shared else user_sessions(
                payload, config["user_id"]
            )
    except (httpx.HTTPError, ValueError, TimeoutError):
        pass
    return "unavailable", []


async def fetch_artwork(config: dict, references: Artwork) -> tuple[bytes, str] | None:
    try:
        async with (
            client(config["url"], config["device_id"], config["token"]) as jellyfin,
            asyncio.timeout(8),
        ):
            for item_id, tag in references:
                params = {"maxWidth": "640", "maxHeight": "640"}
                if tag:
                    params["tag"] = tag
                async with jellyfin.stream(
                    "GET",
                    f"Items/{item_id}/Images/Primary",
                    params=params,
                    headers={"Accept": "image/*"},
                ) as response:
                    media_type = (
                        response.headers.get("content-type", "")
                        .split(";", 1)[0]
                        .lower()
                    )
                    if response.status_code != 200 or media_type not in IMAGE_TYPES:
                        continue
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(content) + len(chunk) > MAX_ARTWORK_BYTES:
                            break
                        content.extend(chunk)
                    else:
                        if content:
                            return bytes(content), media_type
    except (httpx.HTTPError, TimeoutError):
        pass
    return None


async def fetch_album_year(config: dict, album_id: str) -> int | None:
    try:
        async with (
            client(config["url"], config["device_id"], config["token"]) as jellyfin,
            asyncio.timeout(6),
        ):
            response = await jellyfin.get(f"Items/{album_id}")
        response.raise_for_status()
        album = response.json()
        year = album.get("ProductionYear")
        if type(year) is int and 1000 <= year <= 9999:
            return year
        premiered = datetime.fromisoformat(album.get("PremiereDate") or "")
        return premiered.year if premiered.year >= 1000 else None
    except (httpx.HTTPError, TimeoutError, AttributeError, ValueError, TypeError):
        return None
