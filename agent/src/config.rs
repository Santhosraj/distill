//! Where the factory is and which key to use.
//!
//! Resolution order, first non-empty wins:
//! command-line flag > Claude Code plugin option (CLAUDE_PLUGIN_OPTION_*) >
//! DISTILL_* environment variable > `distill-agent login` file > default URL.

use serde::{Deserialize, Serialize};
use std::env;
use std::fs;
use std::path::PathBuf;

pub const DEFAULT_URL: &str = "http://127.0.0.1:8780";

#[derive(Debug, Clone)]
pub struct Settings {
    pub url: String,
    pub key: Option<String>,
    pub key_from: &'static str,
}

#[derive(Serialize, Deserialize, Default)]
struct Saved {
    url: Option<String>,
    key: Option<String>,
}

pub fn home() -> PathBuf {
    env::var_os("USERPROFILE")
        .filter(|v| !v.is_empty())
        .or_else(|| env::var_os("HOME"))
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
}

pub fn config_path() -> PathBuf {
    home().join(".distill").join("agent.json")
}

/// A setting from the plugin's options or the environment (empty counts as unset).
pub fn setting(name: &str) -> Option<String> {
    [format!("CLAUDE_PLUGIN_OPTION_{name}"), format!("DISTILL_{name}")]
        .iter()
        .find_map(|var| env::var(var).ok().filter(|v| !v.trim().is_empty()))
}

fn saved() -> Saved {
    fs::read_to_string(config_path())
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

pub fn resolve(url_flag: Option<String>, key_flag: Option<String>) -> Settings {
    let file = saved();
    let url = url_flag
        .filter(|v| !v.is_empty())
        .or_else(|| setting("URL"))
        .or(file.url)
        .unwrap_or_else(|| DEFAULT_URL.to_string());
    let (key, key_from) = if let Some(k) = key_flag.filter(|v| !v.is_empty()) {
        (Some(k), "--key")
    } else if let Some(k) = setting("KEY") {
        (Some(k), "environment")
    } else if let Some(k) = file.key {
        (Some(k), "login")
    } else {
        (None, "none")
    };
    Settings { url: url.trim_end_matches('/').to_string(), key, key_from }
}

pub fn save(url: &str, key: &str) -> Result<PathBuf, String> {
    let path = config_path();
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    }
    let body = serde_json::to_string_pretty(&Saved {
        url: Some(url.trim_end_matches('/').to_string()),
        key: Some(key.to_string()),
    })
    .map_err(|e| e.to_string())?;
    fs::write(&path, body).map_err(|e| e.to_string())?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&path, fs::Permissions::from_mode(0o600));
    }
    Ok(path)
}

pub fn forget() -> bool {
    fs::remove_file(config_path()).is_ok()
}
