import asyncio
import hashlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import httpx
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect

from . import jellyfin
from .config import data_dir, read_json, write_json
from .demo import DEMO_AUDIO_DEVICE, demo_sessions
from .glance import Glance, find_locations
from .playback import Artwork, Devices
from .services import Services

STATIC = Path(__file__).with_name("static")
LOG = logging.getLogger("uvicorn.error")
THEMES = (
    ("original", "Jellyfin"),
    ("catppuccin", "Catppuccin"),
    ("latte", "Catppuccin Latte"),
    ("nord", "Nord"),
    ("ristretto", "Ristretto"),
    ("rose-pine", "Rosé Pine"),
    ("rose-dawn", "Rosé Pine Dawn"),
    ("rose-moon", "Rosé Pine Moon"),
    ("tokyo", "Tokyo Night"),
)
THEME_IDS = {key for key, _ in THEMES}
DEFAULT_COVER_STYLE = {"fit": "cover", "radius": 10, "edge": 0}
DEFAULT_TITLE_SCROLL = {"repeat": "once", "speed": 42}
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
}


def load(path: Path) -> dict:
    try:
        return read_json(path)
    except (OSError, TypeError, ValueError):
        LOG.warning("Could not read %s.", path.name)
        return {}


def cover_style(value: dict) -> dict:
    fit, radius, edge = value.get("fit"), value.get("radius"), value.get("edge")
    if (
        fit not in ("cover", "contain")
        or type(radius) is not int
        or not 0 <= radius <= 40
        or type(edge) is not int
        or not 0 <= edge <= 32
    ):
        raise ValueError(
            "Choose a cover fit, a corner radius of 0–40, and edge softness of 0–32."
        )
    return {"fit": fit, "radius": radius, "edge": edge}


def title_scroll_style(value: dict) -> dict:
    repeat, speed = value.get("repeat"), value.get("speed")
    if (
        repeat not in ("once", "twice", "continuous")
        or type(speed) is not int
        or not 20 <= speed <= 100
    ):
        raise ValueError(
            "Choose a title scroll mode and a speed from 20 to 100 pixels per second."
        )
    return {"repeat": repeat, "speed": speed}


