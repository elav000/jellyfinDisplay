import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from time import monotonic

import httpx
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect

from .config import data_dir, load, write_json
from .glance import Glance, find_locations
from .jellyfin_screen import UNAVAILABLE as JELLYFIN_UNAVAILABLE
from .jellyfin_screen import JellyfinScreen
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
PLAYBACK_LAYOUTS = ("side-by-side", "large-cover")
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
}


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


@dataclass
class Feature:
    name: str
    snapshot: Callable[[], dict]
    unavailable: dict
    poll: Callable[[], Awaitable[None]] | None
    failed: Callable[[], None]
    commands: dict[str, Callable[[dict], Awaitable[dict | None]]]
    close: Callable[[], Awaitable[None]] | None = None


async def run_feature(feature: Feature, publish: Callable[[], None]) -> None:
    delay = 1
    while True:
        started = monotonic()
        try:
            await feature.poll()
            raise RuntimeError("A running collector stopped.")
        except Exception:
            LOG.exception("%s collector failed. Retrying.", feature.name)
            feature.failed()
            publish()
            if monotonic() - started >= 30:
                delay = 1
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)


def encode_snapshot(value: dict) -> str:
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


async def search_weather(payload: dict) -> dict:
    try:
        return {"locations": await find_locations(payload.get("query"))}
    except (httpx.HTTPError, TimeoutError):
        raise HTTPException(
            502, "Could not reach the weather search. Try again shortly."
        ) from None


class Display:
    def __init__(self, demo: bool, directory: Path):
        self.demo = demo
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
        layout = appearance.get("layout")
        self.playback_layout = layout if layout in PLAYBACK_LAYOUTS else "side-by-side"
        self.listeners: set[asyncio.Event] = set()
        self.jellyfin_viewers: set[asyncio.Event] = set()
        self.jellyfin = JellyfinScreen(demo, directory, self.publish)
        services = Services(directory / "services.json", demo)
        glance = Glance(directory / "clock-weather.json")
        # Register each built-in feature's public state, commands and collector in one place.
        self.features = (
            Feature(
                "Jellyfin",
                self.jellyfin.snapshot,
                JELLYFIN_UNAVAILABLE,
                self.jellyfin.poll,
                self.jellyfin.failed,
                {
                    "selection": self.jellyfin.change_selection,
                    "playback": self.jellyfin.change_playback,
                    "setup": self.jellyfin.change_setup,
                    "jellyfin-updates": self.jellyfin.change_updates,
                },
                self.jellyfin.close,
            ),
            Feature(
                "Services",
                lambda: {"services": services.snapshot()},
                {"services": []},
                None if demo else partial(services.poll, self.publish),
                services.failed,
                {"services": services.change},
            ),
            Feature(
                "Weather",
                lambda: {"glance": glance.snapshot()},
                {
                    "glance": {
                        "clock": "12-hour",
                        "unit": "F",
                        "location": None,
                        "observation": None,
                        "status": "unavailable",
                    }
                },
                partial(glance.poll, self.publish),
                glance.failed,
                {"clock-weather": glance.change, "weather-search": search_weather},
            ),
        )
        self.commands = {
            "theme": self.change_theme,
            "cover-style": self.change_cover_style,
            "title-scroll": self.change_title_scroll,
            "playback-layout": self.change_playback_layout,
        }
        for feature in self.features:
            if self.commands.keys() & feature.commands.keys():
                raise ValueError(
                    f"{feature.name} registered a duplicate display command."
                )
            self.commands.update(feature.commands)

    def publish(self) -> None:
        for listener in self.listeners:
            listener.set()

    def set_view(self, listener: asyncio.Event, screen: str | None) -> None:
        if screen == "jellyfin":
            self.jellyfin_viewers.add(listener)
        else:
            self.jellyfin_viewers.discard(listener)
        self.jellyfin.set_viewing(bool(self.jellyfin_viewers))

    def snapshot(self, *, validate_features: bool = False) -> dict:
        state = {
            "demo": self.demo,
            "theme": self.theme,
            "themes": THEMES,
            "coverStyle": self.cover_style,
            "titleScroll": self.title_scroll,
            "playbackLayout": self.playback_layout,
        }
        for feature in self.features:
            try:
                data = feature.snapshot()
                if validate_features:
                    encode_snapshot(data)
                state.update(data)
            except Exception:
                LOG.exception("Could not build the %s snapshot.", feature.name)
                state.update(feature.unavailable)
        return state

    def snapshot_message(self) -> str:
        try:
            return encode_snapshot(self.snapshot())
        except (TypeError, ValueError, OverflowError):
            # Keep the normal path to one encoding. Isolate invalid feature data if needed.
            return encode_snapshot(self.snapshot(validate_features=True))

    async def change_theme(self, payload: dict) -> None:
        theme = payload.get("theme")
        if not isinstance(theme, str) or theme not in THEME_IDS:
            raise ValueError("Choose a listed theme.")
        self.save_appearance(theme=theme)

    async def change_cover_style(self, payload: dict) -> None:
        self.save_appearance(cover=cover_style(payload))

    async def change_title_scroll(self, payload: dict) -> None:
        self.save_appearance(title_scroll=title_scroll_style(payload))

    async def change_playback_layout(self, payload: dict) -> None:
        layout = payload.get("layout")
        if layout not in PLAYBACK_LAYOUTS:
            raise ValueError("Choose a listed playback layout.")
        self.save_appearance(layout=layout)

    def save_appearance(
        self,
        *,
        theme: str | None = None,
        cover: dict | None = None,
        title_scroll: dict | None = None,
        layout: str | None = None,
    ) -> None:
        theme = self.theme if theme is None else theme
        cover = self.cover_style if cover is None else cover
        title_scroll = self.title_scroll if title_scroll is None else title_scroll
        layout = self.playback_layout if layout is None else layout
        write_json(
            self.theme_path,
            {"theme": theme, "cover": cover, "titleScroll": title_scroll, "layout": layout},
        )
        self.theme = theme
        self.cover_style = cover
        self.title_scroll = title_scroll
        self.playback_layout = layout


