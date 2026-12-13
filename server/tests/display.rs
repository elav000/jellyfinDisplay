use std::{
    path::Path,
    sync::{
        Arc,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    time::{Duration, Instant},
};

use axum::{
    Json, Router,
    extract::State,
    http::{HeaderMap, StatusCode},
    routing::{get, post},
};
use futures_util::{SinkExt, StreamExt};
use serde_json::{Value, json};
use tokio::{
    net::{TcpListener, TcpStream},
    sync::Notify,
    task::JoinHandle,
    time::timeout,
};
use tokio_tungstenite::{
    MaybeTlsStream, WebSocketStream, connect_async,
    tungstenite::{Message, client::IntoClientRequest},
};

type Socket = WebSocketStream<MaybeTlsStream<TcpStream>>;

async fn listener() -> TcpListener {
    TcpListener::bind("127.0.0.1:0").await.unwrap()
}

async fn kiosk(directory: &Path, demo: bool) -> (String, JoinHandle<()>) {
    let listener = listener().await;
    let base = format!("http://{}", listener.local_addr().unwrap());
    let directory = directory.to_owned();
    let task =
        tokio::spawn(async move { peekbead::serve(listener, directory, demo).await.unwrap() });
    (base, task)
}

async fn websocket(origin: &str) -> Socket {
    let url = format!("ws://{}/ws", &origin[7..]);
    let mut request = url.into_client_request().unwrap();
    request
        .headers_mut()
        .insert("origin", origin.parse().unwrap());
    connect_async(request).await.unwrap().0
}

async fn view(socket: &mut Socket, screen: Value) {
    socket
        .send(Message::text(json!({"screen": screen}).to_string()))
        .await
        .unwrap();
}

async fn snapshot(
    socket: &mut Socket,
    within: Duration,
    matched: impl Fn(&Value) -> bool,
) -> Value {
    timeout(within, async {
        loop {
            let frame = socket.next().await.unwrap().unwrap();
            if let Ok(text) = frame.to_text()
                && let Ok(value) = serde_json::from_str(text)
                && matched(&value)
            {
                return value;
            }
        }
    })
    .await
    .expect("snapshot deadline")
}

async fn command(origin: &str, endpoint: &str, body: Value) -> reqwest::Response {
    reqwest::Client::new()
        .post(format!("{origin}/api/{endpoint}"))
        .header("origin", origin)
        .json(&body)
        .send()
        .await
        .unwrap()
}

#[tokio::test]
async fn demo_preserves_the_browser_and_native_contract() {
    let temp = tempfile::tempdir().unwrap();
    let (base, task) = kiosk(temp.path(), true).await;
    let client = reqwest::Client::new();
    let blocked = client
        .post(format!("{base}/api/theme"))
        .header("origin", "http://example.test")
        .json(&json!({"theme": "tokyo"}))
        .send()
        .await
        .unwrap();
    assert_eq!(blocked.status(), 403);
    let blocked = client
        .get(format!("{base}/health"))
        .header("host", "example.test")
        .send()
        .await
        .unwrap();
    assert_eq!(blocked.status(), 400);

    let page = client.get(&base).send().await.unwrap();
    assert!(
        page.headers()["content-security-policy"]
            .to_str()
            .unwrap()
            .contains("frame-ancestors 'none'")
    );
    assert!(page.text().await.unwrap().contains("display.js"));
    for file in [
        "display.css",
        "display.js",
        "jellyfin-screen.js",
        "services-screen.js",
        "ui.js",
        "demo-cover.webp",
    ] {
        assert!(
            client
                .get(format!("{base}/static/{file}"))
                .send()
                .await
                .unwrap()
                .status()
                .is_success()
        );
    }
    let mut socket = websocket(&base).await;
    view(&mut socket, json!("jellyfin")).await;
    let initial = snapshot(&mut socket, Duration::from_secs(1), |state| {
        state["status"] == "ready"
    })
    .await;
    assert_eq!(initial["devices"].as_array().unwrap().len(), 5);
    assert_eq!(initial["services"].as_array().unwrap().len(), 3);
    for (endpoint, payload) in [
        ("theme", json!({"theme": "tokyo"})),
        (
            "cover-style",
            json!({"fit": "contain", "radius": 18, "edge": 4}),
        ),
        (
            "title-scroll",
            json!({"repeat": "twice", "speed": 62, "reduceMotion": true}),
        ),
        ("playback-layout", json!({"layout": "large-cover"})),
        (
            "clock-weather",
            json!({"clock": "24-hour", "unit": "C", "location": null}),
        ),
        ("selection", json!({"action": "select", "id": "demo-audio"})),
        (
            "selection",
            json!({"action": "rename", "id": "demo-audio", "name": "Demo speakers"}),
        ),
        ("selection", json!({"action": "pin", "id": "demo-audio"})),
    ] {
        assert_eq!(
            command(&base, endpoint, payload).await.status(),
            200,
            "{endpoint}"
        );
    }
    let state = snapshot(&mut socket, Duration::from_secs(1), |state| {
        state["pinned"] == "demo-audio"
    })
    .await;
    assert_eq!(state["theme"], "tokyo");
    assert_eq!(state["coverStyle"]["edge"], 4);
    assert_eq!(state["titleScroll"]["repeat"], "twice");
    assert_eq!(state["titleScroll"]["reduceMotion"], true);
    assert_eq!(state["playbackLayout"], "large-cover");
    assert_eq!(state["glance"]["clock"], "24-hour");
    let row = state["devices"]
        .as_array()
        .unwrap()
        .iter()
        .find(|r| r["id"] == "demo-audio")
        .unwrap();
    assert_eq!(row["name"], "Demo speakers");
    assert_eq!(row["playback"]["artworkUrl"], "/static/demo-cover.webp");
    assert_eq!(row["playback"]["audioCodec"], "flac");
    assert_eq!(
        command(
            &base,
            "selection",
            json!({"action": "select", "id": "demo-tv"})
        )
        .await
        .status(),
        400
    );
    assert_eq!(
        command(&base, "jellyfin-updates", json!({"paused": true}))
            .await
            .status(),
        200
    );
    socket.close(None).await.unwrap();
    task.abort();

    let (base, task) = kiosk(temp.path(), true).await;
    let mut socket = websocket(&base).await;
    let state = snapshot(&mut socket, Duration::from_secs(1), |_| true).await;
    assert_eq!(state["theme"], "tokyo");
    assert_eq!(state["pinned"], "demo-audio");
    assert_eq!(state["updatesPaused"], true);
    task.abort();
}

#[derive(Default)]
struct Jellyfin {
    polls: AtomicUsize,
    after_command: AtomicUsize,
    command: AtomicBool,
    changed: Notify,
    hang: AtomicBool,
}

async fn sessions(State(fake): State<Arc<Jellyfin>>, headers: HeaderMap) -> Json<Value> {
    assert!(
        headers["authorization"]
            .to_str()
            .unwrap()
            .contains("Token=\"local-token\"")
    );
    let after_command = fake
        .command
        .load(Ordering::Relaxed)
        .then(|| fake.after_command.fetch_add(1, Ordering::Relaxed));
    fake.polls.fetch_add(1, Ordering::Relaxed);
    fake.changed.notify_one();
    if fake.hang.load(Ordering::Relaxed) {
        std::future::pending::<()>().await;
    }
    Json(json!([
        123,
        {"DeviceId": 42, "NowPlayingItem": []},
        {"Id": "11111111111111111111111111111111", "DeviceId": "desk", "DeviceName": "Desk Speakers", "UserId": "listener",
         "SupportsRemoteControl": true, "NowPlayingItem": {"Type": "Audio", "Name": "A Quiet Orbit", "Id": "33333333333333333333333333333333",
             "AlbumId": "22222222222222222222222222222222", "AlbumPrimaryImageTag": "cover", "RunTimeTicks": 2400000000i64},
         "PlayState": {"IsPaused": after_command.is_some_and(|count| count >= 1), "PositionTicks": 1000000000i64}},
        {"Id": "44444444444444444444444444444444", "DeviceId": "private", "UserId": "another-user"}
    ]))
}

#[tokio::test]
async fn live_polling_is_viewer_scoped_and_command_refresh_reaches_both_viewers() {
    let temp = tempfile::tempdir().unwrap();
    let upstream = listener().await;
    let url = format!("http://{}/jellyfin", upstream.local_addr().unwrap());
    let fake = Arc::new(Jellyfin::default());
    let server = Router::new()
        .route("/jellyfin/Sessions", get(sessions))
        .route(
            "/jellyfin/Sessions/11111111111111111111111111111111/Playing/PlayPause",
            post(|State(fake): State<Arc<Jellyfin>>| async move {
                fake.command.store(true, Ordering::Relaxed);
                StatusCode::NO_CONTENT
            }),
        )
        .route(
            "/jellyfin/Items/22222222222222222222222222222222",
            get(|| async { Json(json!({"ProductionYear": 2008})) }),
        )
        .route(
            "/jellyfin/Items/22222222222222222222222222222222/Images/Primary",
            get(|| async { ([("content-type", "image/webp")], [1u8, 2, 3]) }),
        )
        .with_state(fake.clone());
    let upstream = tokio::spawn(async move { axum::serve(upstream, server).await.unwrap() });
    std::fs::write(
        temp.path().join("connection.json"),
        json!({
            "url": url, "device_id": "peekbead", "token": "local-token", "user_id": "listener"
        })
        .to_string(),
    )
    .unwrap();
    let (base, task) = kiosk(temp.path(), false).await;
    let mut a = websocket(&base).await;
    let mut b = websocket(&base).await;
    let initial = snapshot(&mut a, Duration::from_secs(1), |_| true).await;
    assert_eq!(initial["status"], "connecting");
    view(&mut a, json!("services")).await;
    assert!(
        timeout(Duration::from_millis(80), fake.changed.notified())
            .await
            .is_err()
    );
    view(&mut a, json!("jellyfin")).await;
    let ready = snapshot(&mut a, Duration::from_secs(1), |state| {
        state["status"] == "ready"
    })
    .await;
    assert_eq!(ready["devices"].as_array().unwrap().len(), 1);
    view(&mut b, json!("jellyfin")).await;
    assert_eq!(
        command(
            &base,
            "selection",
            json!({"action": "select", "id": "desk"})
        )
        .await
        .status(),
        200
    );
    let selected = snapshot(&mut b, Duration::from_secs(1), |state| {
        state["devices"][0]["playback"]["albumYear"] == 2008
    })
    .await;
    let artwork = selected["devices"][0]["playback"]["artworkUrl"]
        .as_str()
        .unwrap();
    let response = reqwest::get(format!("{base}{artwork}")).await.unwrap();
    assert_eq!(response.headers()["content-type"], "image/webp");
    assert_eq!(response.bytes().await.unwrap().as_ref(), &[1, 2, 3]);
    assert_eq!(
        command(
            &base,
            "playback",
            json!({"command": "PlayPause", "id": "private"})
        )
        .await
        .status(),
        409
    );

    let start = Instant::now();
    assert_eq!(
        command(
            &base,
            "playback",
            json!({"command": "PlayPause", "id": "desk"})
        )
        .await
        .status(),
        200
    );
    let matches_pause = |state: &Value| state["devices"][0]["state"] == "paused";
    tokio::join!(
        snapshot(&mut a, Duration::from_secs(2), matches_pause),
        snapshot(&mut b, Duration::from_secs(2), matches_pause)
    );
    assert!(start.elapsed() < Duration::from_secs(2));
    assert_eq!(fake.after_command.load(Ordering::Relaxed), 2);
    view(&mut a, json!("services")).await;
    b.close(None).await.unwrap();
    snapshot(&mut a, Duration::from_secs(1), |state| {
        state["status"] == "connecting"
    })
    .await;
    assert_eq!(
        reqwest::get(format!("{base}{artwork}"))
            .await
            .unwrap()
            .status(),
        404
    );

    fake.hang.store(true, Ordering::Relaxed);
    let before = fake.polls.load(Ordering::Relaxed);
    view(&mut a, json!("jellyfin")).await;
    timeout(Duration::from_secs(1), async {
        while fake.polls.load(Ordering::Relaxed) == before {
            fake.changed.notified().await;
        }
    })
    .await
    .unwrap();
    assert_eq!(
        command(&base, "jellyfin-updates", json!({"paused": true}))
            .await
            .status(),
        200
    );
    fake.hang.store(false, Ordering::Relaxed);
    assert_eq!(
        command(&base, "jellyfin-updates", json!({"paused": false}))
            .await
            .status(),
        200
    );
    snapshot(&mut a, Duration::from_secs(1), |state| {
        state["status"] == "ready"
    })
    .await;
    upstream.abort();
    task.abort();
}

#[tokio::test]
async fn quick_connect_approves_admin_opt_in_and_persists_the_connection() {
    let temp = tempfile::tempdir().unwrap();
    let upstream = listener().await;
    let url = format!("http://{}", upstream.local_addr().unwrap());
    let server = Router::new()
        .route("/QuickConnect/Initiate", post(|| async { Json(json!({"Secret": "mock-secret", "Code": "123456"})) }))
        .route("/QuickConnect/Connect", get(|| async { Json(json!({"Authenticated": true})) }))
        .route("/Users/AuthenticateWithQuickConnect", post(|Json(payload): Json<Value>| async move {
            assert_eq!(payload["Secret"], "mock-secret");
            Json(json!({"AccessToken": "sample-token", "User": {"Id": "demo", "Policy": {"IsAdministrator": true}}}))
        }));
    let upstream = tokio::spawn(async move { axum::serve(upstream, server).await.unwrap() });
    let (base, task) = kiosk(temp.path(), false).await;
    let mut socket = websocket(&base).await;

    for allow_admin in [false, true] {
        assert_eq!(
            command(
                &base,
                "setup",
                json!({"action": "start", "url": url, "allowAdmin": allow_admin})
            )
            .await
            .status(),
            200
        );
        snapshot(&mut socket, Duration::from_secs(1), |state| {
            state["setup"]["code"] == "123456"
        })
        .await;
        snapshot(&mut socket, Duration::from_secs(5), |state| {
            state["setup"]["state"] == if allow_admin { "done" } else { "error" }
        })
        .await;
        assert_eq!(temp.path().join("connection.json").exists(), allow_admin);
    }
    let contents = std::fs::read_to_string(temp.path().join("connection.json")).unwrap();
    assert_eq!(
        serde_json::from_str::<Value>(&contents).unwrap()["token"],
        "sample-token"
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        assert_eq!(
            std::fs::metadata(temp.path().join("connection.json"))
                .unwrap()
                .permissions()
                .mode()
                & 0o777,
            0o600
        );
    }
    upstream.abort();
    task.abort();
}

#[tokio::test]
async fn services_updates_are_independent_of_playback_viewers() {
    let temp = tempfile::tempdir().unwrap();
    let upstream = listener().await;
    let url = format!("http://{}/ready", upstream.local_addr().unwrap());
    let health_checks = Arc::new(AtomicUsize::new(0));
    let count = health_checks.clone();
    let health = Router::new().route(
        "/ready",
        get(move || {
            count.fetch_add(1, Ordering::Relaxed);
            async { StatusCode::UNAUTHORIZED }
        }),
    );
    let upstream = tokio::spawn(async move { axum::serve(upstream, health).await.unwrap() });
    let (base, task) = kiosk(temp.path(), false).await;
    let mut socket = websocket(&base).await;
    view(&mut socket, json!("services")).await;
    assert_eq!(
        command(
            &base,
            "services",
            json!({"action": "add", "name": "Home NAS", "url": url})
        )
        .await
        .status(),
        200
    );
    let state = snapshot(&mut socket, Duration::from_secs(1), |state| {
        state["services"][0]["status"] == "protected"
    })
    .await;
    assert_eq!(state["services"][0]["name"], "Home NAS");
    assert_eq!(state["services"][0]["code"], 401);
    assert_eq!(state["status"], "unconfigured");
    assert_eq!(health_checks.load(Ordering::Relaxed), 1);
    assert_eq!(command(&base, "clock-weather", json!({
        "clock": "analog", "unit": "F", "location": {"label": "Invalid", "latitude": 95, "longitude": 0}
    })).await.status(), 400);
    assert_eq!(
        command(
            &base,
            "services",
            json!({"action": "remove", "id": state["services"][0]["id"]})
        )
        .await
        .status(),
        200
    );
    snapshot(&mut socket, Duration::from_secs(1), |state| {
        state["services"] == json!([])
    })
    .await;
    upstream.abort();
    task.abort();
}
