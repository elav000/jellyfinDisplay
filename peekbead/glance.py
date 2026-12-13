import asyncio
from math import isfinite
from pathlib import Path
from time import monotonic

import httpx

from .config import read_json, write_json

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
CLOCK_MODES = ("12-hour", "24-hour", "analog")
WEATHER_REFRESH = 15 * 60
WEATHER_RETRY = 2 * 60
WEATHER_MAX_AGE = 60 * 60


def location_data(value: dict | None) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise TypeError("Choose a city from the search results.")
    label, latitude, longitude = (
        value.get(key) for key in ("label", "latitude", "longitude")
    )
    if (
        not isinstance(label, str)
        or not 1 <= len(label.strip()) <= 180
        or type(latitude) not in (int, float)
        or not -90 <= latitude <= 90
        or type(longitude) not in (int, float)
        or not -180 <= longitude <= 180
    ):
        raise ValueError("Choose a city from the search results.")
    return {"label": label.strip(), "latitude": latitude, "longitude": longitude}


async def find_locations(query: str) -> list[dict]:
    if not isinstance(query, str) or not 2 <= len(query.strip()) <= 100:
        raise ValueError("Enter a city or postal code.")
    async with (
        httpx.AsyncClient(timeout=6, trust_env=False) as client,
        asyncio.timeout(8),
    ):
        response = await client.get(
            GEOCODING_URL, params={"name": query.strip(), "count": 5, "language": "en"}
        )
        response.raise_for_status()
        data = response.json()
        results = data.get("results") if isinstance(data, dict) else None
    locations = []
    for row in results if isinstance(results, list) else []:
        if not isinstance(row, dict):
            continue
        parts = [row.get(key) for key in ("name", "admin1", "country")]
        label = ", ".join(
            dict.fromkeys(part for part in parts if isinstance(part, str) and part)
        )
        try:
            locations.append(
                location_data(
                    {
                        "label": label,
                        "latitude": row.get("latitude"),
                        "longitude": row.get("longitude"),
                    }
                )
            )
        except ValueError:
            continue
    return locations


async def forecast(client: httpx.AsyncClient, location: dict, unit: str) -> dict | None:
    try:
        async with asyncio.timeout(8):
            response = await client.get(
                FORECAST_URL,
                params={
                    "latitude": location["latitude"],
                    "longitude": location["longitude"],
                    "current": "temperature_2m,weather_code,is_day",
                    "temperature_unit": "fahrenheit" if unit == "F" else "celsius",
                },
            )
        response.raise_for_status()
        current = response.json()["current"]
        temperature = current["temperature_2m"]
        code, day = current["weather_code"], current["is_day"]
        if (
            type(temperature) not in (int, float)
            or not isfinite(temperature)
            or type(code) is not int
            or not 0 <= code <= 99
            or day not in (0, 1)
        ):
            return None
        return {
            "temperature": round(temperature),
            "code": code,
            "day": bool(day),
        }
    except (
        httpx.HTTPError,
        TimeoutError,
        ValueError,
        TypeError,
        KeyError,
        OverflowError,
    ):
        return None


class Glance:
    def __init__(self, path: Path):
        self.path = path
        self.changed = asyncio.Event()
        self.clock = "12-hour"
        self.unit = "F"
        self.location = None
        self.observation = None
        self.last_success = 0
        self.status = "disabled"
        try:
            saved = read_json(path)
            if saved.get("clock") in CLOCK_MODES:
                self.clock = saved["clock"]
            if saved.get("unit") in ("F", "C"):
                self.unit = saved["unit"]
            self.location = location_data(saved.get("location"))
        except (OSError, ValueError, TypeError):
            pass
        if self.location:
            self.status = "loading"

    async def change(self, payload: dict) -> None:
        clock, unit = payload.get("clock"), payload.get("unit")
        if (
            not isinstance(clock, str)
            or clock not in CLOCK_MODES
            or unit not in ("F", "C")
        ):
            raise ValueError("Choose a clock style and temperature unit.")
        location = location_data(payload.get("location"))
        write_json(self.path, {"clock": clock, "unit": unit, "location": location})
        update_weather = (location, unit) != (self.location, self.unit)
        self.clock, self.location, self.unit = clock, location, unit
        if update_weather:
            self.observation = None
            self.last_success = 0
            self.status = "loading" if location else "disabled"
            self.changed.set()

    def snapshot(self) -> dict:
        return {
            "clock": self.clock,
            "location": self.location,
            "unit": self.unit,
            "observation": self.observation,
            "status": self.status,
        }

    def failed(self) -> None:
        if monotonic() - self.last_success >= WEATHER_MAX_AGE:
            self.observation = None
        self.status = (
            "stale"
            if self.observation
            else "unavailable"
            if self.location
            else "disabled"
        )

    async def poll(self, publish) -> None:
        async with httpx.AsyncClient(timeout=6, trust_env=False) as client:
            while True:
                self.changed.clear()
                location, unit = self.location, self.unit
                delay = None
                if location:
                    observation = await forecast(client, location, unit)
                    if (location, unit) != (self.location, self.unit):
                        continue
                    if observation:
                        self.observation = observation
                        self.last_success = monotonic()
                        self.status = "ready"
                        delay = WEATHER_REFRESH
                    else:
                        delay = WEATHER_RETRY
                        self.failed()
                    publish()
                try:
                    await asyncio.wait_for(self.changed.wait(), timeout=delay)
                except TimeoutError:
                    pass
