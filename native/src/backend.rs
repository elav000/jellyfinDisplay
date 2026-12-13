use std::sync::mpsc::Sender;
use std::time::{Duration, Instant};

use futures_util::{SinkExt, StreamExt};
use image::RgbaImage;
use serde::Deserialize;
use serde_json::{Value, json};
use tokio::sync::{mpsc, watch};
use tokio::time::{sleep, timeout};
use tokio_tungstenite::{
    connect_async, tungstenite::Message, tungstenite::client::IntoClientRequest,
};

#[derive(Default, Deserialize)]
#[serde(default, rename_all = "camelCase")]
pub struct Snapshot {
    pub status: String,
    pub updates_paused: bool,
    pub selected: Option<String>,
    pub pinned: Option<String>,
    pub devices: Vec<Device>,
    pub shared: bool,
    pub demo: bool,
    pub theme: String,
    pub themes: Vec<(String, String)>,
    pub cover_style: CoverStyle,
    pub title_scroll: TitleScroll,
    pub playback_layout: String,
    pub glance: Glance,
    pub services: Vec<Service>,
    pub setup: Setup,
}

impl Snapshot {
    pub fn selected(&self) -> Option<&Device> {
        let id = self.selected.as_ref()?;
        self.devices.iter().find(|device| &device.id == id)
    }

    pub fn playback(&self) -> Option<&Playback> {
        if self.status != "ready" || self.updates_paused {
            return None;
        }
        self.selected()?.playback.as_ref()
    }
}

#[derive(Default, Deserialize)]
#[serde(default, rename_all = "camelCase")]
pub struct Device {
    pub id: String,
    pub name: String,
    pub state: String,
    pub can_control_playback: bool,
    pub client: String,
    pub user: Option<String>,
    pub title: Option<String>,
    pub jellyfin_name: String,
    pub nickname: Option<String>,
    playback: Option<Playback>,
}

#[derive(Default, Deserialize)]
#[serde(default)]
pub struct CoverStyle {
    pub fit: String,
    pub radius: i32,
    pub edge: i32,
}

#[derive(Default, Deserialize)]
#[serde(default, rename_all = "camelCase")]
pub struct TitleScroll {
    pub repeat: String,
    pub speed: i32,
    pub reduce_motion: bool,
}

#[derive(Default, Deserialize)]
#[serde(default)]
pub struct Setup {
    pub state: String,
    pub code: String,
    pub message: String,
}

#[derive(Default, Deserialize)]
#[serde(default)]
pub struct Glance {
    pub clock: String,
    pub unit: String,
    pub location: Option<City>,
    pub observation: Option<Weather>,
    pub status: String,
}

#[derive(Clone, Default, Deserialize, serde::Serialize)]
#[serde(default)]
pub struct City {
    pub label: String,
    pub latitude: f64,
    pub longitude: f64,
}

#[derive(Default, Deserialize)]
#[serde(default)]
pub struct Weather {
    pub temperature: f32,
    pub code: u8,
    pub day: bool,
}

#[derive(Default, Deserialize)]
#[serde(default)]
pub struct Service {
    pub id: String,
    pub name: String,
    pub status: String,
    pub code: Option<u16>,
    pub ms: Option<u32>,
}

#[derive(Default, Deserialize)]
#[serde(default, rename_all = "camelCase")]
pub struct Playback {
    pub title: String,
    pub artist: Option<String>,
    pub subtitle: Option<String>,
    pub album: Option<String>,
    pub album_year: Option<u16>,
    pub artwork_url: Option<String>,
    pub audio_codec: Option<String>,
    pub bit_depth: Option<u32>,
    pub sample_rate: Option<u32>,
    pub diagnostics: Option<String>,
    pub live: bool,
    pub position: Option<f64>,
    pub runtime: Option<f64>,
    pub advance_for: f64,
}

impl Playback {
    pub fn artwork_path(&self) -> Option<&str> {
        self.artwork_url
            .as_deref()
            .filter(|path| path.starts_with("/api/artwork/") || path.starts_with("/static/"))
    }
}

pub enum Update {
    Snapshot(Box<Snapshot>, Instant),
    Artwork(String, RgbaImage),
    CommandFinished(Command, Result<Value, String>),
    Offline,
}

