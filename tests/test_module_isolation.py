import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from peekbead import jellyfin_screen
from peekbead.app import make_app
from peekbead.config import write_json
from peekbead.glance import Glance, forecast
from peekbead.playback import Devices
from peekbead.services import Services

ORIGIN = {"Origin": "http://localhost"}


@asynccontextmanager
async def snapshots(app):
    incoming, outgoing = asyncio.Queue(), asyncio.Queue()
    scope = {
        "type": "websocket",
        "path": "/ws",
        "headers": [(b"host", b"localhost"), (b"origin", b"http://localhost")],
    }
    incoming.put_nowait({"type": "websocket.connect"})
    task = asyncio.create_task(app(scope, incoming.get, outgoing.put))

    async def receive():
        return await asyncio.wait_for(outgoing.get(), timeout=3)

    async def frame():
        return (await receive())["text"]

    def view(screen):
        incoming.put_nowait(
            {"type": "websocket.receive", "text": json.dumps({"screen": screen})}
        )

    try:
        assert (await receive())["type"] == "websocket.accept"
        yield frame, view
    finally:
        incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(task, timeout=3)


class ModuleIsolationTests(unittest.IsolatedAsyncioTestCase):
    def test_malformed_session_does_not_poison_later_snapshots(self):
        devices = Devices("display", None, {})
        devices.selected = "player"
        devices.update(
            [
                {
                    "DeviceId": "player",
                    "DeviceName": {"bad": True},
                    "PlayState": 7,
                    "NowPlayingItem": {
                        "Type": "Audio",
                        "Name": "A Quiet Orbit",
                        "Artists": 12,
                    },
                },
            ]
        )
        row = devices.snapshot(True)[0]
        self.assertEqual(row["name"], "Unnamed device")
        self.assertEqual(row["playback"]["title"], "A Quiet Orbit")
        self.assertIsNone(row["playback"]["position"])
        devices.update([{"DeviceId": "player", "DeviceName": "Desk Speakers"}])
        self.assertEqual(devices.snapshot(True)[0]["name"], "Desk Speakers")
        devices.update([])
        self.assertEqual(devices.snapshot(True)[0]["state"], "offline")

    async def test_unserializable_weather_does_not_break_the_socket(self):
        broken = {"clock": "analog", "observation": {"code": float("nan")}}
        with (
            TemporaryDirectory() as directory,
            patch.object(Glance, "snapshot", return_value=broken),
            self.assertLogs("uvicorn.error", level="ERROR"),
        ):
            app = make_app(True, Path(directory))
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://localhost"
                ) as client,
                snapshots(app) as (frame, _),
            ):
                raw = await frame()
                self.assertNotIn("NaN", raw)
                snapshot = json.loads(raw)
                self.assertEqual(snapshot["glance"]["status"], "unavailable")
                self.assertEqual(snapshot["status"], "ready")
                self.assertEqual(len(snapshot["services"]), 3)
                reply = await client.post(
                    "/api/selection",
                    headers=ORIGIN,
                    json={"action": "select", "id": "demo-audio"},
                )
                self.assertTrue(reply.json()["ok"])
                self.assertEqual(json.loads(await frame())["selected"], "demo-audio")

    async def test_failed_services_worker_recovers_without_restarting_the_app(self):
        attempts = 0

        async def poll(services, publish):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("simulated collector crash")
            services.results = {"good": {"status": "reachable", "code": 200, "ms": 32}}
            publish()
            await asyncio.Event().wait()

        with (
            TemporaryDirectory() as directory,
            patch.object(Services, "poll", poll),
            self.assertLogs("uvicorn.error", level="ERROR"),
        ):
            root = Path(directory)
            write_json(
                root / "services.json",
                {
                    "services": [
                        {"id": "bad", "name": "Broken entry", "url": None},
                        {"id": "good", "name": "NAS", "url": "https://nas.example"},
                    ]
                },
            )
            app = make_app(False, root)
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://localhost"
                ) as client,
            ):
                async with snapshots(app) as (frame, _):
                    first = json.loads(await frame())
                    self.assertEqual(first["status"], "unconfigured")
                    self.assertEqual(
                        first["services"],
                        [{"id": "good", "name": "NAS", "status": "unavailable"}],
                    )
                    health = await client.get("/health")
                    self.assertEqual(health.json(), {"ready": True})
                    theme = await client.post(
                        "/api/theme", headers=ORIGIN, json={"theme": "tokyo"}
                    )
                    self.assertEqual(theme.json(), {"ok": True})
                    self.assertEqual(json.loads(await frame())["theme"], "tokyo")
                    self.assertEqual(
                        json.loads(await frame())["services"][0]["status"], "reachable"
                    )
                async with snapshots(app) as (frame, _):
                    self.assertEqual(json.loads(await frame())["theme"], "tokyo")

    async def test_weather_rejects_non_finite_provider_code(self):
        def response(_request):
            return httpx.Response(
                200,
                content='{"current":{"temperature_2m":68,"weather_code":NaN,"is_day":1}}',
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            observation = await forecast(client, {"latitude": 0, "longitude": 0}, "F")
        self.assertIsNone(observation)


class JellyfinViewingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.root = Path(directory)
        write_json(
            self.root / "connection.json",
            {
                "url": "https://media.example",
                "device_id": "kiosk",
                "user_id": "demo",
                "token": "demo-token",
            },
        )
        self.app = make_app(False, self.root)

    def mock_jellyfin(self, respond):
        transport = httpx.MockTransport(respond)
        self.enterContext(
            patch.object(
                jellyfin_screen.jellyfin,
                "client",
                side_effect=lambda *_: httpx.AsyncClient(
                    base_url="https://media.example",
                    transport=transport,
                ),
            )
        )

    async def test_playback_commands_target_only_the_selected_controllable_session(self):
        session_id = "a" * 32
        session = {
            "Id": session_id,
            "UserId": "demo",
            "DeviceId": "player",
            "SupportsRemoteControl": True,
            "NowPlayingItem": {"Type": "Audio", "Name": "A Quiet Orbit"},
        }
        sent = []

        def respond(request):
            if request.method == "GET":
                return httpx.Response(200, json=[session])
            sent.append(request.url.path)
            return httpx.Response(204)

        self.mock_jellyfin(respond)
        async with (
            self.app.router.lifespan_context(self.app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="http://localhost"
            ) as client,
            snapshots(self.app) as (frame, view),
        ):
            view("jellyfin")
            while json.loads(await frame())["status"] != "ready":
                pass
            reply = await client.post(
                "/api/selection", headers=ORIGIN, json={"action": "select", "id": "player"}
            )
            self.assertEqual(reply.status_code, 200)
            snapshot = await frame()
            self.assertTrue(json.loads(snapshot)["devices"][0]["canControlPlayback"])
            self.assertNotIn(session_id, snapshot)
            for command in ("PreviousTrack", "PlayPause", "NextTrack"):
                reply = await client.post(
                    "/api/playback", headers=ORIGIN, json={"command": command, "id": "player"}
                )
                self.assertEqual(reply.json(), {"ok": True})
            for command, device, headers, expected in (
                ("PlayPause", "other", ORIGIN, 409),
                ("Stop", "player", ORIGIN, 400),
                ("PlayPause", "player", {}, 403),
            ):
                reply = await client.post(
                    "/api/playback", headers=headers, json={"command": command, "id": device}
                )
                self.assertEqual(reply.status_code, expected)
            view("services")
            while json.loads(await frame())["status"] != "connecting":
                pass
            reply = await client.post(
                "/api/playback", headers=ORIGIN, json={"command": "NextTrack", "id": "player"}
            )
            self.assertEqual(reply.status_code, 409)
            self.assertEqual(sent, [
                f"/Sessions/{session_id}/Playing/{command}"
                for command in ("PreviousTrack", "PlayPause", "NextTrack")
            ])

    async def test_polls_only_while_any_viewer_shows_jellyfin(self):
        requests = asyncio.Queue()

        def respond(request):
            requests.put_nowait(request.url.path)
            return httpx.Response(200, json=[])

        self.mock_jellyfin(respond)
        self.enterContext(patch.object(jellyfin_screen, "POLL_INTERVAL", 0.04))

        async def no_requests():
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(requests.get(), timeout=0.12)

        async def viewer_count(expected):
            async with asyncio.timeout(1):
                while len(self.app.state.display.jellyfin_viewers) != expected:
                    await asyncio.sleep(0.005)

        async with self.app.router.lifespan_context(self.app):
            await no_requests()
            async with snapshots(self.app) as (_, view):
                view("services")
                await no_requests()
                view("jellyfin")
                self.assertEqual(
                    await asyncio.wait_for(requests.get(), timeout=1), "/Sessions"
                )
                async with snapshots(self.app) as (_, second_view):
                    second_view("jellyfin")
                    await viewer_count(2)
                    view("services")
                    await viewer_count(1)
                    self.assertEqual(
                        await asyncio.wait_for(requests.get(), timeout=1), "/Sessions"
                    )
                await viewer_count(0)
                while not requests.empty():
                    requests.get_nowait()
                await no_requests()
                view("jellyfin")
                self.assertEqual(
                    await asyncio.wait_for(requests.get(), timeout=1), "/Sessions"
                )

    async def test_last_disconnection_cancels_in_flight_poll(self):
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def respond(_request):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        self.mock_jellyfin(respond)
        async with self.app.router.lifespan_context(self.app):
            async with snapshots(self.app) as (_, view):
                view("jellyfin")
                await asyncio.wait_for(started.wait(), timeout=1)
            await asyncio.wait_for(cancelled.wait(), timeout=1)

    async def test_manual_pause_persists_and_resume_still_requires_a_viewer(self):
        requests = asyncio.Queue()

        def respond(request):
            requests.put_nowait(request.url.path)
            return httpx.Response(200, json=[])

        self.mock_jellyfin(respond)
        self.enterContext(patch.object(jellyfin_screen, "POLL_INTERVAL", 0.04))

        async def update(client, paused):
            reply = await client.post(
                "/api/jellyfin-updates", headers=ORIGIN, json={"paused": paused}
            )
            self.assertEqual(reply.json(), {"ok": True})

        async def assert_paused():
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(requests.get(), timeout=0.12)

        async with (
            self.app.router.lifespan_context(self.app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="http://localhost"
            ) as client,
            snapshots(self.app) as (frame, view),
        ):
            view("jellyfin")
            await asyncio.wait_for(requests.get(), timeout=1)
            await update(client, True)
            while not json.loads(await frame())["updatesPaused"]:
                pass
            while not requests.empty():
                requests.get_nowait()
            await assert_paused()

        restarted = make_app(False, self.root)
        async with (
            restarted.router.lifespan_context(restarted),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=restarted),
                base_url="http://localhost",
            ) as client,
            snapshots(restarted) as (frame, view),
        ):
            self.assertTrue(json.loads(await frame())["updatesPaused"])
            await update(client, False)
            await assert_paused()
            view("jellyfin")
            self.assertEqual(
                await asyncio.wait_for(requests.get(), timeout=1), "/Sessions"
            )
