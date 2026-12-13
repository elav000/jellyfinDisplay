from collections import defaultdict
from datetime import UTC, datetime
from time import monotonic
from uuid import UUID

TICKS_PER_SECOND = 10_000_000
MAX_REPORT_AGE = 90
METHODS = {
    "DirectPlay": "Direct Play",
    "DirectStream": "Direct Stream",
    "Transcode": "Transcoding",
}
Artwork = tuple[tuple[str, str | None], ...]


def mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def objects(value: object) -> list[dict]:
    return (
        [row for row in value if isinstance(row, dict)]
        if isinstance(value, list)
        else []
    )


def string(value: object, default: str = "") -> str:
    return value if isinstance(value, str) and value.strip() else default


def item_key(value) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        key = UUID(value)
    except ValueError:
        return None
    return key.hex if key.int else None


def music_artwork(item: dict) -> Artwork:
    if item.get("Type") != "Audio":
        return ()
    references = []
    for index, (item_id, tag) in enumerate(
        (
            (item.get("AlbumId"), item.get("AlbumPrimaryImageTag")),
            (item.get("Id"), mapping(item.get("ImageTags")).get("Primary")),
        )
    ):
        key = item_key(item_id)
        if key and all(existing_id != key for existing_id, _ in references):
            valid_tag = tag if isinstance(tag, str) and 0 < len(tag) <= 128 else None
            references.append((key, valid_tag))
            if index == 0 and valid_tag:
                break  # Reuse the reported album cover across tracks.
    return tuple(references)


def seconds(ticks) -> float | None:
    if type(ticks) is int and 0 <= ticks <= 2**63 - 1:
        return ticks / TICKS_PER_SECOND
    return None


def date(value) -> float:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            return max(0, parsed.replace(tzinfo=parsed.tzinfo or UTC).timestamp())
        except (ValueError, OverflowError):
            pass
    return 0


def positive_int(value) -> int | None:
    return value if type(value) is int and value > 0 else None


def playback_metrics(item: dict, play: dict, session: dict) -> dict:
    method = string(play.get("PlayMethod"))
    if method not in METHODS:
        return {}
    transcode = mapping(session.get("TranscodingInfo"))
    output = positive_int(transcode.get("Bitrate"))
    use_output_bitrate = method == "Transcode" or (
        method == "DirectStream" and output is not None
    )

    sources = objects(item.get("MediaSources"))
    source_id = play.get("MediaSourceId")
    source = sources[0] if len(sources) == 1 else {}
    if source_id:
        source = next((row for row in sources if row.get("Id") == source_id), {})
    streams = objects(item.get("MediaStreams")) or objects(source.get("MediaStreams"))
    source_bitrate = positive_int(source.get("Bitrate"))
    if item.get("Type") == "Audio":
        audio = [stream for stream in streams if stream.get("Type") == "Audio"]
        index = play.get("AudioStreamIndex")
        stream = audio[0] if len(audio) == 1 else {}
        if index is not None:
            stream = next((row for row in audio if row.get("Index") == index), {})
        if method == "Transcode" and transcode.get("IsAudioDirect") is not True:
            return {
                "bitrate": output,
                "audioCodec": string(transcode.get("AudioCodec")) or None,
            }
        return {
            "bitrate": output
            if use_output_bitrate
            else positive_int(stream.get("BitRate")) or source_bitrate,
            "audioCodec": string(stream.get("Codec"))
            or string(transcode.get("AudioCodec"))
            or None,
            "bitDepth": positive_int(stream.get("BitDepth")),
            "sampleRate": positive_int(stream.get("SampleRate")),
        }
    if use_output_bitrate:
        return {"bitrate": output}
    if source_bitrate:
        return {"bitrate": source_bitrate}
    video = [stream for stream in streams if stream.get("Type") == "Video"]
    if len(video) == 1:
        return {
            "bitrate": positive_int(video[0].get("BitRate")),
            "videoBitrateOnly": True,
        }
    return {}


