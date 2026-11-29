//! Connecting agent platforms: setup guides from the factory, and automatic installs for
//! Claude Code (the plugin) and Claude Desktop (this program as its local MCP server).

use crate::api::Client;
use crate::config::{home, Settings};
use serde_json::{json, Map, Value};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

// The Claude Code plugin ships inside this binary, so installing it needs nothing else.
const PLUGIN_FILES: [(&str, &str); 5] = [
    (".claude-plugin/marketplace.json",
     include_str!("../../src/distill/integrations/claude_code/.claude-plugin/marketplace.json")),
    ("plugins/distill/.claude-plugin/plugin.json",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill/.claude-plugin/plugin.json")),
    ("plugins/distill/.mcp.json",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill/.mcp.json")),
    ("plugins/distill/skills/org-knowledge/SKILL.md",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill/skills/org-knowledge/SKILL.md")),
    ("plugins/distill/README.md",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill/README.md")),
];

pub fn show(client: &Client, settings: &Settings, platform: Option<&str>) -> Result<(), String> {
    let d = client.get_json("/api/connect", &[])?;
    let placeholder = d["placeholder"].as_str().unwrap_or("<your key>").to_string();
    let key = settings.key.clone().unwrap_or_else(|| placeholder.clone());
    let fill = |s: &str| s.replace(&placeholder, &key);
    let guides = d["guides"].as_array().cloned().unwrap_or_default();
    let Some(name) = platform else {
        println!("Platforms (distill-agent connect <platform> [--install]):\n");
        for g in &guides {
            let inst = if g["installable"].as_bool().unwrap_or(false) { "  (--install)" } else { "" };
            println!("  {:<18} {}{}", g["platform"].as_str().unwrap_or(""),
                     g["title"].as_str().unwrap_or(""), inst);
        }
        return Ok(());
    };
    let g = guides
        .iter()
        .find(|g| g["platform"].as_str() == Some(name))
        .ok_or_else(|| format!("unknown platform {name:?}; run `distill-agent connect` to list them"))?;
    println!("{}\n\n{}\n", g["title"].as_str().unwrap_or(""), g["summary"].as_str().unwrap_or(""));
    for step in g["steps"].as_array().into_iter().flatten() {
        println!("  - {}", fill(step.as_str().unwrap_or("")));
    }
    if let Some(file) = g["file"].as_str() {
        println!("\nin {file}:");
    }
    println!("\n{}", fill(g["snippet"].as_str().unwrap_or("")));
    Ok(())
}

/// This program at a stable place (~/.distill/bin), so the hooks and configs that point at
/// it survive the download or build folder being cleaned up. Copies itself there if needed.
fn exe() -> Result<String, String> {
    let current = std::env::current_exe().map_err(|e| format!("cannot locate this program: {e}"))?;
    let name = current.file_name().map(|n| n.to_owned()).unwrap_or_else(|| "distill-agent".into());
    let dir = home().join(".distill").join("bin");
    let stable = dir.join(name);
    let same = fs::canonicalize(&current).ok() == fs::canonicalize(&stable).ok() && stable.exists();
    if !same {
        fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
        if let Err(e) = fs::copy(&current, &stable) {
            // In use (a hook running right now): keep the copy that is already there.
            if !stable.exists() {
                return Err(format!("cannot copy this program to {}: {e}", dir.display()));
            }
        }
    }
    Ok(stable.to_string_lossy().into_owned())
}

fn run(args: &[&str], stdin: Option<&str>) -> Result<String, String> {
    let mut child = Command::new(args[0])
        .args(&args[1..])
        .stdin(if stdin.is_some() { Stdio::piped() } else { Stdio::null() })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("cannot run {}: {e}", args[0]))?;
    if let (Some(input), Some(mut pipe)) = (stdin, child.stdin.take()) {
        pipe.write_all(input.as_bytes()).map_err(|e| e.to_string())?;
    }
    let out = child.wait_with_output().map_err(|e| e.to_string())?;
    let text = String::from_utf8_lossy(&out.stdout).into_owned();
    if out.status.success() {
        Ok(text)
    } else {
        let err = String::from_utf8_lossy(&out.stderr);
        Err(format!("`{}` failed: {}", args[..args.len().min(4)].join(" "),
                    if err.trim().is_empty() { text.trim().to_string() } else { err.trim().to_string() }))
    }
}

/// Write the plugin marketplace to ~/.distill/claude-code-marketplace, with the session hook
/// pointing at this program.
pub fn stage_marketplace() -> Result<PathBuf, String> {
    let root = home().join(".distill").join("claude-code-marketplace");
    if root.exists() {
        fs::remove_dir_all(&root).map_err(|e| e.to_string())?;
    }
    for (rel, body) in PLUGIN_FILES {
        let path = root.join(rel);
        fs::create_dir_all(path.parent().unwrap_or(Path::new("."))).map_err(|e| e.to_string())?;
        fs::write(&path, body).map_err(|e| e.to_string())?;
    }
    let hooks = json!({ "hooks": { "SessionEnd": [{ "hooks": [{
        "type": "command", "command": exe()?, "args": ["hook", "session-end"], "timeout": 20
    }]}]}});
    let hooks_path = root.join("plugins/distill/hooks/hooks.json");
    fs::create_dir_all(hooks_path.parent().unwrap_or(Path::new("."))).map_err(|e| e.to_string())?;
    fs::write(&hooks_path, serde_json::to_string_pretty(&hooks).unwrap_or_default())
        .map_err(|e| e.to_string())?;
    Ok(root)
}

pub fn install_claude_code(s: &Settings, send_sessions: bool, trace_dirs: &str)
                           -> Result<Vec<String>, String> {
    let key = s.key.as_deref().ok_or("--install needs a key: --key dk_... or `distill-agent login`")?;
    let mut done = Vec::new();
    let market = stage_marketplace()?;
    let market_s = market.to_string_lossy().into_owned();
    if run(&["claude", "plugin", "marketplace", "list"], None)?.contains("distill") {
        run(&["claude", "plugin", "marketplace", "update", "distill"], None)?;
        done.push("updated the distill marketplace".to_string());
    } else {
        run(&["claude", "plugin", "marketplace", "add", &market_s], None)?;
        done.push(format!("added the distill marketplace ({market_s})"));
    }
    // Claude Code caches a plugin per version, so a reinstall is what picks up new files
    // (for example the hook's path); the settings are saved again right after.
    let reinstall = run(&["claude", "plugin", "list"], None)?.contains("distill@distill");
    if reinstall {
        run(&["claude", "plugin", "uninstall", "distill@distill"], None)?;
    }
    run(&["claude", "plugin", "install", "distill@distill"], None)?;
    done.push(if reinstall { "reinstalled the distill plugin" } else { "installed the distill plugin" }
        .to_string());
    let values = json!({ "url": s.url, "key": key,
                         "send_sessions": if send_sessions { "true" } else { "false" },
                         "trace_dirs": trace_dirs });
    run(&["claude", "plugin", "configure", "distill@distill", "--values-stdin"],
        Some(&values.to_string()))?;
    done.push("saved the factory URL and key in the plugin's settings".into());
    Ok(done)
}

pub fn claude_desktop_config() -> PathBuf {
    if cfg!(windows) {
        std::env::var_os("APPDATA")
            .map(PathBuf::from)
            .unwrap_or_else(|| home().join("AppData").join("Roaming"))
            .join("Claude")
            .join("claude_desktop_config.json")
    } else if cfg!(target_os = "macos") {
        home().join("Library/Application Support/Claude/claude_desktop_config.json")
    } else {
        home().join(".config/Claude/claude_desktop_config.json")
    }
}

/// Add (or replace) this program as Claude Desktop's `distill` server, keeping the rest of
/// the file and a backup.
pub fn install_claude_desktop(s: &Settings, path: &Path) -> Result<Vec<String>, String> {
    let key = s.key.as_deref().ok_or("--install needs a key: --key dk_... or `distill-agent login`")?;
    let mut cfg: Value = if path.exists() {
        let text = fs::read_to_string(path).map_err(|e| e.to_string())?;
        fs::copy(path, path.with_extension("json.bak")).map_err(|e| e.to_string())?;
        if text.trim().is_empty() { json!({}) } else {
            serde_json::from_str(&text).map_err(|e| format!("{} is not valid JSON: {e}", path.display()))?
        }
    } else {
        json!({})
    };
    let obj = cfg.as_object_mut().ok_or("the Claude Desktop config is not a JSON object")?;
    let servers = obj.entry("mcpServers").or_insert_with(|| Value::Object(Map::new()));
    servers["distill"] = json!({ "command": exe()?, "args": ["mcp"],
                                 "env": { "DISTILL_URL": s.url, "DISTILL_KEY": key } });
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    }
    fs::write(path, serde_json::to_string_pretty(&cfg).unwrap_or_default()).map_err(|e| e.to_string())?;
    Ok(vec![format!("added distill to {}", path.display()),
            "restart Claude Desktop to load it".to_string()])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn desktop_install_keeps_other_servers_and_backs_up() {
        let dir = std::env::temp_dir().join(format!("distill-agent-test-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let path = dir.join("claude_desktop_config.json");
        fs::write(&path, r#"{"mcpServers":{"other":{"command":"x"}},"theme":"dark"}"#).unwrap();
        let s = Settings { url: "https://kb.acme.io".into(), key: Some("dk_x".into()), key_from: "--key" };
        install_claude_desktop(&s, &path).unwrap();
        let v: Value = serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();
        assert_eq!(v["theme"], "dark");
        assert!(v["mcpServers"]["other"].is_object());
        assert_eq!(v["mcpServers"]["distill"]["args"], json!(["mcp"]));
        assert_eq!(v["mcpServers"]["distill"]["env"]["DISTILL_KEY"], "dk_x");
        assert!(path.with_extension("json.bak").exists());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn embedded_plugin_is_well_formed() {
        for (rel, body) in PLUGIN_FILES {
            if rel.ends_with(".json") {
                serde_json::from_str::<Value>(body).unwrap_or_else(|e| panic!("{rel}: {e}"));
            }
        }
        let manifest: Value = serde_json::from_str(PLUGIN_FILES[1].1).unwrap();
        assert_eq!(manifest["name"], "distill");
        assert!(manifest["userConfig"]["key"]["sensitive"].as_bool().unwrap());
    }
}