pub struct Command {
    pub endpoint: &'static str,
    pub payload: Value,
}

pub async fn run(
    port: u16,
    updates: Sender<Update>,
    mut commands: mpsc::Receiver<Command>,
    mut viewing: watch::Receiver<Option<&'static str>>,
) -> Result<(), Box<dyn std::error::Error>> {
    let origin = format!("http://127.0.0.1:{port}");
    let ws_url = format!("ws://127.0.0.1:{port}/ws");
    let client = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(4))
        .build()?;
    loop {
        let mut request = ws_url.as_str().into_client_request()?;
        request.headers_mut().insert("Origin", origin.parse()?);
        if let Ok(Ok((mut socket, _))) =
            timeout(Duration::from_secs(4), connect_async(request)).await
        {
            let mut showing = *viewing.borrow_and_update();
            if socket.send(view_message(showing)).await.is_ok() {
                let mut last_artwork = None::<(String, Instant, bool)>;
                let mut requests = tokio::task::JoinSet::new();
                let mut artwork_task = tokio::task::JoinSet::<(String, Option<RgbaImage>)>::new();
                loop {
                    tokio::select! {
                        changed = viewing.changed() => {
                            if changed.is_err() { return Ok(()) }
                            showing = *viewing.borrow_and_update();
                            if socket.send(view_message(showing)).await.is_err() { break }
                            if showing != Some("jellyfin") {
                                artwork_task.abort_all();
                                if last_artwork.as_ref().is_some_and(|(_, _, loaded)| !loaded) {
                                    last_artwork = None;
                                }
                            }
                        }
                        command = commands.recv(), if requests.is_empty() => {
                            let Some(command) = command else { return Ok(()) };
                            let client = client.clone();
                            let origin = origin.clone();
                            requests.spawn(async move {
                                let result = send_command(&client, &origin, &command).await;
                                (command, result)
                            });
                        }
                        Some(Ok((command, result))) = requests.join_next(), if !requests.is_empty() => {
                            if updates.send(Update::CommandFinished(command, result)).is_err() { return Ok(()) }
                        }
                        Some(Ok((path, image))) = artwork_task.join_next(), if !artwork_task.is_empty() => {
                            last_artwork = Some((path.clone(), Instant::now(), image.is_some()));
                            if let Some(image) = image {
                                let _ = updates.send(Update::Artwork(path, image));
                            }
                        }
                        frame = socket.next() => {
                            match frame {
                                Some(Ok(Message::Text(raw))) => {
                                    let Ok(snapshot) = serde_json::from_str::<Snapshot>(&raw) else { continue };
                                    let artwork = snapshot.playback().and_then(Playback::artwork_path).map(str::to_owned);
                                    if updates.send(Update::Snapshot(Box::new(snapshot), Instant::now())).is_err() { return Ok(()) }
                                    let Some(path) = artwork else { artwork_task.abort_all(); last_artwork = None; continue };
                                    let needs_artwork = last_artwork.as_ref().is_none_or(|(old, at, loaded)| {
                                        old != &path || (!loaded && at.elapsed() >= Duration::from_secs(12))
                                    });
                                    if showing == Some("jellyfin") && needs_artwork {
                                        artwork_task.abort_all();
                                        last_artwork = Some((path.clone(), Instant::now(), false));
                                        let client = client.clone();
                                        let origin = origin.clone();
                                        artwork_task.spawn(async move {
                                            let image = fetch_artwork(&client, &origin, &path).await;
                                            (path, image)
                                        });
                                    }
                                }
                                Some(Ok(Message::Ping(_))) => {
                                    if socket.flush().await.is_err() { break }
                                }
                                Some(Ok(Message::Close(_))) | Some(Err(_)) | None => break,
                                _ => {}
                            }
                        }
                    }
                }
            }
        }
        if updates.send(Update::Offline).is_err() {
            return Ok(());
        }
        sleep(Duration::from_millis(1500)).await;
        while let Ok(command) = commands.try_recv() {
            let _ = updates.send(Update::CommandFinished(
                command,
                Err("PeekBead is reconnecting.".into()),
            ));
        }
    }
}

fn view_message(screen: Option<&str>) -> Message {
    Message::text(json!({"screen": screen}).to_string())
}

