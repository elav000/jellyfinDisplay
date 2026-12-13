use std::{
    path::{Path, PathBuf},
    sync::Arc,
    time::{Duration, Instant},
};

use axum::http::StatusCode;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio::task::AbortHandle;

use crate::{
    ApiError, ApiResult, App,
    jellyfin::{self, Connection},
    playback::{Artwork, Devices},
    settings::{self, text},
};

const POLL_INTERVAL: Duration = Duration::from_secs(4);
const PLAYBACK_CONFIRM_INTERVAL: Duration = Duration::from_millis(400);

pub struct Jellyfin {
    pub connection: Option<Arc<Connection>>,
    pub viewers: usize,
    pub paused: bool,
    status: &'static str,
    setup: Value,
    setup_task: Option<AbortHandle>,
    devices: Devices,
    pin_path: PathBuf,
    album_years: Vec<(String, Option<u64>)>,
    demo: bool,
}

impl Jellyfin {
    pub fn new(directory: &Path, demo: bool) -> Self {
        let connection = if demo {
            None
        } else {
            Connection::load(settings::load(&directory.join("connection.json")))
        };
        let mut display = Self {
            connection: None,
            viewers: 0,
            paused: settings::load(&directory.join("jellyfin-updates.json"))["paused"] == true,
            status: "unconfigured",
            setup: json!({}),
            setup_task: None,
            devices: Devices::new("", &Value::Null),
            pin_path: PathBuf::new(),
            album_years: Vec::new(),
            demo,
        };
        display.configure(directory, connection);
        if demo {
            display.devices.selected = display
                .devices
                .pinned
                .clone()
                .or_else(|| Some("demo-tv".to_owned()));
            display.update_demo(0.0);
        }
        display
    }

    fn configure(&mut self, directory: &Path, connection: Option<Arc<Connection>>) {
        let scope = if let Some(connection) = &connection {
            digest(
                format!("{}\n{}", connection.url, connection.user_id).as_bytes(),
                24,
            )
        } else if self.demo {
            "demo".to_owned()
        } else {
            "none".to_owned()
        };
        self.pin_path = directory.join("devices").join(format!("{scope}.json"));
        self.devices = Devices::new(
            connection
                .as_ref()
                .map_or("", |config| config.device_id.as_str()),
            &settings::load(&self.pin_path),
        );
        self.status = if connection.is_some() {
            "connecting"
        } else {
            "unconfigured"
        };
        self.connection = connection;
        self.album_years.clear();
    }

    fn update_demo(&mut self, elapsed: f64) {
        let mut sessions: Value =
            serde_json::from_str(include_str!("demo-sessions.json")).expect("valid bundled demo");
        if let Some(rows) = sessions.as_array_mut() {
            for row in rows {
                let play = &mut row["PlayState"];
                if play["IsPaused"] != true {
                    play["PositionTicks"] = json!(
                        play["PositionTicks"].as_i64().unwrap_or_default()
                            + (elapsed * 10_000_000.0) as i64
                    );
                }
            }
        }
        self.devices.update(&sessions);
        self.status = "ready";
    }

    fn active(&self) -> Option<&Arc<Connection>> {
        if self.paused || self.viewers == 0 {
            return None;
        }
        self.connection.as_ref()
    }

    fn same_connection(&self, expected: &Arc<Connection>) -> bool {
        self.active()
            .is_some_and(|connection| Arc::ptr_eq(connection, expected))
    }

    fn artwork(&self) -> Option<(String, &Artwork)> {
        if self.status != "ready" {
            return None;
        }
        let connection = self.active()?;
        let refs = self.devices.artwork()?;
        let identity = serde_json::to_vec(&(&connection.device_id, refs)).ok()?;
        Some((digest(&identity, 32), refs))
    }

    pub fn snapshot(&self) -> Value {
        let mut devices = self.devices.snapshot(self.status == "ready");
        if let Some(selected) = self.devices.selected.as_ref()
            && let Some(row) = devices
                .iter_mut()
                .find(|row| row["id"] == selected.as_str())
            && let Some(playback) = row.get_mut("playback")
        {
            if self.demo && selected == "demo-audio" {
                playback["artworkUrl"] = json!("/static/demo-cover.webp");
                playback["albumYear"] = json!(2024);
            } else if let Some((key, _)) = self.artwork() {
                playback["artworkUrl"] = json!(format!("/api/artwork/{key}"));
            }
            if let Some(id) = self.devices.album_id()
                && let Some((_, Some(year))) = self.album_years.iter().find(|(key, _)| key == id)
            {
                playback["albumYear"] = json!(year);
            }
        }
        json!({
            "status": self.status, "setup": self.setup, "shared": self.connection.as_ref().is_some_and(|c| c.shared_sessions),
            "updatesPaused": self.paused, "selected": self.devices.selected, "pinned": self.devices.pinned, "devices": devices
        })
    }