def same_origin(connection) -> bool:
    return (
        connection.headers.get("origin") == f"http://{connection.headers.get('host')}"
    )


async def index(request: Request):
    return FileResponse(STATIC / "index.html", headers=SECURITY_HEADERS)


async def health(request: Request):
    return JSONResponse({"ready": True}, headers=SECURITY_HEADERS)


async def artwork_image(request: Request):
    screen = request.app.state.display.jellyfin
    if image := await screen.artwork(request.path_params["key"]):
        content, media_type = image
        return Response(
            content,
            media_type=media_type,
            headers={**SECURITY_HEADERS, "Cache-Control": "private, max-age=300"},
        )
    return Response(status_code=404, headers=SECURITY_HEADERS)


async def commands(request: Request):
    display = request.app.state.display
    handler = display.commands.get(request.path_params["command"])
    if handler is None:
        return Response(status_code=404, headers=SECURITY_HEADERS)
    if not same_origin(request):
        return JSONResponse(
            {"error": "Open this page on the local display."}, status_code=403
        )
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        return JSONResponse({"error": "Expected JSON."}, status_code=415)
    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise TypeError("Expected an object.")
        result = await handler(payload)
    except (TypeError, ValueError) as error:
        return JSONResponse({"error": str(error)}, status_code=400)
    except HTTPException as error:
        return JSONResponse(
            {"error": error.detail},
            status_code=error.status_code,
            headers=SECURITY_HEADERS,
        )
    except OSError:
        return JSONResponse(
            {"error": "Could not save the display settings."}, status_code=500
        )
    if result is None:
        display.publish()
        result = {"ok": True}
    return JSONResponse(result, headers=SECURITY_HEADERS)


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
            await socket.send_text(display.snapshot_message())

    async def receive_views():
        async for message in socket.iter_text():
            try:
                view = json.loads(message)
            except (ValueError, RecursionError):
                continue
            if isinstance(view, dict) and "screen" in view:
                screen = view["screen"]
                if screen is None or isinstance(screen, str):
                    display.set_view(changed, screen)

    tasks = {
        asyncio.create_task(send_snapshots()),
        asyncio.create_task(receive_views()),
    }
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        display.listeners.discard(changed)
        display.set_view(changed, None)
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
            asyncio.create_task(
                run_feature(feature, display.publish), name=feature.name
            )
            for feature in display.features
            if feature.poll is not None
        ]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.gather(
                *(
                    feature.close()
                    for feature in display.features
                    if feature.close is not None
                )
            )

    return Starlette(
        routes=[
            Route("/", index),
            Route("/health", health),
            Route("/api/artwork/{key}", artwork_image),
            Route("/api/{command}", commands, methods=["POST"]),
            WebSocketRoute("/ws", stream),
            Mount("/static", StaticFiles(directory=STATIC)),
        ],
        middleware=[
            Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
        ],
        lifespan=lifespan,
    )