def media_details(item: dict, play: dict, session: dict) -> dict:
    kind = string(item.get("Type"), "Media")
    title = string(item.get("Name"), "Unknown title")
    year = positive_int(item.get("ProductionYear")) or string(
        item.get("ProductionYear")
    )
    raw_genres = item.get("Genres")
    genres = (
        [value for value in raw_genres if isinstance(value, str)]
        if isinstance(raw_genres, list)
        else []
    )
    subtitle = " · ".join(str(part) for part in [year, *genres[:2]] if part)
    music = {}
    if kind == "Episode":
        season, episode = item.get("ParentIndexNumber"), item.get("IndexNumber")
        end = item.get("IndexNumberEnd")
        number = f"S{season:02d}" if type(season) is int else ""
        if type(episode) is int:
            number += f"E{episode:02d}"
            if type(end) is int and end > episode:
                number += f"–{end:02d}"
        if series := string(item.get("SeriesName")):
            title, subtitle = (
                series,
                " · ".join(filter(None, [number, title])),
            )
        else:
            subtitle = number
    elif kind == "Audio":
        artists = item.get("Artists")
        artist = (
            ", ".join(filter(None, map(string, artists)))
            if isinstance(artists, list)
            else ""
        )
        artist = artist or string(item.get("AlbumArtist"))
        album = string(item.get("Album"))
        music = {"artist": artist, "album": album}
        subtitle = " · ".join(filter(None, [artist, album]))

    live = bool(play.get("LiveStreamId")) or kind in {
        "TvChannel",
        "Channel",
        "LiveTvChannel",
    }
    method = string(play.get("PlayMethod"))
    video = {}
    if method == "Transcode":
        info = mapping(session.get("TranscodingInfo"))
        video = {"Height": info.get("Height"), "Codec": info.get("VideoCodec")}
    elif method in {"DirectPlay", "DirectStream"}:
        tracks = [
            stream
            for stream in objects(item.get("MediaStreams"))
            if stream.get("Type") == "Video"
        ]
        if len(tracks) == 1:
            video = tracks[0]
    height, codec = video.get("Height"), video.get("Codec")
    # A reported frame can be cropped. Show its actual height.
    diagnostics = " · ".join(
        part
        for part in [
            f"{height}p" if type(height) is int and height > 0 else "",
            string(codec).upper(),
        ]
        if part
    )
    return {
        "type": {
            "Audio": "Music",
            "TvChannel": "Live TV",
            "LiveTvChannel": "Live TV",
        }.get(kind, kind),
        "title": title,
        "subtitle": subtitle,
        "runtime": None if live else seconds(item.get("RunTimeTicks")) or None,
        "live": live,
        "method": METHODS.get(method),
        "diagnostics": diagnostics,
        **music,
        **playback_metrics(item, play, session),
    }


