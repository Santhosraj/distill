//! Where the factory is and how to prove who you are.
//!
//! Resolution order, first non-empty wins:
//! command-line flag > Claude Code plugin option (CLAUDE_PLUGIN_OPTION_*) >
//! DISTILL_* environment variable > `distill-agent login` file > default URL.
//!
//! A login is either a sign-in (OAuth tokens, refreshed automatically -- the usual case) or
//! a key (for factories that do not use sign-in, and headless machines).

use serde::{Deserialize, Serialize};
use std::env;
use std::fs;
use std::path::PathBuf;

pub const DEFAULT_URL: &str = "http://127.0.0.1:8780";

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct SignIn {
    pub client_id: String,
    pub token_endpoint: String,
    pub access_token: String,
    pub refresh_token: Option<String>,
    pub expires_at: u64,
    pub who: Option<String>,
}

#[derive(Debug, Clone)]
pub struct Settings {
    pub url: String,
    pub key: Option<String>,
    pub key_from: &'static str,
    pub sign_in: Option<SignIn>,
}

#[derive(Serialize, Deserialize, Default)]
struct Saved {
    url: Option<String>,
    key: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    sign_in: Option<SignIn>,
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
        .or(file.url.clone())
        .unwrap_or_else(|| DEFAULT_URL.to_string())
        .trim_end_matches('/')
        .to_string();
    let same_factory = file.url.as_deref().map(|u| u.trim_end_matches('/')) == Some(url.as_str());
    let (key, key_from) = if let Some(k) = key_flag.filter(|v| !v.is_empty()) {
        (Some(k), "--key")
    } else if let Some(k) = setting("KEY") {
        (Some(k), "environment")
    } else if let (true, Some(k)) = (same_factory, file.key) {
        (Some(k), "login")
    } else {
        (None, "none")
    };
    // A saved sign-in is only used for the factory it was made with.
    let sign_in = if key.is_none() && same_factory { file.sign_in } else { None };
    let key_from = if sign_in.is_some() { "sign-in" } else { key_from };
    Settings { url, key, key_from, sign_in }
}

fn write(saved: &Saved) -> Result<PathBuf, String> {
    let path = config_path();
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    }
    fs::write(&path, serde_json::to_string_pretty(saved).map_err(|e| e.to_string())?)
        .map_err(|e| e.to_string())?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&path, fs::Permissions::from_mode(0o600));
    }
    Ok(path)
}

pub fn save_key(url: &str, key: &str) -> Result<PathBuf, String> {
    write(&Saved {
        url: Some(url.trim_end_matches('/').into()),
        key: Some(key.into()),
        sign_in: None,
    })
}

pub fn save_sign_in(url: &str, s: &SignIn) -> Result<PathBuf, String> {
    write(&Saved {
        url: Some(url.trim_end_matches('/').into()),
        key: None,
        sign_in: Some(s.clone()),
    })
}

pub fn forget() -> bool {
    fs::remove_file(config_path()).is_ok()
}