async fn fetch_artwork(client: &reqwest::Client, origin: &str, path: &str) -> Option<RgbaImage> {
    let response = client.get(format!("{origin}{path}")).send().await.ok()?;
    let bytes = response.error_for_status().ok()?.bytes().await.ok()?;
    Some(image::load_from_memory(&bytes).ok()?.into_rgba8())
}

async fn send_command(
    client: &reqwest::Client,
    origin: &str,
    command: &Command,
) -> Result<Value, String> {
    let response = client
        .post(format!("{origin}/api/{}", command.endpoint))
        .header("Origin", origin)
        .json(&command.payload)
        .send()
        .await
        .map_err(|_| "Could not reach PeekBead.")?;
    let success = response.status().is_success();
    let result = response.json::<Value>().await.unwrap_or_default();
    if success {
        return Ok(result);
    }
    Err(result["error"]
        .as_str()
        .unwrap_or("Could not send the command.")
        .to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc as sync;
    use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
    use tokio::net::TcpListener;

    #[tokio::test]
    async fn follows_the_selected_device_and_sends_playback_commands() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = tokio::spawn(async move {
            let (stream, _) = listener.accept().await.unwrap();
            let mut socket = tokio_tungstenite::accept_async(stream).await.unwrap();
            let view = socket.next().await.unwrap().unwrap();
            assert_eq!(view.to_text().unwrap(), r#"{"screen":"jellyfin"}"#);
            socket
                .send(Message::text(
                    r#"{
                "status":"ready", "selected":"desk", "devices":[{
                    "id":"desk", "name":"Desk", "canControlPlayback":true,
                    "playback":{"title":"A Quiet Orbit", "runtime":480}
                }]
            }"#,
                ))
                .await
                .unwrap();

            for expected in ["PreviousTrack", "PlayPause", "NextTrack"] {
                let (stream, _) = listener.accept().await.unwrap();
                let mut stream = BufReader::new(stream);
                let mut line = String::new();
                stream.read_line(&mut line).await.unwrap();
                assert_eq!(line, "POST /api/playback HTTP/1.1\r\n");
                let mut content_length = 0;
                let mut origin = String::new();
                loop {
                    line.clear();
                    assert!(stream.read_line(&mut line).await.unwrap() > 0);
                    if line == "\r\n" {
                        break;
                    }
                    if let Some((header, value)) = line.split_once(':') {
                        if header.eq_ignore_ascii_case("origin") {
                            origin = value.trim().to_owned();
                        }
                        if header.eq_ignore_ascii_case("content-length") {
                            content_length = value.trim().parse().unwrap();
                        }
                    }
                }
                assert_eq!(origin, format!("http://127.0.0.1:{port}"));
                let mut body = vec![0; content_length];
                stream.read_exact(&mut body).await.unwrap();
                let command: serde_json::Value = serde_json::from_slice(&body).unwrap();
                assert_eq!(
                    command,
                    serde_json::json!({"id":"desk", "command":expected})
                );
                stream
                    .get_mut()
                    .write_all(b"HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n")
                    .await
                    .unwrap();
            }

            let hidden = socket.next().await.unwrap().unwrap();
            assert_eq!(hidden.to_text().unwrap(), r#"{"screen":null}"#);
        });
        let (updates, received) = sync::channel();
        let (commands, pending) = mpsc::channel(1);
        let (view, visibility) = watch::channel(Some("jellyfin"));
        let client =
            tokio::spawn(async move { run(port, updates, pending, visibility).await.unwrap() });
        let next = || async {
            loop {
                if let Ok(update) = received.try_recv() {
                    return update;
                }
                sleep(Duration::from_millis(5)).await;
            }
        };

        timeout(Duration::from_secs(5), async {
            let Update::Snapshot(snapshot, _) = next().await else { panic!("expected playback") };
            assert_eq!(snapshot.playback().unwrap().title, "A Quiet Orbit");
            for name in ["PreviousTrack", "PlayPause", "NextTrack"] {
                commands.send(Command {endpoint: "playback", payload: json!({"id": snapshot.selected().unwrap().id, "command": name})}).await.unwrap();
                assert!(matches!(next().await, Update::CommandFinished(command, Ok(_)) if command.payload["id"] == "desk"));
            }
            view.send(None).unwrap();
            server.await.unwrap();
        }).await.unwrap();
        client.abort();
    }
}