    pub fn set_viewer(&mut self, showing: bool) -> bool {
        let previous = self.viewers != 0;
        if showing {
            self.viewers += 1;
        } else {
            self.viewers -= 1;
        }
        if !self.demo && self.viewers == 0 && self.status == "ready" {
            self.status = "connecting";
        }
        !self.demo && previous != (self.viewers != 0)
    }

    pub fn change_updates(&mut self, directory: &Path, payload: &Value) -> Result<bool, ApiError> {
        let paused = payload["paused"]
            .as_bool()
            .ok_or("Choose whether to pause Jellyfin updates.")?;
        if paused == self.paused {
            return Ok(false);
        }
        settings::save(
            &directory.join("jellyfin-updates.json"),
            json!({"paused": paused}),
        )?;
        self.paused = paused;
        if paused && self.status == "ready" {
            self.status = "connecting";
        }
        Ok(true)
    }

    pub fn select(&mut self, payload: &Value) -> Result<(), ApiError> {
        let devices = &mut self.devices;
        let id = text(&payload["id"]);
        if !devices.known.contains_key(id) {
            return Err("Choose a known device.".into());
        }
        let mut pin = devices.pinned.clone();
        let mut names = devices.names.clone();
        let action = text(&payload["action"]);
        match action {
            "select" if pin.as_deref().is_some_and(|pinned| pinned != id) => {
                return Err("Unpin the current device before switching.".into());
            }
            "select" => {}
            "pin" => pin = Some(id.to_owned()),
            "unpin" if pin.as_deref() == Some(id) => pin = None,
            "unpin" => return Err("This device is no longer pinned.".into()),
            "rename" => {
                let name = payload["name"]
                    .as_str()
                    .map(str::trim)
                    .filter(|name| name.chars().count() <= 60)
                    .ok_or("Enter a device nickname of up to 60 characters.")?;
                names.remove(id);
                if !name.is_empty() {
                    names.insert(id.to_owned(), name.to_owned());
                }
            }
            _ => return Err("Unknown selection action.".into()),
        }
        if action != "select" {
            let record = pin.as_ref().and_then(|id| devices.known.get(id));
            settings::save(&self.pin_path, json!({"pin": record, "names": names}))?;
            devices.pinned = pin;
            devices.names = names;
        }
        if action != "rename" {
            devices.selected = Some(id.to_owned());
        }
        Ok(())
    }
}

fn digest(bytes: &[u8], length: usize) -> String {
    let hash = format!("{:x}", Sha256::digest(bytes));
    hash[..length].to_owned()
}

pub async fn artwork(app: &App, key: &str) -> Option<(Vec<u8>, String)> {
    let mut lifecycle = app.jellyfin_changed.subscribe();
    let (connection, refs) = {
        let model = app.model();
        let (current_key, refs) = model.jellyfin.artwork()?;
        if key != current_key {
            return None;
        }
        (model.jellyfin.active()?.clone(), refs.clone())
    };
    let result = tokio::select! {
        result = tokio::time::timeout(Duration::from_secs(8), connection.artwork(&app.client, &refs)) => result.ok().flatten(),
        _ = lifecycle.changed() => None,
    };
    let model = app.model();
    if model.jellyfin.same_connection(&connection)
        && model
            .jellyfin
            .artwork()
            .is_some_and(|(selected, _)| selected == key)
    {
        return result;
    }
    None
}

pub async fn playback(app: &App, payload: &Value) -> ApiResult {
    let command = text(&payload["command"]);
    if !matches!(command, "PreviousTrack" | "PlayPause" | "NextTrack") {
        return Err("Choose Previous, Play/Pause, or Next.".into());
    }
    let (connection, session) = {
        let model = app.model();
        let jellyfin = &model.jellyfin;
        let unavailable = || {
            ApiError(
                StatusCode::CONFLICT,
                "The displayed player is no longer available for control.",
            )
        };
        if jellyfin.status != "ready"
            || jellyfin.devices.selected.as_deref() != payload["id"].as_str()
        {
            return Err(unavailable());
        }
        (
            jellyfin.active().ok_or_else(unavailable)?.clone(),
            jellyfin
                .devices
                .control()
                .ok_or_else(unavailable)?
                .to_owned(),
        )
    };
    connection
        .playback(&app.client, &session, command)
        .await
        .map_err(|(status, message)| ApiError(status, message))?;
    if app.model().jellyfin.same_connection(&connection) {
        app.playback_refresh.notify_one();
    }
    Ok(json!({"ok": true}))
}

