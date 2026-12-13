use std::{
    fs,
    io::{self, Write},
    path::{Path, PathBuf},
};

use reqwest::Url;
use serde::Serialize;
use serde_json::Value;

pub fn data_dir() -> PathBuf {
    let home = std::env::home_dir().unwrap_or_else(|| PathBuf::from("."));
    if let Some(value) = std::env::var_os("PEEKBEAD_HOME").filter(|v| !v.is_empty()) {
        let path = PathBuf::from(value);
        return path
            .strip_prefix("~")
            .map_or(path.clone(), |suffix| home.join(suffix));
    }
    std::env::var_os("XDG_CONFIG_HOME")
        .filter(|v| !v.is_empty())
        .map_or_else(|| home.join(".config"), PathBuf::from)
        .join("peekbead")
}

pub fn load(path: &Path) -> Value {
    fs::read(path)
        .ok()
        .and_then(|data| serde_json::from_slice(&data).ok())
        .filter(Value::is_object)
        .unwrap_or_default()
}

pub fn save(path: &Path, data: impl Serialize) -> io::Result<()> {
    let directory = path.parent().ok_or(io::ErrorKind::InvalidInput)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(directory)?;
    }
    #[cfg(not(unix))]
    fs::create_dir_all(directory)?;
    let mut file = tempfile::NamedTempFile::new_in(directory)?;
    serde_json::to_writer(&mut file, &data)?;
    file.write_all(b"\n")?;
    file.as_file().sync_all()?;
    file.persist(path)?;
    Ok(())
}

pub fn http_url(value: &Value) -> Result<Url, &'static str> {
    let error =
        "Enter a valid HTTP(S) address without credentials, query parameters or a fragment.";
    let url = Url::parse(value.as_str().unwrap_or_default().trim()).map_err(|_| error)?;
    if !matches!(url.scheme(), "http" | "https")
        || url.host().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return Err(error);
    }
    Ok(url)
}

pub fn text(value: &Value) -> &str {
    value
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_default()
}

pub fn rows(value: &Value) -> impl Iterator<Item = &Value> {
    value
        .as_array()
        .into_iter()
        .flatten()
        .filter(|row| row.is_object())
}
