use std::{
    collections::{BTreeMap, HashMap},
    time::Instant,
};

use chrono::{DateTime, NaiveDateTime, Utc};
use serde_json::{Value, json};
use uuid::Uuid;

use crate::settings::{rows, text};

const TICKS_PER_SECOND: f64 = 10_000_000.0;
const MAX_REPORT_AGE: f64 = 90.0;
pub type Artwork = Vec<(String, Option<String>)>;

fn id(value: &Value) -> Option<String> {
    Uuid::parse_str(value.as_str()?)
        .ok()
        .filter(|id| !id.is_nil())
        .map(|id| id.simple().to_string())
}

fn number(value: &Value) -> Option<u64> {
    value.as_u64().filter(|n| *n > 0)
}

fn seconds(value: &Value) -> Option<f64> {
    value
        .as_i64()
        .filter(|ticks| *ticks >= 0)
        .map(|ticks| ticks as f64 / TICKS_PER_SECOND)
}

fn date(value: &Value) -> f64 {
    let value = text(value);
    DateTime::parse_from_rfc3339(value)
        .map(|date| date.timestamp_millis())
        .or_else(|_| {
            value
                .parse::<NaiveDateTime>()
                .map(|date| date.and_utc().timestamp_millis())
        })
        .unwrap_or_default() as f64
        / 1000.0
}

fn artwork(item: &Value) -> Artwork {
    let mut refs = Artwork::new();
    for (index, (item_id, tag)) in [
        (&item["AlbumId"], &item["AlbumPrimaryImageTag"]),
        (&item["Id"], &item["ImageTags"]["Primary"]),
    ]
    .into_iter()
    .enumerate()
    {
        if let Some(id) = id(item_id)
            && !refs.iter().any(|(seen, _)| *seen == id)
        {
            let tag = tag
                .as_str()
                .filter(|tag| !tag.is_empty() && tag.len() <= 128);
            refs.push((id, tag.map(str::to_owned)));
            if index == 0 && tag.is_some() {
                break;
            }
        }
    }
    refs
}

fn single<'a>(mut items: impl Iterator<Item = &'a Value>) -> &'a Value {
    items
        .next()
        .filter(|_| items.next().is_none())
        .unwrap_or(&Value::Null)
}

fn join(parts: &[&str]) -> String {
    parts
        .iter()
        .copied()
        .filter(|part| !part.is_empty())
        .collect::<Vec<_>>()
        .join(" · ")
}

