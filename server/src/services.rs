use std::{
    collections::HashMap,
    path::Path,
    time::{Duration, Instant},
};

use reqwest::{Client, StatusCode};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use uuid::Uuid;

use crate::{
    ApiError, App,
    settings::{self, http_url, rows, text},
};

#[derive(Clone, Deserialize, Serialize)]
struct Entry {
    id: String,
    name: String,
    url: String,
}

pub struct Services {
    entries: Vec<Entry>,
    results: HashMap<String, Value>,
    demo: bool,
}

impl Services {
    pub fn new(path: &Path, demo: bool) -> Self {
        let saved = settings::load(path);
        let entries = rows(&saved["services"])
            .filter_map(|row| {
                let mut entry: Entry = serde_json::from_value(row.clone()).ok()?;
                entry.url = http_url(&row["url"]).ok()?.to_string();
                Some(entry)
            })
            .collect();
        Self {
            entries,
            results: HashMap::new(),
            demo,
        }
    }

    pub fn snapshot(&self) -> Value {
        if self.demo {
            return json!([
                {"id": "demo-nas", "name": "Home NAS", "status": "reachable", "code": 200, "ms": 32},
                {"id": "demo-photos", "name": "Photos", "status": "reachable", "code": 200, "ms": 54},
                {"id": "demo-backups", "name": "Backup Dashboard", "status": "protected", "code": 401, "ms": 41}
            ]);
        }
        Value::Array(
            self.entries
                .iter()
                .map(|entry| {
                    let mut row = self
                        .results
                        .get(&entry.id)
                        .cloned()
                        .unwrap_or_else(|| json!({"status": "checking"}));
                    row["id"] = json!(entry.id);
                    row["name"] = json!(entry.name);
                    row
                })
                .collect(),
        )
    }

    pub fn change(&mut self, path: &Path, payload: &Value) -> Result<(), ApiError> {
        if self.demo {
            return Err("Run the app in live mode to configure services.".into());
        }
        let mut entries = self.entries.clone();
        match text(&payload["action"]) {
            "add" => {
                let name = text(&payload["name"]).trim();
                if !(1..=60).contains(&name.chars().count()) || !payload["url"].is_string() {
                    return Err("Enter a service name and HTTP(S) address.".into());
                }
                if entries.len() >= 24 {
                    return Err("This display supports up to 24 service checks.".into());
                }
                entries.push(Entry {
                    id: Uuid::new_v4().simple().to_string(),
                    name: name.to_owned(),
                    url: http_url(&payload["url"])?.to_string(),
                });
            }
            "remove" => {
                let id = text(&payload["id"]);
                let Some(index) = entries.iter().position(|entry| entry.id == id) else {
                    return Err("Choose a saved service.".into());
                };
                entries.remove(index);
            }
            _ => return Err("Unknown service action.".into()),
        }
        settings::save(path, json!({"services": entries}))?;
        self.entries = entries;
        self.results
            .retain(|id, _| self.entries.iter().any(|entry| entry.id == *id));
        Ok(())
    }
}

async fn check(client: &Client, url: &str) -> Value {
    let started = Instant::now();
    let Ok(response) = client.get(url).send().await else {
        return json!({"status": "unreachable"});
    };
    let code = response.status();
    let status = match code {
        StatusCode::UNAUTHORIZED | StatusCode::FORBIDDEN => "protected",
        code if code.is_success() || code.is_redirection() => "reachable",
        _ => "error",
    };
    json!({"status": status, "code": code.as_u16(), "ms": started.elapsed().as_millis()})
}

pub async fn poll(app: App) {
    loop {
        let changed = app.services_changed.notified();
        let entries = app.model().services.entries.clone();
        if entries.is_empty() {
            changed.await;
            continue;
        }
        let checks = entries.into_iter().map(|entry| {
            let client = &app.client;
            async move {
                let result = check(client, &entry.url).await;
                (entry.id, result)
            }
        });
        let results = tokio::select! {
            results = futures_util::future::join_all(checks) => results,
            () = changed => continue,
        };
        {
            let mut model = app.model();
            let services = &mut model.services;
            services.results = results
                .into_iter()
                .filter(|(id, _)| services.entries.iter().any(|entry| entry.id == *id))
                .collect();
        }
        app.publish();
        let _ =
            tokio::time::timeout(Duration::from_secs(30), app.services_changed.notified()).await;
    }
}
