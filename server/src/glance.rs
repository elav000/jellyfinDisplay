use std::{
    path::Path,
    time::{Duration, Instant},
};

use reqwest::Client;
use serde_json::{Value, json};

use crate::{
    ApiResult, App,
    settings::{self, rows, text},
};

const FORECAST: &str = "https://api.open-meteo.com/v1/forecast";
const GEOCODING: &str = "https://geocoding-api.open-meteo.com/v1/search";
const MODES: &[&str] = &["12-hour", "24-hour", "analog"];
const UNITS: &[&str] = &["F", "C"];

fn location(value: &Value) -> Result<Value, &'static str> {
    if value.is_null() {
        return Ok(Value::Null);
    }
    let label = text(&value["label"]).trim();
    let latitude = value["latitude"]
        .as_f64()
        .filter(|n| (-90.0..=90.0).contains(n));
    let longitude = value["longitude"]
        .as_f64()
        .filter(|n| (-180.0..=180.0).contains(n));
    if let (Some(latitude), Some(longitude)) = (latitude, longitude)
        && (1..=180).contains(&label.chars().count())
    {
        return Ok(json!({"label": label, "latitude": latitude, "longitude": longitude}));
    }
    Err("Choose a city from the search results.")
}

pub struct Glance {
    saved: Value,
    observation: Value,
    last_success: Option<Instant>,
    status: &'static str,
}

impl Glance {
    pub fn new(path: &Path) -> Self {
        let saved = settings::load(path);
        let clock = text(&saved["clock"]);
        let unit = text(&saved["unit"]);
        let location = location(&saved["location"]).unwrap_or_default();
        let status = if location.is_null() {
            "disabled"
        } else {
            "loading"
        };
        Self {
            saved: json!({"clock": if MODES.contains(&clock) { clock } else { "12-hour" },
                "unit": if UNITS.contains(&unit) { unit } else { "F" }, "location": location}),
            observation: Value::Null,
            last_success: None,
            status,
        }
    }

    pub fn snapshot(&self) -> Value {
        let mut value = self.saved.clone();
        value["observation"] = self.observation.clone();
        value["status"] = json!(self.status);
        value
    }

    pub fn change(&mut self, path: &Path, payload: &Value) -> Result<bool, crate::ApiError> {
        let clock = text(&payload["clock"]);
        let unit = text(&payload["unit"]);
        if !MODES.contains(&clock) || !UNITS.contains(&unit) {
            return Err("Choose a clock style and temperature unit.".into());
        }
        let location = location(&payload["location"])?;
        let saved = json!({"clock": clock, "unit": unit, "location": location});
        settings::save(path, &saved)?;
        let refresh =
            self.saved["location"] != saved["location"] || self.saved["unit"] != saved["unit"];
        self.saved = saved;
        if refresh {
            self.observation = Value::Null;
            self.last_success = None;
            self.status = if location.is_null() {
                "disabled"
            } else {
                "loading"
            };
        }
        Ok(refresh)
    }
}

pub async fn search(client: &Client, payload: &Value) -> ApiResult {
    let query = text(&payload["query"]).trim();
    if !(2..=100).contains(&query.chars().count()) {
        return Err("Enter a city or postal code.".into());
    }
    let response: Value = async {
        client
            .get(GEOCODING)
            .query(&[("name", query), ("count", "5"), ("language", "en")])
            .send()
            .await?
            .error_for_status()?
            .json()
            .await
    }
    .await
    .map_err(|_: reqwest::Error| {
        crate::ApiError::upstream("Could not reach the weather search. Try again shortly.")
    })?;
    let locations: Vec<_> = rows(&response["results"]).filter_map(|row| {
        let mut parts = Vec::new();
        for key in ["name", "admin1", "country"] {
            let part = text(&row[key]);
            if !part.is_empty() && !parts.contains(&part) {
                parts.push(part);
            }
        }
        location(&json!({"label": parts.join(", "), "latitude": row["latitude"], "longitude": row["longitude"]})).ok()
    }).collect();
    Ok(json!({"locations": locations}))
}

async fn forecast(client: &Client, location: &Value, unit: &Value) -> Option<Value> {
    let response = client
        .get(FORECAST)
        .query(&[
            ("latitude", location["latitude"].to_string()),
            ("longitude", location["longitude"].to_string()),
            ("current", "temperature_2m,weather_code,is_day".to_owned()),
            (
                "temperature_unit",
                if unit == "F" { "fahrenheit" } else { "celsius" }.to_owned(),
            ),
        ])
        .send()
        .await
        .ok()?
        .error_for_status()
        .ok()?;
    let data: Value = response.json().await.ok()?;
    let value = &data["current"];
    let temperature = value["temperature_2m"].as_f64()?;
    let code = value["weather_code"].as_u64().filter(|code| *code <= 99)?;
    let day = value["is_day"].as_u64().filter(|day| *day <= 1)?;
    Some(json!({"temperature": temperature.round_ties_even(), "code": code, "day": day == 1}))
}

pub async fn poll(app: App) {
    loop {
        let changed = app.weather_changed.notified();
        let (location, unit) = {
            let model = app.model();
            let value = &model.glance.saved;
            (value["location"].clone(), value["unit"].clone())
        };
        if location.is_null() {
            changed.await;
            continue;
        }
        let result = tokio::select! {
            result = forecast(&app.client, &location, &unit) => result,
            () = changed => continue,
        };
        let delay = {
            let mut model = app.model();
            let glance = &mut model.glance;
            if glance.saved["location"] != location || glance.saved["unit"] != unit {
                continue;
            }
            if let Some(result) = result {
                glance.observation = result;
                glance.last_success = Some(Instant::now());
                glance.status = "ready";
                900
            } else {
                if glance
                    .last_success
                    .is_some_and(|time| time.elapsed() >= Duration::from_secs(3600))
                {
                    glance.observation = Value::Null;
                }
                glance.status = if glance.observation.is_null() {
                    "unavailable"
                } else {
                    "stale"
                };
                120
            }
        };
        app.publish();
        let _ =
            tokio::time::timeout(Duration::from_secs(delay), app.weather_changed.notified()).await;
    }
}