fn media(item: &Value, play: &Value, session: &Value) -> Value {
    let kind = item["Type"].as_str().unwrap_or("Media");
    let method = text(&play["PlayMethod"]);
    let transcode = &session["TranscodingInfo"];
    let label = match method {
        "DirectPlay" => Some("Direct Play"),
        "DirectStream" => Some("Direct Stream"),
        "Transcode" => Some("Transcoding"),
        _ => None,
    };
    let name = item["Name"]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or("Unknown title");
    let year = number(&item["ProductionYear"]).map_or_else(
        || text(&item["ProductionYear"]).to_owned(),
        |n| n.to_string(),
    );
    let genres: Vec<_> = item["Genres"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .take(2)
        .collect();
    let mut title = name;
    let mut subtitle = join(&[&year, &join(&genres)]);
    let mut artist = String::new();
    let album = text(&item["Album"]);
    if kind == "Episode" {
        let mut episode = item["ParentIndexNumber"]
            .as_i64()
            .map_or_else(String::new, |season| format!("S{season:02}"));
        if let Some(index) = item["IndexNumber"].as_i64() {
            episode.push_str(&format!("E{index:02}"));
            if let Some(end) = item["IndexNumberEnd"].as_i64().filter(|end| *end > index) {
                episode.push_str(&format!("–{end:02}"));
            }
        }
        if let Some(series) = item["SeriesName"].as_str().filter(|s| !s.trim().is_empty()) {
            title = series;
            subtitle = join(&[&episode, name]);
        } else {
            subtitle = episode;
        }
    } else if kind == "Audio" {
        artist = item["Artists"]
            .as_array()
            .into_iter()
            .flatten()
            .map(text)
            .filter(|name| !name.is_empty())
            .collect::<Vec<_>>()
            .join(", ");
        if artist.is_empty() {
            artist = text(&item["AlbumArtist"]).to_owned();
        }
        subtitle = join(&[&artist, album]);
    }
    let live = !text(&play["LiveStreamId"]).is_empty()
        || matches!(kind, "TvChannel" | "Channel" | "LiveTvChannel");
    let runtime = (!live)
        .then(|| seconds(&item["RunTimeTicks"]).filter(|runtime| *runtime > 0.0))
        .flatten();
    let (height, codec) = if method == "Transcode" {
        (number(&transcode["Height"]), text(&transcode["VideoCodec"]))
    } else if label.is_some() {
        let stream = single(rows(&item["MediaStreams"]).filter(|row| row["Type"] == "Video"));
        (number(&stream["Height"]), text(&stream["Codec"]))
    } else {
        (None, "")
    };
    let diagnostics = join(&[
        &height.map_or_else(String::new, |height| format!("{height}p")),
        &codec.to_uppercase(),
    ]);
    let mut result = json!({
        "type": match kind { "Audio" => "Music", "TvChannel" | "LiveTvChannel" => "Live TV", _ => kind },
        "title": title, "subtitle": subtitle, "runtime": runtime, "live": live, "method": label, "diagnostics": diagnostics
    });
    if kind == "Audio" {
        result["artist"] = json!(artist);
        result["album"] = json!(album);
    }
    if label.is_none() {
        return result;
    }
    let sources = &item["MediaSources"];
    let source = if let Some(source_id) = play["MediaSourceId"].as_str().filter(|id| !id.is_empty())
    {
        rows(sources)
            .find(|row| row["Id"] == source_id)
            .unwrap_or(&Value::Null)
    } else {
        single(rows(sources))
    };
    let streams = if rows(&item["MediaStreams"]).next().is_some() {
        &item["MediaStreams"]
    } else {
        &source["MediaStreams"]
    };
    let source_bitrate = number(&source["Bitrate"]);
    let output_bitrate = number(&transcode["Bitrate"]);
    let use_output = method == "Transcode" || method == "DirectStream" && output_bitrate.is_some();
    if kind == "Audio" {
        let mut audio = rows(streams).filter(|row| row["Type"] == "Audio");
        let stream = if let Some(index) = play["AudioStreamIndex"].as_i64() {
            audio
                .find(|row| row["Index"] == index)
                .unwrap_or(&Value::Null)
        } else {
            single(audio)
        };
        if method == "Transcode" && transcode["IsAudioDirect"] != true {
            result["bitrate"] = json!(output_bitrate);
            result["audioCodec"] = json!(transcode["AudioCodec"].as_str());
        } else {
            result["bitrate"] = json!(if use_output {
                output_bitrate
            } else {
                number(&stream["BitRate"]).or(source_bitrate)
            });
            result["audioCodec"] = json!(
                stream["Codec"]
                    .as_str()
                    .or_else(|| transcode["AudioCodec"].as_str())
            );
            result["bitDepth"] = json!(number(&stream["BitDepth"]));
            result["sampleRate"] = json!(number(&stream["SampleRate"]));
        }
    } else if use_output || source_bitrate.is_some() {
        result["bitrate"] = json!(if use_output {
            output_bitrate
        } else {
            source_bitrate
        });
    } else {
        let video = single(rows(streams).filter(|row| row["Type"] == "Video"));
        if !video.is_null() {
            result["bitrate"] = json!(number(&video["BitRate"]));
            result["videoBitrateOnly"] = json!(true);
        }
    }
    result
}

struct Observation {
    state: &'static str,
    user: Option<String>,
    media: Option<Value>,
    control: Option<String>,
    pub artwork: Artwork,
    pub album_id: Option<String>,
    sample: (String, String, Option<f64>),
    anchor: Instant,
    position: Option<f64>,
    max_advance: f64,
}

impl Observation {
    fn new(state: &'static str, user: &Value, now: Instant) -> Self {
        Self {
            state,
            user: user.as_str().map(str::to_owned),
            media: None,
            control: None,
            artwork: Vec::new(),
            album_id: None,
            sample: Default::default(),
            anchor: now,
            position: None,
            max_advance: 0.0,
        }
    }
}

pub struct Devices {
    own_id: String,
    pub known: BTreeMap<String, Value>,
    pub selected: Option<String>,
    pub pinned: Option<String>,
    pub names: BTreeMap<String, String>,
    current: HashMap<String, Observation>,
}

impl Devices {
    pub fn new(own_id: &str, saved: &Value) -> Self {
        let pin = &saved["pin"];
        let mut known = BTreeMap::new();
        let pinned = ["id", "name", "client"]
            .iter()
            .all(|key| pin[*key].is_string())
            .then(|| text(&pin["id"]).to_owned());
        if let Some(id) = &pinned {
            known.insert(id.clone(), pin.clone());
        }
        let names = saved["names"]
            .as_object()
            .into_iter()
            .flatten()
            .filter(|(_, name)| !text(name).is_empty())
            .map(|(id, name)| (id.clone(), text(name).to_owned()))
            .collect();
        Self {
            own_id: own_id.to_lowercase(),
            known,
            selected: pinned.clone(),
            pinned,
            names,
            current: HashMap::new(),
        }
    }

    pub fn update(&mut self, sessions: &Value) {
        let now = Instant::now();
        let wall_time = Utc::now().timestamp_millis() as f64 / 1000.0;
        let mut groups = HashMap::<String, Vec<&Value>>::new();
        for session in rows(sessions) {
            let key = text(&session["DeviceId"]).to_lowercase();
            if !key.is_empty() && key != self.own_id {
                groups.entry(key).or_default().push(session);
            }
        }
        let mut observed = HashMap::new();
        for (key, group) in groups {
            let latest = group
                .iter()
                .copied()
                .max_by(|a, b| {
                    date(&a["LastActivityDate"]).total_cmp(&date(&b["LastActivityDate"]))
                })
                .expect("nonempty device group");
            let name = latest["DeviceName"]
                .as_str()
                .filter(|s| !s.trim().is_empty())
                .or_else(|| self.known.get(&key).and_then(|row| row["name"].as_str()))
                .unwrap_or("Unnamed device");
            self.known.insert(
                key.clone(),
                json!({"id": key, "name": name, "client": text(&latest["Client"])}),
            );
            let active: Vec<_> = group
                .into_iter()
                .filter(|row| row["IsActive"] != false)
                .collect();
            let playing: Vec<_> = active
                .iter()
                .copied()
                .filter(|row| {
                    row["NowPlayingItem"]
                        .as_object()
                        .is_some_and(|item| !item.is_empty())
                })
                .collect();
            let recent: Vec<_> = playing
                .iter()
                .copied()
                .filter(|row| {
                    let reported = date(&row["LastPlaybackCheckIn"]);
                    row["PlayState"]["IsPaused"] == true
                        || reported <= 0.0
                        || wall_time - reported <= MAX_REPORT_AGE
                })
                .collect();
            let candidates = if recent.is_empty() { &playing } else { &recent };
            let observation = match candidates.as_slice() {
                [] if active.is_empty() => Observation::new("offline", &Value::Null, now),
                [] => Observation::new("idle", &latest["UserName"], now),
                [session] => {
                    let item = &session["NowPlayingItem"];
                    let play = &session["PlayState"];
                    let state = if recent.is_empty() {
                        "stale"
                    } else if play["IsPaused"] == true {
                        "paused"
                    } else {
                        "playing"
                    };
                    let media = media(item, play, session);
                    let position = seconds(&play["PositionTicks"]);
                    let reported = date(&session["LastPlaybackCheckIn"]);
                    let sample = (
                        text(&session["Id"]).to_owned(),
                        item["Id"]
                            .as_str()
                            .unwrap_or_else(|| text(&media["title"]))
                            .to_owned(),
                        if reported > 0.0 {
                            Some(reported)
                        } else {
                            position
                        },
                    );
                    let (anchor, position) = self
                        .current
                        .get(&key)
                        .filter(|previous| {
                            previous.sample == sample
                                && previous.state == state
                                && previous.position.is_some()
                                && position.is_some()
                        })
                        .map_or((now, position), |previous| {
                            (previous.anchor, previous.position)
                        });
                    let max_advance = if reported > 0.0 {
                        (MAX_REPORT_AGE - (wall_time - reported)
                            + now.duration_since(anchor).as_secs_f64())
                        .clamp(0.0, MAX_REPORT_AGE)
                    } else {
                        MAX_REPORT_AGE
                    };
                    let audio = item["Type"] == "Audio";
                    Observation {
                        state,
                        user: session["UserName"].as_str().map(str::to_owned),
                        media: Some(media),
                        control: (audio
                            && state != "stale"
                            && session["SupportsRemoteControl"] == true)
                            .then(|| id(&session["Id"]))
                            .flatten(),
                        artwork: if audio { artwork(item) } else { Vec::new() },
                        album_id: audio.then(|| id(&item["AlbumId"])).flatten(),
                        sample,
                        anchor,
                        position,
                        max_advance,
                    }
                }
                _ => Observation::new("ambiguous", &Value::Null, now),
            };
            observed.insert(key, observation);
        }
        self.current = observed;
    }

    fn selected(&self) -> Option<&Observation> {
        self.current.get(self.selected.as_ref()?)
    }

    pub fn control(&self) -> Option<&str> {
        self.selected()?.control.as_deref()
    }

    pub fn artwork(&self) -> Option<&Artwork> {
        let refs = &self.selected()?.artwork;
        (!refs.is_empty()).then_some(refs)
    }

    pub fn album_id(&self) -> Option<&str> {
        self.selected()?.album_id.as_deref()
    }

    pub fn snapshot(&self, ready: bool) -> Vec<Value> {
        let mut result = Vec::new();
        for (key, known) in &self.known {
            let observed = ready.then(|| self.current.get(key)).flatten();
            let nickname = self.names.get(key);
            let mut row = json!({
                "id": key, "name": nickname.map_or_else(|| text(&known["name"]), String::as_str),
                "jellyfinName": known["name"], "client": known["client"], "nickname": nickname,
                "state": observed.map_or(if ready { "offline" } else { "unknown" }, |row| row.state),
                "user": observed.and_then(|row| row.user.as_deref())
            });
            if let Some(observed) = observed
                && let Some(media) = &observed.media
            {
                row["title"] = media["title"].clone();
                if self.selected.as_ref() == Some(key) {
                    let mut media = media.clone();
                    let elapsed = if observed.state == "playing" && observed.position.is_some() {
                        observed
                            .anchor
                            .elapsed()
                            .as_secs_f64()
                            .min(observed.max_advance)
                    } else {
                        0.0
                    };
                    media["position"] = json!(observed.position.map(|position| {
                        (position + elapsed).min(media["runtime"].as_f64().unwrap_or(f64::MAX))
                    }));
                    media["advanceFor"] = json!(if observed.state == "playing"
                        && observed.position.is_some()
                    {
                        observed.max_advance - elapsed
                    } else {
                        0.0
                    });
                    row["playback"] = media;
                    row["canControlPlayback"] = json!(observed.control.is_some());
                }
            }
            result.push(row);
        }
        result.sort_by_cached_key(|row| {
            (
                row["state"] == "offline",
                text(&row["name"]).to_lowercase(),
                text(&row["id"]).to_owned(),
            )
        });
        result
    }
}
