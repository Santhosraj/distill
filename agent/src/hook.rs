//! Claude Code SessionEnd hook: hand the finished session to the curator.
//!
//! Never fails the session: errors go to stderr and the exit code is always 0. The raw
//! transcript is never served to anyone by the factory, and whatever it yields waits for a
//! reviewer.

use crate::api::Client;
use crate::config::setting;
use serde_json::{json, Value};
use std::fs::File;
use std::io::{self, Read};
use std::path::Path;

const MAX_BYTES: u64 = 3_000_000;

fn norm(p: &str) -> String {
    let s = p.replace('\\', "/");
    let s = s.trim_end_matches('/').to_string();
    if cfg!(windows) {
        s.to_lowercase()
    } else {
        s
    }
}

/// Whether `cwd` is inside one of `dirs` (';'-separated on Windows, ':' elsewhere).
pub fn under(cwd: &str, dirs: &str) -> bool {
    let sep = if cfg!(windows) { ';' } else { ':' };
    let here = norm(cwd) + "/";
    dirs.split(sep)
        .map(str::trim)
        .filter(|d| !d.is_empty())
        .any(|d| here.starts_with(&(norm(d) + "/")))
}

fn off(v: &str) -> bool {
    matches!(v.trim().to_lowercase().as_str(), "0" | "false" | "no" | "off")
}

fn run(client: &Client) -> Result<String, String> {
    if setting("SEND_SESSIONS").is_some_and(|v| off(&v)) {
        return Ok("sending sessions is off".into());
    }
    let mut input = String::new();
    io::stdin().read_to_string(&mut input).map_err(|e| e.to_string())?;
    let event: Value = serde_json::from_str(&input).map_err(|e| format!("bad hook input: {e}"))?;
    let Some(path) = event.get("transcript_path").and_then(Value::as_str) else {
        return Ok("no transcript".into());
    };
    let cwd = event.get("cwd").and_then(Value::as_str).unwrap_or("");
    if let Some(dirs) = setting("TRACE_DIRS") {
        if !under(cwd, &dirs) {
            return Ok("session outside the configured folders".into());
        }
    }
    let p = Path::new(path);
    let mut bytes = Vec::new();
    File::open(p)
        .and_then(|f| f.take(MAX_BYTES).read_to_end(&mut bytes))
        .map_err(|e| format!("cannot read the transcript: {e}"))?;
    let session =
        event.get("session_id").and_then(Value::as_str).map(str::to_string).unwrap_or_else(|| {
            p.file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default()
        });
    let r = client.post_json(
        "/api/traces",
        &json!({ "session_id": session, "transcript": String::from_utf8_lossy(&bytes),
                 "format": "claude_code" }),
    )?;
    Ok(format!("session sent ({})", r.get("status").and_then(Value::as_str).unwrap_or("ok")))
}

pub fn session_end(client: &Client) -> i32 {
    match run(client) {
        Ok(msg) => eprintln!("distill: {msg}"),
        Err(e) => eprintln!("distill: could not send the session: {e}"),
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn under_matches_folders_and_their_children_only() {
        let dirs = if cfg!(windows) { "C:\\work\\acme;D:\\other" } else { "/work/acme:/other" };
        let inside = if cfg!(windows) { "c:\\Work\\Acme\\api" } else { "/work/acme/api" };
        let sibling = if cfg!(windows) { "C:\\work\\acme-old" } else { "/work/acme-old" };
        assert!(under(inside, dirs));
        assert!(!under(sibling, dirs));
        assert!(!under(inside, ""));
    }

    #[test]
    fn off_values() {
        assert!(off("false") && off(" 0 ") && off("No"));
        assert!(!off("true") && !off("1"));
    }
}
