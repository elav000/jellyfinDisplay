use std::{fs, io::Write, path::Path, rc::Rc};

use chrono::{Datelike, Timelike};
use serde_json::{Value, json};
use slint::{ComponentHandle, Model, ModelRc, VecModel};

use crate::{
    CityRow, Colors, Dashboard, DeviceRow, Named, NowPlaying, ServiceRow,
    backend::{City, Command, Snapshot},
};

fn set_rows<T: Clone + PartialEq + 'static>(
    current: ModelRc<T>,
    rows: Vec<T>,
    set: impl FnOnce(ModelRc<T>),
) {
    if !current.iter().eq(rows.iter().cloned()) {
        set(Rc::new(VecModel::from(rows)).into());
    }
}

pub fn sync(window: &NowPlaying, snapshot: &Snapshot) {
    let dashboard = window.global::<Dashboard>();
    dashboard.set_online(!snapshot.status.is_empty());
    dashboard.set_demo(snapshot.demo);
    dashboard.set_shared(snapshot.shared);
    dashboard.set_updates_paused(snapshot.updates_paused);
    dashboard.set_selection(snapshot.selected.as_deref().unwrap_or_default().into());
    dashboard.set_pinned(snapshot.pinned.as_deref().unwrap_or_default().into());
    dashboard.set_player_name(snapshot.selected().map_or("", |d| d.name.as_str()).into());
    dashboard.set_player_nickname(
        snapshot
            .selected()
            .and_then(|d| d.nickname.as_deref())
            .unwrap_or_default()
            .into(),
    );
    dashboard.set_setup_state(snapshot.setup.state.as_str().into());
    dashboard.set_setup_code(snapshot.setup.code.as_str().into());
    let setup_message = if snapshot.setup.state == "done" {
        "Jellyfin is connected."
    } else {
        &snapshot.setup.message
    };
    dashboard.set_setup_message(setup_message.into());
    if !snapshot.theme.is_empty() {
        window
            .global::<Colors>()
            .set_theme(snapshot.theme.as_str().into());
        dashboard.set_cover_radius(snapshot.cover_style.radius);
        dashboard.set_cover_edge(snapshot.cover_style.edge);
        dashboard.set_contain_cover(snapshot.cover_style.fit == "contain");
        dashboard.set_large_cover(snapshot.playback_layout == "large-cover");
        dashboard.set_scroll_repeat(snapshot.title_scroll.repeat.as_str().into());
        dashboard.set_scroll_speed(snapshot.title_scroll.speed.max(20));
        dashboard.set_reduce_motion(snapshot.title_scroll.reduce_motion);
        dashboard.set_clock_mode(snapshot.glance.clock.as_str().into());
        dashboard.set_weather_unit(snapshot.glance.unit.as_str().into());
    }
    dashboard.set_location(
        snapshot
            .glance
            .location
            .as_ref()
            .map(city_row)
            .unwrap_or_default(),
    );
    dashboard.set_weather_status(snapshot.glance.status.as_str().into());

    let weather = snapshot.glance.observation.as_ref();
    if let Some(weather) = weather {
        let (icon, condition) = match weather.code {
            0 if !weather.day => ("☾", "Clear"),
            0 => ("☀", "Clear"),
            1..=3 => ("☁", "Cloudy"),
            45 | 48 => ("≋", "Fog"),
            71..=77 | 85 | 86 => ("❄", "Snow"),
            95..=99 => ("ϟ", "Thunderstorms"),
            _ => ("☂", "Rain"),
        };
        let prefix = if snapshot.glance.status == "stale" {
            "~"
        } else {
            ""
        };
        let temperature = format!("{prefix}{}°{}", weather.temperature, snapshot.glance.unit);
        window.set_weather(format!("{icon} {temperature}").into());
        window.set_weather_label(format!("{condition}, {temperature}").into());
    } else {
        window.set_weather("".into());
        window.set_weather_label("".into());
    }

    let devices = snapshot
        .devices
        .iter()
        .map(|d| {
            let original = if d.nickname.is_some() {
                &d.jellyfin_name
            } else {
                ""
            };
            let summary = [
                original,
                &d.client,
                d.user.as_deref().unwrap_or_default(),
                d.title.as_deref().unwrap_or_default(),
            ]
            .into_iter()
            .filter(|value| !value.is_empty())
            .collect::<Vec<_>>()
            .join(" · ");
            DeviceRow {
                id: d.id.as_str().into(),
                name: d.name.as_str().into(),
                summary: summary.into(),
                state: device_state(&d.state).into(),
                nickname: d.nickname.as_deref().unwrap_or_default().into(),
            }
        })
        .collect();
    set_rows(dashboard.get_devices(), devices, |rows| {
        dashboard.set_devices(rows)
    });

    let services = snapshot
        .services
        .iter()
        .map(|row| {
            let label = match row.status.as_str() {
                "reachable" => "Reachable",
                "protected" => "Sign-in required",
                "error" => "HTTP error",
                "unreachable" => "Unreachable",
                "checking" => "Checking…",
                _ => "Unavailable",
            };
            let detail = match (row.code, row.ms) {
                (Some(code), Some(ms)) => format!("{label} · {code} · {ms} ms"),
                _ => label.to_owned(),
            };
            ServiceRow {
                id: row.id.as_str().into(),
                name: row.name.as_str().into(),
                detail: detail.into(),
                good: row.status == "reachable",
            }
        })
        .collect();
    set_rows(dashboard.get_services(), services, |rows| {
        dashboard.set_services(rows)
    });

    let themes = snapshot
        .themes
        .iter()
        .map(|(id, name)| Named {
            id: id.as_str().into(),
            name: name.as_str().into(),
        })
        .collect();
    set_rows(dashboard.get_themes(), themes, |rows| {
        dashboard.set_themes(rows)
    });
}

