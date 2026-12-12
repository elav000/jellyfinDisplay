from datetime import UTC, datetime
from time import monotonic

from .playback import TICKS_PER_SECOND

STARTED = monotonic()
DEMO_AUDIO_DEVICE = "demo-audio"


def demo_sessions() -> list[dict]:
    def session(id, name, app, user, item=None, position=0, paused=False):
        return {
            "Id": id + "-session",
            "DeviceId": id,
            "DeviceName": name,
            "Client": app,
            "UserName": user,
            "NowPlayingItem": item,
            "LastPlaybackCheckIn": datetime.now(UTC).isoformat(),
            "PlayState": {
                "PositionTicks": int(
                    (position + (0 if paused else monotonic() - STARTED))
                    * TICKS_PER_SECOND
                ),
                "IsPaused": paused,
                "PlayMethod": "DirectPlay",
            },
        }

    return [
        session(
            "demo-tv",
            "Living Room TV",
            "Jellyfin for Android TV",
            "Alex",
            {
                "Id": "movie",
                "Name": "Interstellar",
                "Type": "Movie",
                "ProductionYear": 2014,
                "Genres": ["Science Fiction"],
                "RunTimeTicks": 10140 * TICKS_PER_SECOND,
                "MediaStreams": [
                    {
                        "Type": "Video",
                        "Codec": "hevc",
                        "Height": 1080,
                        "BitRate": 8_300_000,
                    }
                ],
            },
            4158,
        ),
        session(
            "demo-tablet",
            "Kitchen Tablet",
            "Jellyfin Web",
            "Sam",
            {
                "Name": "The Signal",
                "Type": "Episode",
                "SeriesName": "The Observatory",
                "ParentIndexNumber": 2,
                "IndexNumber": 4,
                "RunTimeTicks": 2800 * TICKS_PER_SECOND,
            },
            1080,
            paused=True,
        ),
        session(
            DEMO_AUDIO_DEVICE,
            "Desk Speakers",
            "Finamp",
            "Sam",
            {
                "Name": "A Quiet Orbit",
                "Type": "Audio",
                "Artists": ["Night Lines"],
                "Album": "After Dark",
                "MediaStreams": [
                    {
                        "Type": "Audio",
                        "Index": 0,
                        "BitRate": 985_000,
                        "Codec": "flac",
                        "BitDepth": 16,
                        "SampleRate": 44_100,
                    }
                ],
                "RunTimeTicks": 480 * TICKS_PER_SECOND,
            },
            64,
        ),
        session(
            "demo-laptop",
            "Laptop",
            "Jellyfin Web",
            "Jordan",
            {
                "Name": "The Long Way to the Other Side of the World",
                "Type": "Movie",
                "ProductionYear": 2024,
                "RunTimeTicks": 6180 * TICKS_PER_SECOND,
            },
            860,
        ),
        session("demo-projector", "Projector", "Jellyfin for Android TV", "Alex"),
    ]
