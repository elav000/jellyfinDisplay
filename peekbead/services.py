import asyncio
from pathlib import Path
from time import monotonic
from uuid import uuid4

import httpx

from .config import load, write_json
from .network import http_url


class Services:
    def __init__(self, path: Path, demo: bool):
        self.path, self.demo = path, demo
        self.changed = asyncio.Event()
        self.results = {}
        self.entries = {}
        rows = load(path).get("services")
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            key, name = row.get("id"), row.get("name")
            if not isinstance(key, str) or not isinstance(name, str):
                continue
            try:
                self.entries[key] = {"name": name, "url": http_url(row.get("url"))}
            except (TypeError, ValueError):
                continue

    def snapshot(self):
        if self.demo:
            return [
                {
                    "id": "demo-nas",
                    "name": "Home NAS",
                    "status": "reachable",
                    "code": 200,
                    "ms": 32,
                },
                {
                    "id": "demo-photos",
                    "name": "Photos",
                    "status": "reachable",
                    "code": 200,
                    "ms": 54,
                },
                {
                    "id": "demo-backups",
                    "name": "Backup Dashboard",
                    "status": "protected",
                    "code": 401,
                    "ms": 41,
                },
            ]
        return [
            {
                "id": key,
                "name": row["name"],
                **self.results.get(key, {"status": "checking"}),
            }
            for key, row in self.entries.items()
        ]

    async def change(self, payload: dict):
        if self.demo:
            raise ValueError("Run the app in live mode to configure services.")
        entries = self.entries.copy()
        if payload.get("action") == "add":
            name, url = payload.get("name"), payload.get("url")
            if (
                not isinstance(name, str)
                or not 1 <= len(name.strip()) <= 60
                or not isinstance(url, str)
            ):
                raise ValueError("Enter a service name and HTTP(S) address.")
            if len(entries) >= 24:
                raise ValueError("This display supports up to 24 service checks.")
            entries[uuid4().hex] = {"name": name.strip(), "url": http_url(url)}
        elif payload.get("action") == "remove":
            key = payload.get("id")
            if not isinstance(key, str) or key not in entries:
                raise ValueError("Choose a saved service.")
            del entries[key]
        else:
            raise ValueError("Unknown service action.")
        write_json(
            self.path,
            {"services": [{"id": key, **row} for key, row in entries.items()]},
        )
        self.entries = entries
        self.changed.set()

    def failed(self) -> None:
        self.results = {key: {"status": "unavailable"} for key in self.entries}

    async def poll(self, publish):
        async def check(client, url):
            started = monotonic()
            try:
                async with asyncio.timeout(5), client.stream("GET", url) as response:
                    code = response.status_code
                    if code in {401, 403}:
                        status = "protected"
                    elif 200 <= code < 400:
                        status = "reachable"
                    else:
                        status = "error"
                    return {
                        "status": status,
                        "code": code,
                        "ms": round((monotonic() - started) * 1000),
                    }
            except (httpx.HTTPError, TimeoutError):
                return {"status": "unreachable"}

        if self.demo:
            return
        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            while True:
                self.changed.clear()
                entries = self.entries
                results = await asyncio.gather(
                    *(check(client, row["url"]) for row in entries.values())
                )
                if entries is not self.entries:
                    continue
                self.results = dict(zip(entries, results, strict=True))
                publish()
                try:
                    await asyncio.wait_for(
                        self.changed.wait(), timeout=30 if entries else None
                    )
                except TimeoutError:
                    pass