class Devices:
    def __init__(self, own_device_id: str, pin: dict | None, names: dict[str, str]):
        self.own_device_id = own_device_id.lower()
        self.known = {pin["id"]: pin} if pin else {}
        self.selected = pin["id"] if pin else None
        self.pinned = self.selected if pin else None
        self.names = names
        self.current = {}
        self.reports = {}

    def update(self, sessions: list) -> None:
        now, wall_time = monotonic(), datetime.now(UTC).timestamp()
        grouped = defaultdict(list)
        for session in sessions:
            if not isinstance(session, dict):
                continue
            device_id = session.get("DeviceId")
            if not isinstance(device_id, str) or not device_id.strip():
                continue
            key = device_id.lower()
            if key != self.own_device_id:
                grouped[key].append(session)

        current, reports = {}, {}
        for key, group in grouped.items():
            latest = max(group, key=lambda row: date(row.get("LastActivityDate")))
            device = {
                "id": key,
                "name": string(
                    latest.get("DeviceName"),
                    self.known.get(key, {}).get("name", "Unnamed device"),
                ),
                "client": string(latest.get("Client")),
            }
            self.known[key] = device
            current[key] = {"state": "offline"}
            active = [row for row in group if row.get("IsActive") is not False]
            if not active:
                continue
            current[key] = {
                "state": "idle",
                "user": string(latest.get("UserName")) or None,
            }
            playing = [row for row in active if mapping(row.get("NowPlayingItem"))]
            recent = [
                row
                for row in playing
                if not (
                    0
                    < date(row.get("LastPlaybackCheckIn"))
                    < wall_time - MAX_REPORT_AGE
                )
                or mapping(row.get("PlayState")).get("IsPaused") is True
            ]
            candidates = recent or playing
            if len(candidates) > 1:
                current[key] = {"state": "ambiguous"}
                continue
            if not candidates:
                continue
            session = candidates[0]
            item = session["NowPlayingItem"]
            play = mapping(session.get("PlayState"))
            state = (
                "stale"
                if not recent
                else ("paused" if play.get("IsPaused") is True else "playing")
            )
            position = seconds(play.get("PositionTicks"))
            playback = media_details(item, play, session)
            reported_at = date(session.get("LastPlaybackCheckIn"))
            sample = (
                string(session.get("Id")),
                string(item.get("Id"), playback["title"]),
                state,
                reported_at or position,
            )
            previous = self.reports.get(key)
            if (
                previous
                and previous[0] == sample
                and position is not None
                and previous[2] is not None
            ):
                # Jellyfin may advance position itself between client check-ins.
                # Keep the same monotonic anchor until a fresh client report arrives.
                _, anchor, position = previous
            else:
                anchor = now
            max_advance = MAX_REPORT_AGE
            if reported_at > 0:
                max_advance = max(
                    0,
                    min(
                        MAX_REPORT_AGE,
                        MAX_REPORT_AGE - (wall_time - reported_at) + (now - anchor),
                    ),
                )
            reports[key] = (sample, anchor, position)
            current[key] = {
                "state": state,
                "user": string(session.get("UserName")) or None,
                "playback": playback,
                "control_session": item_key(session.get("Id"))
                if state in {"playing", "paused"}
                and item.get("Type") == "Audio"
                and session.get("SupportsRemoteControl") is True
                else None,
                "artwork": music_artwork(item),
                "albumId": item_key(item.get("AlbumId"))
                if item.get("Type") == "Audio"
                else None,
                "position": position,
                "anchor": anchor,
                "max_advance": max_advance,
            }
        self.current = current
        self.reports = reports

    def snapshot(self, ready: bool) -> list[dict]:
        result = []
        for key, device in self.known.items():
            observed = (
                self.current.get(key, {"state": "offline"})
                if ready
                else {"state": "unknown"}
            )
            nickname = self.names.get(key)
            row = {
                **device,
                "name": nickname or device["name"],
                "jellyfinName": device["name"],
                "nickname": nickname,
                "state": observed["state"],
                "user": observed.get("user"),
            }
            if (playback := observed.get("playback")) is not None:
                row["title"] = playback["title"]
                if key == self.selected:
                    position = observed["position"]
                    remaining = 0
                    if observed["state"] == "playing" and position is not None:
                        elapsed = min(
                            monotonic() - observed["anchor"], observed["max_advance"]
                        )
                        position += elapsed
                        remaining = observed["max_advance"] - elapsed
                    if playback["runtime"] is not None and position is not None:
                        position = min(position, playback["runtime"])
                    row["playback"] = {
                        **playback,
                        "position": position,
                        "advanceFor": remaining,
                    }
                    row["canControlPlayback"] = bool(observed["control_session"])
            result.append(row)
        return sorted(
            result,
            key=lambda row: (
                row["state"] == "offline",
                row["name"].casefold(),
                row["id"],
            ),
        )