pub fn setup(app: &App, payload: &Value) -> Result<(), ApiError> {
    let mut model = app.model();
    let jellyfin = &mut model.jellyfin;
    if jellyfin.demo {
        return Err("Quick Connect is available when the app runs in live mode.".into());
    }
    match text(&payload["action"]) {
        "start" => {
            let url = settings::http_url(&payload["url"])?;
            if jellyfin
                .setup_task
                .as_ref()
                .is_some_and(|task| !task.is_finished())
            {
                return Err("Cancel the current Quick Connect code before starting again.".into());
            }
            jellyfin.setup = json!({"state": "starting"});
            let shared = payload["shared"] == true;
            let allow_admin = payload["allowAdmin"] == true;
            let app = app.clone();
            jellyfin.setup_task = Some(tokio::spawn(async move {
                let result = tokio::time::timeout(Duration::from_secs(300), jellyfin::quick_connect(&app.client, url, shared, allow_admin, |code| {
                    app.model().jellyfin.setup = json!({"state": "waiting", "code": code});
                    app.publish();
                })).await.unwrap_or(Err("The Quick Connect code expired. Request a new code."));
                let mut model = app.model();
                let jellyfin = &mut model.jellyfin;
                jellyfin.setup = match result {
                    Ok(config) => {
                        if settings::save(&app.directory.join("connection.json"), &config).is_ok() {
                            jellyfin.configure(&app.directory, Some(Arc::new(config)));
                            app.jellyfin_changed.send_modify(|tick| *tick += 1);
                            json!({"state": "done"})
                        } else {
                            json!({"state": "error", "message": "Could not save the Jellyfin connection."})
                        }
                    }
                    Err(message) => json!({"state": "error", "message": message}),
                };
                app.publish();
            }).abort_handle());
        }
        "reset" => {
            if let Some(task) = jellyfin.setup_task.take() {
                task.abort();
            }
            jellyfin.setup = json!({});
        }
        _ => return Err("Unknown setup action.".into()),
    }
    Ok(())
}

pub async fn poll(app: App, demo: bool) {
    let mut changed = app.jellyfin_changed.subscribe();
    let mut refresh_after_command = false;
    let started = Instant::now();
    loop {
        changed.borrow_and_update();
        let (connection, paused) = {
            let model = app.model();
            (model.jellyfin.active().cloned(), model.jellyfin.paused)
        };
        if demo && !paused {
            app.model()
                .jellyfin
                .update_demo(started.elapsed().as_secs_f64());
            app.publish();
        } else if let Some(connection) = connection {
            let result = tokio::select! {
                result = connection.sessions(&app.client) => result,
                _ = changed.changed() => { refresh_after_command = false; continue; },
            };
            {
                let mut model = app.model();
                if changed.has_changed().unwrap_or(true)
                    || !model.jellyfin.same_connection(&connection)
                {
                    continue;
                }
                model.jellyfin.status = result.0;
                if result.0 == "ready" {
                    model.jellyfin.devices.update(&result.1);
                }
            }
            app.publish();
        } else {
            refresh_after_command = false;
            let _ = changed.changed().await;
            continue;
        }

        let interval = if refresh_after_command {
            PLAYBACK_CONFIRM_INTERVAL
        } else {
            POLL_INTERVAL
        };
        refresh_after_command = tokio::select! {
            biased;
            _ = changed.changed() => false,
            () = app.playback_refresh.notified() => true,
            () = tokio::time::sleep(interval) => false,
        };
    }
}

pub async fn poll_album(app: App) {
    let mut updates = app.updated.subscribe();
    let mut changed = app.jellyfin_changed.subscribe();
    loop {
        updates.borrow_and_update();
        changed.borrow_and_update();
        let query = {
            let model = app.model();
            let jellyfin = &model.jellyfin;
            jellyfin
                .active()
                .zip(jellyfin.devices.album_id())
                .filter(|(_, id)| {
                    jellyfin.status == "ready"
                        && !jellyfin.album_years.iter().any(|(cached, _)| cached == id)
                })
                .map(|(config, id)| (config.clone(), id.to_owned()))
        };
        let Some((connection, id)) = query else {
            let _ = updates.changed().await;
            continue;
        };
        let year = tokio::select! {
            year = connection.album_year(&app.client, &id) => year,
            _ = changed.changed() => continue,
        };
        {
            let mut model = app.model();
            if !model.jellyfin.same_connection(&connection) {
                continue;
            }
            let cache = &mut model.jellyfin.album_years;
            if cache.len() >= 64 {
                cache.remove(0);
            }
            cache.push((id, year));
        }
        app.publish();
    }
}
