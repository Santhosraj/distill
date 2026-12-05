//! Connecting agent platforms: setup guides from the factory, and automatic installs for
//! Claude Code (the plugin) and Claude Desktop (this program as its local MCP server).

use crate::api::Client;
use crate::config::{home, Settings};
use serde_json::{json, Map, Value};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

// The Claude Code plugins ship inside this binary, so installing needs nothing else:
// `distill` (sign in, no key) and `distill-key` (an API key).
const PLUGIN_FILES: [(&str, &str); 13] = [
    (".claude-plugin/marketplace.json",
     include_str!("../../src/distill/integrations/claude_code/.claude-plugin/marketplace.json")),
    ("plugins/distill/.claude-plugin/plugin.json",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill/.claude-plugin/plugin.json")),
    ("plugins/distill/.mcp.json",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill/.mcp.json")),
    ("plugins/distill/commands/inbox.md",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill/commands/inbox.md")),
    ("plugins/distill/commands/review.md",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill/commands/review.md")),
    ("plugins/distill/skills/org-knowledge/SKILL.md",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill/skills/org-knowledge/SKILL.md")),
    ("plugins/distill/README.md",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill/README.md")),
    ("plugins/distill-key/.claude-plugin/plugin.json",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill-key/.claude-plugin/plugin.json")),
    ("plugins/distill-key/.mcp.json",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill-key/.mcp.json")),
    ("plugins/distill-key/commands/inbox.md",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill-key/commands/inbox.md")),
    ("plugins/distill-key/commands/review.md",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill-key/commands/review.md")),
    ("plugins/distill-key/skills/org-knowledge/SKILL.md",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill-key/skills/org-knowledge/SKILL.md")),
    ("plugins/distill-key/README.md",
     include_str!("../../src/distill/integrations/claude_code/plugins/distill-key/README.md")),
];

// The platforms the factory has setup guides for (src/distill/connect.py), so the list works
// before signing in. The guides themselves come from the factory: they carry its URL.
const PLATFORMS: [(&str, &str, bool); 8] = [
    ("claude-code", "Claude Code", true),
    ("claude-desktop", "Claude Desktop", true),
    ("codex", "Codex (CLI and IDE)", false),
    ("claude-ai", "Claude (claude.ai)", false),
    ("cursor", "Cursor", false),
    ("vscode", "VS Code (Copilot agent mode)", false),
    ("mcp", "Any MCP client", false),
    ("claude-agent-sdk", "Claude Agent SDK", false),
];

fn print_platforms<'a>(rows: impl Iterator<Item = (&'a str, &'a str, bool)>) {
    println!("Platforms (distill-agent connect <platform> [--install]):\n");
    for (name, title, installable) in rows {
        let inst = if installable { "  (--install)" } else { "" };
        println!("  {name:<18} {title}{inst}");
    }
}

pub fn show(client: &Client, settings: &Settings, platform: Option<&str>) -> Result<(), String> {
    let d = match client.get_json("/api/connect", &[]) {
        Ok(d) => d,
        Err(e) if platform.is_none() => {
            print_platforms(PLATFORMS.into_iter());
            println!("\nThe setup for each needs the factory ({e}).");
            return Ok(());
        }
        Err(e) => return Err(e),
    };
    let placeholder = d["placeholder"].as_str().unwrap_or("<your key>").to_string();
    let key = settings.key.clone().unwrap_or_else(|| placeholder.clone());
    let fill = |s: &str| s.replace(&placeholder, &key);
    let guides = d["guides"].as_array().cloned().unwrap_or_default();
    let Some(name) = platform else {
        print_platforms(guides.iter().map(|g| {
            (
                g["platform"].as_str().unwrap_or(""),
                g["title"].as_str().unwrap_or(""),
                g["installable"].as_bool().unwrap_or(false),
            )
        }));
        return Ok(());
    };
    let g = guides.iter().find(|g| g["platform"].as_str() == Some(name)).ok_or_else(|| {
        format!("unknown platform {name:?}; run `distill-agent connect` to list them")
    })?;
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
    let current =
        std::env::current_exe().map_err(|e| format!("cannot locate this program: {e}"))?;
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
        .map_err(|e| match (e.kind(), args[0]) {
            (std::io::ErrorKind::NotFound, "claude") => "Claude Code's `claude` command is not \
                on your PATH. Install Claude Code first, or leave out --install to print the \
                setup instead."
                .to_string(),
            (std::io::ErrorKind::NotFound, cmd) => format!("`{cmd}` is not on your PATH"),
            _ => format!("cannot run {}: {e}", args[0]),
        })?;
    if let (Some(input), Some(mut pipe)) = (stdin, child.stdin.take()) {
        pipe.write_all(input.as_bytes()).map_err(|e| e.to_string())?;
    }
    let out = child.wait_with_output().map_err(|e| e.to_string())?;
    let text = String::from_utf8_lossy(&out.stdout).into_owned();
    if out.status.success() {
        Ok(text)
    } else {
        let err = String::from_utf8_lossy(&out.stderr);
        Err(format!(
            "`{}` failed: {}",
            args[..args.len().min(4)].join(" "),
            if err.trim().is_empty() { text.trim().to_string() } else { err.trim().to_string() }
        ))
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
    for variant in ["distill", "distill-key"] {
        let hooks_path = root.join(format!("plugins/{variant}/hooks/hooks.json"));
        fs::create_dir_all(hooks_path.parent().unwrap_or(Path::new(".")))
            .map_err(|e| e.to_string())?;
        fs::write(&hooks_path, serde_json::to_string_pretty(&hooks).unwrap_or_default())
            .map_err(|e| e.to_string())?;
    }
    Ok(root)
}

/// Install the Claude Code plugin: `distill` (sign in; Claude Code runs the OAuth sign-in
/// when you connect) or, with a key, `distill-key`. The other variant is removed.
pub fn install_claude_code(
    s: &Settings,
    with_key: bool,
    send_sessions: bool,
    trace_dirs: &str,
) -> Result<Vec<String>, String> {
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
    let plugin = if with_key { "distill-key" } else { "distill" };
    // Claude Code caches a plugin per version, so a reinstall is what picks up new files
    // (for example the hook's path); the settings are saved again right after.
    let installed = run(&["claude", "plugin", "list"], None)?;
    for variant in ["distill", "distill-key"] {
        if installed.contains(&format!("{variant}@distill")) {
            run(&["claude", "plugin", "uninstall", &format!("{variant}@distill")], None)?;
        }
    }
    run(&["claude", "plugin", "install", &format!("{plugin}@distill")], None)?;
    done.push(format!("installed the {plugin} plugin"));
    let mut values = json!({ "url": s.url,
                             "send_sessions": if send_sessions { "true" } else { "false" },
                             "trace_dirs": trace_dirs });
    if with_key {
        values["key"] = json!(s.key.as_deref().ok_or("no key to save")?);
    }
    run(
        &["claude", "plugin", "configure", &format!("{plugin}@distill"), "--values-stdin"],
        Some(&values.to_string()),
    )?;
    done.push(format!(
        "saved the factory URL{} in its settings",
        if with_key { " and key" } else { "" }
    ));
    if !with_key {
        done.push("in Claude Code, run /mcp and choose distill to sign in".into());
        if s.sign_in.is_none() && send_sessions {
            done.push(
                "to send finished sessions to the curator, also run `distill-agent login` once"
                    .into(),
            );
        }
    }
    Ok(done)
}

pub fn codex_config() -> PathBuf {
    std::env::var_os("CODEX_HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| home().join(".codex"))
        .join("config.toml")
}

/// Replace (or add) the `[mcp_servers.distill]` table in a Codex config, leaving the rest.
pub fn codex_with_distill(existing: &str, mcp_url: &str) -> String {
    let mut out: Vec<&str> = Vec::new();
    let mut skipping = false;
    for line in existing.lines() {
        let t = line.trim();
        if t.starts_with('[') {
            skipping = t == "[mcp_servers.distill]" || t.starts_with("[mcp_servers.distill.");
        }
        if !skipping {
            out.push(line);
        }
    }
    let mut text = out.join("\n").trim_end().to_string();
    if !text.is_empty() {
        text.push_str("\n\n");
    }
    text.push_str(&format!(
        "# The organization's knowledge factory (distill). The key is read from DISTILL_KEY.\n\
         [mcp_servers.distill]\nurl = \"{mcp_url}\"\nbearer_token_env_var = \"DISTILL_KEY\"\n"
    ));
    text
}

pub fn install_codex(s: &Settings, path: &Path) -> Result<Vec<String>, String> {
    let key =
        s.key.as_deref().ok_or("--install needs a key: --key dk_... or `distill-agent login`")?;
    let existing = if path.exists() {
        fs::copy(path, path.with_extension("toml.bak")).map_err(|e| e.to_string())?;
        fs::read_to_string(path).map_err(|e| e.to_string())?
    } else {
        String::new()
    };
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    }
    fs::write(path, codex_with_distill(&existing, &format!("{}/mcp", s.url)))
        .map_err(|e| e.to_string())?;
    let mut done = vec![format!("added distill to {}", path.display())];
    if cfg!(windows) {
        run(&["setx", "DISTILL_KEY", key], None)?;
        done.push(
            "set DISTILL_KEY for your Windows user (open a new terminal for Codex to see it)"
                .into(),
        );
    } else {
        done.push("add your key to your shell profile:  export DISTILL_KEY=<your key>".into());
    }
    done.push("restart Codex; `/mcp` lists distill".into());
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
    if s.key.is_none() && s.sign_in.is_none() {
        return Err("sign in first (`distill-agent login --url ...`), or pass --key".into());
    }
    let mut cfg: Value = if path.exists() {
        let text = fs::read_to_string(path).map_err(|e| e.to_string())?;
        fs::copy(path, path.with_extension("json.bak")).map_err(|e| e.to_string())?;
        if text.trim().is_empty() {
            json!({})
        } else {
            serde_json::from_str(&text)
                .map_err(|e| format!("{} is not valid JSON: {e}", path.display()))?
        }
    } else {
        json!({})
    };
    let obj = cfg.as_object_mut().ok_or("the Claude Desktop config is not a JSON object")?;
    let servers = obj.entry("mcpServers").or_insert_with(|| Value::Object(Map::new()));
    // With a sign-in, the bridge uses distill-agent's saved sign-in; no key in the config.
    let mut env = json!({ "DISTILL_URL": s.url });
    if let Some(key) = &s.key {
        env["DISTILL_KEY"] = json!(key);
    }
    servers["distill"] = json!({ "command": exe()?, "args": ["mcp"], "env": env });
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    }
    fs::write(path, serde_json::to_string_pretty(&cfg).unwrap_or_default())
        .map_err(|e| e.to_string())?;
    Ok(vec![
        format!("added distill to {}", path.display()),
        "restart Claude Desktop to load it".to_string(),
    ])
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
        let s = Settings {
            url: "https://kb.acme.io".into(),
            key: Some("dk_x".into()),
            key_from: "--key",
            sign_in: None,
        };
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
    fn codex_config_keeps_other_servers_and_replaces_ours() {
        let before = "model = \"o4\"\n\n[mcp_servers.other]\ncommand = \"x\"\n\n\
                      [mcp_servers.distill]\nurl = \"http://old/mcp\"\n\n\
                      [mcp_servers.distill.tools.ask]\napproval_mode = \"auto\"\n\n[profiles.a]\nk = 1\n";
        let after = codex_with_distill(before, "https://kb.acme.io/mcp");
        assert!(after.contains("[mcp_servers.other]") && after.contains("[profiles.a]"));
        assert!(!after.contains("http://old/mcp") && !after.contains("tools.ask"));
        assert_eq!(after.matches("[mcp_servers.distill]").count(), 1);
        assert!(after
            .contains("url = \"https://kb.acme.io/mcp\"\nbearer_token_env_var = \"DISTILL_KEY\""));
        assert!(codex_with_distill("", "u").starts_with("# The organization"));
    }

    #[test]
    fn embedded_plugin_is_well_formed() {
        for (rel, body) in PLUGIN_FILES {
            if rel.ends_with(".json") {
                serde_json::from_str::<Value>(body).unwrap_or_else(|e| panic!("{rel}: {e}"));
            }
        }
        let find = |path: &str| PLUGIN_FILES.iter().find(|(p, _)| *p == path).unwrap().1;
        let signin: Value =
            serde_json::from_str(find("plugins/distill/.claude-plugin/plugin.json")).unwrap();
        assert!(signin["userConfig"].get("key").is_none(), "the sign-in plugin asks for no key");
        let mcp: Value = serde_json::from_str(find("plugins/distill/.mcp.json")).unwrap();
        assert!(mcp["mcpServers"]["distill"].get("headers").is_none());
        let manifest: Value =
            serde_json::from_str(find("plugins/distill-key/.claude-plugin/plugin.json")).unwrap();
        assert!(PLUGIN_FILES.iter().any(|(p, _)| p.ends_with("commands/review.md")));
        assert_eq!(manifest["name"], "distill-key");
        assert!(manifest["userConfig"]["key"]["sensitive"].as_bool().unwrap());
    }

    #[test]
    fn the_offline_platform_list_matches_the_factory() {
        let factory = include_str!("../../src/distill/connect.py");
        for (name, title, _) in PLATFORMS {
            assert!(factory.contains(&format!("\"{name}\", \"{title}\"")), "{name} drifted");
        }
    }

    #[test]
    fn a_missing_command_says_so() {
        let err = run(&["distill-no-such-command"], None).unwrap_err();
        assert_eq!(err, "`distill-no-such-command` is not on your PATH");
    }
}