class Display:
    def __init__(self, demo: bool, directory: Path):
        self.demo = demo
        self.directory = directory
        self.auth_path = directory / "connection.json"
        self.theme_path = directory / "appearance.json"
        appearance = load(self.theme_path)
        self.theme = appearance.get("theme", "original")
        if not isinstance(self.theme, str) or self.theme not in THEME_IDS:
            self.theme = "original"
        try:
            self.cover_style = cover_style(appearance.get("cover") or {})
        except (AttributeError, ValueError):
            self.cover_style = DEFAULT_COVER_STYLE.copy()
        try:
            self.title_scroll = title_scroll_style(appearance.get("titleScroll") or {})
        except (AttributeError, ValueError):
            self.title_scroll = DEFAULT_TITLE_SCROLL.copy()
        self.listeners: set[asyncio.Event] = set()
        self.changed = asyncio.Event()
        self.setup = {}
        self.setup_task = None
        self.album_task = None
        self.album_years: dict[str, int | None] = {}
        self.services = Services(directory / "services.json", demo)
        self.glance = Glance(directory / "clock-weather.json")
        self.configure({} if demo else load(self.auth_path))
        if demo:
            self.devices.update(demo_sessions())
            self.devices.selected = self.devices.pinned or "demo-tv"
            self.status = "ready"

    def configure(self, config: dict) -> None:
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

    def publish(self) -> None:
        self.check_album_year()
        for listener in self.listeners:
            listener.set()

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
            "demo": self.demo,
            "status": self.status,
            "setup": self.setup,
            "shared": bool(self.config.get("shared_sessions")),
            "theme": self.theme,
            "themes": THEMES,
            "coverStyle": self.cover_style,
            "titleScroll": self.title_scroll,
            "selected": self.devices.selected,
            "pinned": self.devices.pinned,
            "devices": devices,
            "services": self.services.snapshot(),
            "glance": self.glance.snapshot(),
        }

    def selected_artwork(self) -> tuple[str, Artwork] | None:
        if self.status != "ready" or not self.config:
            return None
        references = self.devices.current.get(self.devices.selected, {}).get("artwork")
        if not references:
            return None
        identity = repr((self.config["device_id"], references)).encode()
        return hashlib.sha256(identity).hexdigest()[:32], references

    def check_album_year(self) -> None:
        if (
            self.status != "ready"
            or not self.config
            or (self.album_task and not self.album_task.done())
        ):
            return
        album_id = self.devices.current.get(self.devices.selected, {}).get("albumId")
        if album_id and album_id not in self.album_years:
            self.album_task = asyncio.create_task(
                self.load_album_year(self.config, album_id)
            )

    async def load_album_year(self, config: dict, album_id: str) -> None:
        year = await jellyfin.fetch_album_year(config, album_id)
        if self.config is config:
            if len(self.album_years) >= 64:
                self.album_years.pop(next(iter(self.album_years)))
            self.album_years[album_id] = year
            self.publish()

    async def poll(self) -> None:
        while True:
            self.changed.clear()
            config = self.config
            if self.demo:
                self.devices.update(demo_sessions())
                self.publish()
            elif config:
                try:
                    async with jellyfin.client(
                        config["url"], config["device_id"], config["token"]
                    ) as client:
                        while config is self.config:
                            status, sessions = await jellyfin.sessions(client, config)
                            if config is not self.config:
                                break
                            self.status = status
                            if status == "ready":
                                self.devices.update(sessions)
                            self.publish()
                            await self.wait_for_config()
                except (KeyError, TypeError, ValueError):
                    self.status = "unconfigured"
                    self.publish()
                if config is not self.config:
                    continue
            await self.wait_for_config(None if not self.demo else 4)

    async def wait_for_config(self, timeout: int | None = 4) -> None:
        try:
            await asyncio.wait_for(self.changed.wait(), timeout)
        except TimeoutError:
            pass

    def show_setup(self, state: str, **fields) -> None:
        self.setup = {"state": state, **fields}
        self.publish()

    async def authorize(self, url: str, shared: bool, allow_admin: bool) -> None:
        try:
            config = await jellyfin.quick_connect(
                url,
                "jellyfin-display-" + uuid4().hex,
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

    def save_appearance(
        self,
        *,
        theme: str | None = None,
        cover: dict | None = None,
        title_scroll: dict | None = None,
    ) -> None:
        theme = self.theme if theme is None else theme
        cover = self.cover_style if cover is None else cover
        title_scroll = self.title_scroll if title_scroll is None else title_scroll
        write_json(
            self.theme_path,
            {"theme": theme, "cover": cover, "titleScroll": title_scroll},
        )
        self.theme = theme
        self.cover_style = cover
        self.title_scroll = title_scroll
        self.publish()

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
            self.publish()
            return
        else:
            raise ValueError("Unknown selection action.")
        devices.selected = device_id
        self.publish()


def same_origin(connection) -> bool:
    return (
        connection.headers.get("origin") == f"http://{connection.headers.get('host')}"
    )


async def index(request: Request):
    return FileResponse(STATIC / "index.html", headers=SECURITY_HEADERS)


async def health(request: Request):
    return JSONResponse({"ready": True}, headers=SECURITY_HEADERS)


async def artwork_image(request: Request):
    display = request.app.state.display
    artwork = display.selected_artwork()
    if artwork and request.path_params["key"] == artwork[0]:
        config = display.config
        image = await jellyfin.fetch_artwork(config, artwork[1])
        if image and config is display.config and display.selected_artwork() == artwork:
            content, media_type = image
            return Response(
                content,
                media_type=media_type,
                headers={**SECURITY_HEADERS, "Cache-Control": "private, max-age=300"},
            )
    return Response(status_code=404, headers=SECURITY_HEADERS)


async def commands(request: Request):
    if not same_origin(request):
        return JSONResponse(
            {"error": "Open this page on the local display."}, status_code=403
        )
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        return JSONResponse({"error": "Expected JSON."}, status_code=415)
    display = request.app.state.display
    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            return JSONResponse({"error": "Expected an object."}, status_code=400)
        if request.url.path == "/api/selection":
            display.select(
                payload.get("action"), payload.get("id"), payload.get("name")
            )
        elif request.url.path == "/api/theme":
            theme = payload.get("theme")
            if not isinstance(theme, str) or theme not in THEME_IDS:
                raise ValueError("Choose a listed theme.")
            display.save_appearance(theme=theme)
        elif request.url.path == "/api/cover-style":
            display.save_appearance(cover=cover_style(payload))
        elif request.url.path == "/api/title-scroll":
            display.save_appearance(title_scroll=title_scroll_style(payload))
        elif request.url.path == "/api/services":
            display.services.change(payload)
            display.publish()
        elif request.url.path == "/api/clock-weather":
            display.glance.change(payload)
            display.publish()
        elif request.url.path == "/api/weather-search":
            try:
                locations = await find_locations(payload.get("query"))
            except (httpx.HTTPError, TimeoutError, AttributeError):
                return JSONResponse(
                    {"error": "Could not reach the weather search. Try again shortly."},
                    status_code=502,
                    headers=SECURITY_HEADERS,
                )
            return JSONResponse({"locations": locations}, headers=SECURITY_HEADERS)
        elif not display.demo:
            action = payload.get("action")
            if action == "start":
                if not isinstance(payload.get("url"), str):
                    raise ValueError("Enter the Jellyfin server address.")
                url = jellyfin.http_url(payload["url"])
                if display.setup_task and not display.setup_task.done():
                    raise ValueError(
                        "Cancel the current Quick Connect code before starting again."
                    )
                display.show_setup("starting")
                display.setup_task = asyncio.create_task(
                    display.authorize(
                        url,
                        payload.get("shared") is True,
                        payload.get("allowAdmin") is True,
                    )
                )
            elif action == "reset":
                if display.setup_task:
                    display.setup_task.cancel()
                    await asyncio.gather(display.setup_task, return_exceptions=True)
                display.setup = {}
                display.publish()
            else:
                raise ValueError("Unknown setup action.")
        else:
            raise ValueError(
                "Quick Connect is available when the app runs in live mode."
            )
    except (TypeError, ValueError) as error:
        return JSONResponse({"error": str(error)}, status_code=400)
    except OSError:
        return JSONResponse(
            {"error": "Could not save the display settings."}, status_code=500
        )
    return JSONResponse({"ok": True}, headers=SECURITY_HEADERS)


async def stream(socket: WebSocket):
    if not same_origin(socket):
        await socket.close(code=1008)
        return
    await socket.accept()
    display = socket.app.state.display
    changed = asyncio.Event()
    changed.set()
    display.listeners.add(changed)

    async def send_snapshots():
        while True:
            await changed.wait()
            changed.clear()
            await socket.send_json(display.snapshot())

    async def until_disconnect():
        async for _ in socket.iter_text():
            pass

    tasks = {
        asyncio.create_task(send_snapshots()),
        asyncio.create_task(until_disconnect()),
    }
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        display.listeners.discard(changed)
        for task in tasks:
            task.cancel()
        for result in await asyncio.gather(*tasks, return_exceptions=True):
            if isinstance(result, Exception) and not isinstance(
                result, (OSError, WebSocketDisconnect)
            ):
                raise result


def make_app(demo: bool = False, directory: Path | None = None) -> Starlette:
    @asynccontextmanager
    async def lifespan(app):
        display = app.state.display = Display(demo, directory or data_dir())
        tasks = [
            asyncio.create_task(display.poll()),
            asyncio.create_task(display.services.poll(display.publish)),
            asyncio.create_task(display.glance.poll(display.publish)),
        ]
        try:
            yield
        finally:
            if display.setup_task:
                tasks.append(display.setup_task)
            if display.album_task:
                tasks.append(display.album_task)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    return Starlette(
        routes=[
            Route("/", index),
            Route("/health", health),
            Route("/api/artwork/{key}", artwork_image),
            Route("/api/selection", commands, methods=["POST"]),
            Route("/api/theme", commands, methods=["POST"]),
            Route("/api/cover-style", commands, methods=["POST"]),
            Route("/api/title-scroll", commands, methods=["POST"]),
            Route("/api/services", commands, methods=["POST"]),
            Route("/api/clock-weather", commands, methods=["POST"]),
            Route("/api/weather-search", commands, methods=["POST"]),
            Route("/api/setup", commands, methods=["POST"]),
            WebSocketRoute("/ws", stream),
            Mount("/static", StaticFiles(directory=STATIC)),
        ],
        middleware=[
            Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
        ],
        lifespan=lifespan,
    )
