import asyncio
import hashlib
import logging
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import httpx
from starlette.exceptions import HTTPException

from . import jellyfin
from .config import load, write_json
from .demo import DEMO_AUDIO_DEVICE, demo_sessions
from .network import http_url
from .playback import Artwork, Devices

LOG = logging.getLogger("uvicorn.error")
POLL_INTERVAL = 4
UNAVAILABLE = {
    "status": "unavailable",
    "setup": {},
    "shared": False,
    "updatesPaused": False,
    "selected": None,
    "pinned": None,
    "devices": [],
}


class JellyfinScreen:
    def __init__(self, demo: bool, directory: Path, publish: Callable[[], None]):
        self.demo = demo
        self.directory = directory
        self.publish = publish
        self.auth_path = directory / "connection.json"
        self.updates_path = directory / "jellyfin-updates.json"
        self.updates_paused = load(self.updates_path).get("paused") is True
        self.changed = asyncio.Event()
        self.viewing = False
        self.session_poll: asyncio.Task | None = None
        self.artwork_tasks: set[asyncio.Task] = set()
        self.setup = {}
        self.setup_task = None
        self.album_task = None
        self.album_years: dict[str, int | None] = {}
        self.configure({} if demo else load(self.auth_path))
        if demo:
            self.devices.update(demo_sessions())
            self.devices.selected = self.devices.pinned or "demo-tv"
            self.status = "ready"

    def configure(self, config: dict) -> None:
        self.stop_session_queries()
        self.config = config
        self.album_years.clear()
        scope = "demo" if self.demo else "none"
        if config:
            identity = str(config.get("url")) + "\n" + str(config.get("user_id"))
            scope = hashlib.sha256(identity.encode()).hexdigest()[:24]
        self.pin_path = self.directory / "devices" / f"{scope}.json"
        settings = load(self.pin_path)
        pin = settings.get("pin")
        if not isinstance(pin, dict) or not all(
            isinstance(pin.get(key), str) for key in ("id", "name", "client")
        ):
            pin = None
        names = settings.get("names")
        names = (
            {
                key: value
                for key, value in names.items()
                if isinstance(value, str) and value.strip()
            }
            if isinstance(names, dict)
            else {}
        )
        self.devices = Devices(str(config.get("device_id", "")), pin, names)
        self.status = "connecting" if config else "unconfigured"
        self.changed.set()
        self.publish()

    def set_viewing(self, viewing: bool) -> None:
        if self.demo or viewing == self.viewing:
            return
        self.viewing = viewing
        if not viewing:
            self.stop_session_queries()
            if self.status == "ready":
                self.status = "connecting"
                self.publish()
        self.changed.set()

    def stop_session_queries(self) -> None:
        for task in (self.session_poll, self.album_task, *self.artwork_tasks):
            if task and not task.done():
                task.cancel()
        self.album_task = None

    async def change_updates(self, payload: dict) -> None:
        paused = payload.get("paused")
        if type(paused) is not bool:
            raise ValueError("Choose whether to pause Jellyfin updates.")
        if paused == self.updates_paused:
            return
        write_json(self.updates_path, {"paused": paused})
        self.updates_paused = paused
        if paused:
            self.stop_session_queries()
            if self.status == "ready":
                self.status = "connecting"
        self.changed.set()

    def snapshot(self) -> dict:
        devices = self.devices.snapshot(self.status == "ready")
        for row in devices:
            if row["id"] == self.devices.selected and "playback" in row:
                if self.demo and row["id"] == DEMO_AUDIO_DEVICE:
                    row["playback"]["artworkUrl"] = "/static/demo-cover.webp"
                    row["playback"]["albumYear"] = 2024
                elif artwork := self.selected_artwork():
                    row["playback"]["artworkUrl"] = f"/api/artwork/{artwork[0]}"
                album_id = self.devices.current[row["id"]].get("albumId")
                if year := self.album_years.get(album_id):
                    row["playback"]["albumYear"] = year
                break
        return {
            "status": self.status,
            "setup": self.setup,
            "shared": bool(self.config.get("shared_sessions")),
            "updatesPaused": self.updates_paused,
            "selected": self.devices.selected,
            "pinned": self.devices.pinned,
            "devices": devices,
        }

    def selected_artwork(self) -> tuple[str, Artwork] | None:
        if (
            self.updates_paused
            or not self.viewing
            or self.status != "ready"
            or not self.config
        ):
            return None
        references = self.devices.current.get(self.devices.selected, {}).get("artwork")
        if not references:
            return None
        identity = repr((self.config["device_id"], references)).encode()
        return hashlib.sha256(identity).hexdigest()[:32], references

    async def artwork(self, key: str) -> tuple[bytes, str] | None:
        artwork = self.selected_artwork()
        if artwork and key == artwork[0]:
            config = self.config
            task = asyncio.create_task(jellyfin.fetch_artwork(config, artwork[1]))
            self.artwork_tasks.add(task)
            try:
                image = await task
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                return None
            finally:
                self.artwork_tasks.discard(task)
            if config is self.config and self.selected_artwork() == artwork:
                return image
        return None

    def check_album_year(self) -> None:
        if (
            self.status != "ready"
            or self.updates_paused
            or not self.viewing
            or (self.album_task and not self.album_task.done())
        ):
            return
        album_id = self.devices.current.get(self.devices.selected, {}).get("albumId")
        if album_id and album_id not in self.album_years:
            self.album_task = asyncio.create_task(
                self.load_album_year(self.config, album_id), name="jellyfin-album-year"
            )

    async def load_album_year(self, config: dict, album_id: str) -> None:
        try:
            year = await jellyfin.fetch_album_year(config, album_id)
        except Exception:
            LOG.exception("Could not load the Jellyfin album year.")
            return
        if self.viewing and not self.updates_paused and self.config is config:
            if len(self.album_years) >= 64:
                self.album_years.pop(next(iter(self.album_years)))
            self.album_years[album_id] = year
            self.album_task = None
            self.check_album_year()
            self.publish()

    async def poll(self) -> None:
        while True:
            self.changed.clear()
            if self.updates_paused:
                await self.changed.wait()
            elif self.demo:
                self.devices.update(demo_sessions())
                self.status = "ready"
                self.publish()
                try:
                    await asyncio.wait_for(self.changed.wait(), timeout=POLL_INTERVAL)
                except TimeoutError:
                    pass
            elif self.viewing and self.config:
                self.session_poll = asyncio.create_task(self.poll_sessions(self.config))
                try:
                    await self.session_poll
                except asyncio.CancelledError:
                    # The viewer or connection changed. Let shutdown still cancel this worker.
                    if asyncio.current_task().cancelling():
                        raise
                finally:
                    self.session_poll = None
            else:
                await self.changed.wait()

    async def poll_sessions(self, config: dict) -> None:
        try:
            if not isinstance(config["user_id"], str) or not config["user_id"]:
                raise ValueError("Missing Jellyfin account.")
            client = jellyfin.client(
                config["url"], config["device_id"], config["token"]
            )
        except (KeyError, TypeError, ValueError):
            self.status = "unconfigured"
            self.publish()
            await self.changed.wait()
            return
        async with client:
            while self.viewing and not self.updates_paused and self.config is config:
                status, sessions = await jellyfin.sessions(client, config)
                self.status = status
                if status == "ready":
                    self.devices.update(sessions)
                    self.check_album_year()
                self.publish()
                await asyncio.sleep(POLL_INTERVAL)

    def show_setup(self, state: str, **fields) -> None:
        self.setup = {"state": state, **fields}
        self.publish()

    async def authorize(self, url: str, shared: bool, allow_admin: bool) -> None:
        try:
            config = await jellyfin.quick_connect(
                url,
                "peekbead-" + uuid4().hex,
                shared,
                lambda code: self.show_setup("waiting", code=code),
                allow_admin=allow_admin,
            )
            write_json(self.auth_path, config)
            self.configure(config)
            self.show_setup("done")
        except jellyfin.JellyfinError as error:
            self.show_setup("error", message=str(error))
        except TimeoutError:
            self.show_setup(
                "error", message="The Quick Connect code expired. Request a new code."
            )
        except OSError:
            self.show_setup("error", message="Could not save the Jellyfin connection.")
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            self.show_setup(
                "error",
                message="Could not start or complete Quick Connect. Check the Jellyfin URL and network.",
            )

    def save_devices(self, pinned: str | None, names: dict[str, str]) -> None:
        pin = self.devices.known[pinned] if pinned else None
        write_json(self.pin_path, {"pin": pin, "names": names})

    def select(
        self, action: str, device_id: str | None, name: str | None = None
    ) -> None:
        devices = self.devices
        if not isinstance(device_id, str) or device_id not in devices.known:
            raise ValueError("Choose a known device.")
        if action == "select":
            if devices.pinned is not None and devices.pinned != device_id:
                raise ValueError("Unpin the current device before switching.")
        elif action == "pin":
            self.save_devices(device_id, devices.names)
            devices.pinned = device_id
        elif action == "unpin":
            if devices.pinned != device_id:
                raise ValueError("This device is no longer pinned.")
            self.save_devices(None, devices.names)
            devices.pinned = None
        elif action == "rename":
            if not isinstance(name, str) or len(name.strip()) > 60:
                raise ValueError("Enter a device nickname of up to 60 characters.")
            names = {
                key: value for key, value in devices.names.items() if key != device_id
            }
            if name := name.strip():
                names[device_id] = name
            self.save_devices(devices.pinned, names)
            devices.names = names
            return
        else:
            raise ValueError("Unknown selection action.")
        devices.selected = device_id
        self.check_album_year()

    def failed(self) -> None:
        self.status = "unavailable"

    async def change_selection(self, payload: dict) -> None:
        self.select(payload.get("action"), payload.get("id"), payload.get("name"))

    async def change_playback(self, payload: dict) -> dict:
        command = payload.get("command")
        if command not in ("PreviousTrack", "PlayPause", "NextTrack"):
            raise ValueError("Choose Previous, Play/Pause, or Next.")
        device_id = self.devices.selected
        session_id = self.devices.current.get(device_id, {}).get("control_session")
        if (
            self.status != "ready"
            or self.updates_paused
            or not self.viewing
            or not session_id
            or payload.get("id") != device_id
        ):
            raise HTTPException(409, "The displayed player is no longer available for control.")
        try:
            await jellyfin.send_playstate(self.config, session_id, command)
        except httpx.HTTPStatusError as error:
            code = error.response.status_code
            if code in (401, 403):
                raise HTTPException(403, "Jellyfin denied control of this player.") from None
            if code == 404:
                raise HTTPException(409, "The playback session has ended.") from None
            raise HTTPException(502, "Jellyfin could not send the playback command.") from None
        except (httpx.RequestError, TimeoutError):
            raise HTTPException(502, "Could not reach Jellyfin. Try again shortly.") from None
        return {"ok": True}

    async def change_setup(self, payload: dict) -> None:
        if self.demo:
            raise ValueError(
                "Quick Connect is available when the app runs in live mode."
            )
        action = payload.get("action")
        if action == "start":
            if not isinstance(payload.get("url"), str):
                raise ValueError("Enter the Jellyfin server address.")
            url = http_url(payload["url"])
            if self.setup_task and not self.setup_task.done():
                raise ValueError(
                    "Cancel the current Quick Connect code before starting again."
                )
            self.show_setup("starting")
            self.setup_task = asyncio.create_task(
                self.authorize(
                    url,
                    payload.get("shared") is True,
                    payload.get("allowAdmin") is True,
                ),
                name="jellyfin-quick-connect",
            )
        elif action == "reset":
            self.setup = {}
            if self.setup_task:
                self.setup_task.cancel()
                await asyncio.gather(self.setup_task, return_exceptions=True)
        else:
            raise ValueError("Unknown setup action.")

    async def close(self) -> None:
        tasks = [
            task
            for task in (self.setup_task, self.album_task, *self.artwork_tasks)
            if task is not None
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