fn device_state(value: &str) -> &str {
    match value {
        "playing" => "Playing",
        "paused" => "Paused",
        "stale" => "Last reported",
        "offline" => "Offline",
        "idle" => "Idle",
        "ambiguous" => "Multiple sessions",
        _ => "Unknown",
    }
}

fn city_row(city: &City) -> CityRow {
    CityRow {
        label: city.label.as_str().into(),
        latitude: city.latitude as f32,
        longitude: city.longitude as f32,
    }
}

pub fn navigate(window: &NowPlaying, panel: &str) {
    let dashboard = window.global::<Dashboard>();
    if panel == "cover" && dashboard.get_panel() != "cover" {
        dashboard.set_draft_contain(dashboard.get_contain_cover());
        dashboard.set_draft_radius(dashboard.get_cover_radius());
        dashboard.set_draft_edge(dashboard.get_cover_edge());
    }
    if panel == "glance" && dashboard.get_panel() != "glance" {
        dashboard.set_selected_city(dashboard.get_location());
        dashboard.set_cities(ModelRc::default());
    }
    dashboard.set_notice("".into());
    dashboard.set_panel(panel.into());
}

pub fn saved_screen(directory: &Path) -> &'static str {
    let saved = fs::read_to_string(directory.join("native-screen")).unwrap_or_default();
    screen_name(&saved)
}

pub fn screen_name(value: &str) -> &'static str {
    if value.trim() == "services" {
        "services"
    } else {
        "jellyfin"
    }
}

pub fn save_screen(directory: &Path, screen: &str) -> std::io::Result<()> {
    fs::create_dir_all(directory)?;
    let mut file = tempfile::NamedTempFile::new_in(directory)?;
    writeln!(file, "{screen}")?;
    file.persist(directory.join("native-screen"))?;
    Ok(())
}

pub fn clock(window: &NowPlaying) {
    let now = chrono::Local::now();
    let mode = window.global::<Dashboard>().get_clock_mode();
    let value = now
        .format(if mode == "24-hour" {
            "%H:%M"
        } else {
            "%-I:%M %p"
        })
        .to_string();
    if window.get_clock() != value.as_str() {
        window.set_clock(value.into());
        window.set_minute_hand(now.minute() as f32 * 6.0);
        window.set_hour_hand((now.hour() % 12) as f32 * 30.0 + now.minute() as f32 * 0.5);
    }
    let day = format!("{}, {} {}", now.format("%a"), now.format("%b"), now.day());
    if window.get_date() != day.as_str() {
        window.set_date(day.into());
    }
}

pub fn command(action: &str, a: &str, b: &str, c: &str) -> Option<Command> {
    let (endpoint, payload) = match action {
        "selection" => ("selection", json!({"action": a, "id": b, "name": c})),
        "layout" => ("playback-layout", json!({"layout": a})),
        "cover" => (
            "cover-style",
            json!({"fit": a, "radius": b.parse::<i32>().ok()?, "edge": c.parse::<i32>().ok()?}),
        ),
        "scroll" => (
            "title-scroll",
            json!({"repeat": a, "speed": b.parse::<i32>().ok()?, "reduceMotion": c == "true"}),
        ),
        "theme" => ("theme", json!({"theme": a})),
        "updates" => ("jellyfin-updates", json!({"paused": a == "true"})),
        "setup" if a == "reset" && b.is_empty() => ("setup", json!({"action": "reset"})),
        "setup" => (
            "setup",
            json!({"action": "start", "url": a, "shared": b == "true", "allowAdmin": c == "true"}),
        ),
        "services" if a == "add" => ("services", json!({"action": a, "name": b, "url": c})),
        "services" => ("services", json!({"action": a, "id": b})),
        "search" => ("weather-search", json!({"query": a})),
        _ => return None,
    };
    Some(Command { endpoint, payload })
}

pub fn glance(clock: &str, unit: &str, city: CityRow) -> Command {
    let location = if city.label.is_empty() {
        Value::Null
    } else {
        json!({"label": city.label.as_str(), "latitude": city.latitude, "longitude": city.longitude})
    };
    Command {
        endpoint: "clock-weather",
        payload: json!({"clock": clock, "unit": unit, "location": location}),
    }
}

pub fn command_finished(window: &NowPlaying, command: Command, result: Result<Value, String>) {
    if command.endpoint == "playback" {
        window.set_busy(false);
        if command.payload["id"].as_str() == Some(window.get_device_id().as_str()) {
            window.set_error(result.err().unwrap_or_default().into());
        }
        return;
    }

    let dashboard = window.global::<Dashboard>();
    dashboard.set_sending(false);
    if dashboard.get_panel().is_empty() {
        return;
    }
    match result {
        Ok(result) if command.endpoint == "weather-search" && dashboard.get_panel() == "glance" => {
            let cities: Vec<City> =
                serde_json::from_value(result["locations"].clone()).unwrap_or_default();
            let rows: Vec<_> = cities.iter().map(city_row).collect();
            dashboard.set_notice(
                if rows.is_empty() {
                    "No cities found."
                } else {
                    ""
                }
                .into(),
            );
            dashboard.set_cities(Rc::new(VecModel::from(rows)).into());
        }
        Ok(_) => match (command.endpoint, dashboard.get_panel().as_str()) {
            ("selection", "rename") => navigate(window, "devices"),
            ("cover-style" | "title-scroll" | "clock-weather", "cover" | "scroll" | "glance") => {
                navigate(window, "settings")
            }
            _ => {}
        },
        Err(error) => dashboard.set_notice(error.into()),
    }
}
