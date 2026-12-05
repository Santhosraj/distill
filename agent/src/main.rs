//! distill-agent: run and connect to a distill knowledge factory from the terminal.
//!
//! One small program for the machines people work on -- nothing else to install:
//!
//!   distill-agent                                   # the operator console
//!   distill-agent login --url https://distill.acme.io --key dk_...
//!   distill-agent connect claude-code --install     # the Claude Code plugin
//!   distill-agent connect claude-desktop --install  # Claude Desktop, via `distill-agent mcp`
//!   distill-agent connect cursor                    # paste-ready setup for any platform
//!   distill-agent ask "How do I deploy billing?"
//!
//! The factory itself (curation, the web app, the API) runs elsewhere, as `distill serve`.

mod api;
mod config;
mod connect;
mod console;
mod hook;
mod mcp;
mod signin;

use clap::{Parser, Subcommand};
use serde_json::{json, Value};
use std::process::ExitCode;

#[derive(Parser)]
#[command(
    name = "distill-agent",
    version,
    about = "Connect agents and people to a distill knowledge factory."
)]
struct Cli {
    /// The factory's URL (default: saved login, DISTILL_URL, or http://127.0.0.1:8780).
    #[arg(long, global = true)]
    url: Option<String>,
    /// Your key (default: saved login or DISTILL_KEY).
    #[arg(long, global = true)]
    key: Option<String>,
    #[command(subcommand)]
    cmd: Option<Cmd>,
}

#[derive(Subcommand)]
enum Cmd {
    /// The operator console (the default): slash commands, or plain words to the factory's
    /// agent; every change it proposes needs your yes.
    Console,
    /// What needs a person: decisions, reports, unanswered questions.
    Inbox,
    /// Changes waiting for a decision, numbered.
    Review,
    /// One waiting change, as a diff with its evidence.
    Show { change: String },
    /// Approve a waiting change (number or id).
    Approve {
        change: String,
        #[arg(long)]
        note: Option<String>,
    },
    /// Reject a waiting change (number or id).
    Reject {
        change: String,
        #[arg(long)]
        note: Option<String>,
    },
    /// Sign in to the factory (opens your browser; no key needed) -- or, with --key, check
    /// and remember a key instead.
    Login {
        /// The factory's URL (the same as --url).
        #[arg(value_name = "URL")]
        factory: Option<String>,
        /// Print the sign-in link instead of opening a browser (SSH, headless).
        #[arg(long)]
        no_browser: bool,
    },
    /// Forget the saved URL and key.
    Logout,
    /// Show which factory and key this machine uses, and who the factory says you are.
    Status,
    /// Print the knowledge summary agents get at the start of a session.
    Context,
    /// Ask the organization's knowledge a question (cited answer).
    Ask { question: Vec<String> },
    /// Search the curated knowledge.
    Search {
        query: Vec<String>,
        #[arg(short, default_value_t = 6)]
        k: usize,
    },
    /// Report knowledge that is wrong or missing.
    Flag {
        what_is_wrong: Vec<String>,
        /// The correct version, if you know it.
        #[arg(long)]
        fix: Option<String>,
        /// The unit it is about.
        #[arg(long)]
        unit: Option<String>,
    },
    /// Connect an agent platform: list them, print setup, or install (claude-code, codex,
    /// claude-desktop).
    Connect {
        platform: Option<String>,
        #[arg(long)]
        install: bool,
        /// Claude Code: do not send finished sessions to the curator.
        #[arg(long)]
        no_sessions: bool,
        /// Claude Code: only send sessions started in these folders.
        #[arg(long, default_value = "")]
        trace_dirs: String,
    },
    /// Run as a local MCP server (stdio) that forwards to the factory.
    Mcp,
    /// Hooks for agent platforms.
    #[command(subcommand)]
    Hook(HookCmd),
}

#[derive(Subcommand)]
enum HookCmd {
    /// Claude Code SessionEnd: send the finished session to the curator.
    SessionEnd,
}

fn joined(words: &[String], what: &str) -> Result<String, String> {
    let s = words.join(" ");
    if s.trim().is_empty() {
        Err(format!("give the {what}"))
    } else {
        Ok(s)
    }
}

fn print_answer(a: &Value) {
    println!("{}", a["answer"].as_str().unwrap_or(""));
    let cites = a["citations"].as_array().cloned().unwrap_or_default();
    if !cites.is_empty() {
        println!();
        for c in cites {
            println!(
                "[{}] {}  {}",
                c["n"],
                c["title"].as_str().unwrap_or(""),
                c["id"].as_str().or(c["uri"].as_str()).unwrap_or("")
            );
        }
    }
}

/// `distill-agent login <url>` means the same as `distill-agent login --url <url>`.
fn parse<I: IntoIterator<Item = String>>(args: I) -> Result<Cli, String> {
    let mut cli = Cli::parse_from(args);
    if let Some(Cmd::Login { factory: Some(u), .. }) = &cli.cmd {
        match &cli.url {
            Some(flag) if flag != u => {
                return Err(format!("two different URLs: {u} and --url {flag}"));
            }
            _ => cli.url = Some(u.clone()),
        }
    }
    Ok(cli)
}

fn main() -> ExitCode {
    let cli = match parse(std::env::args()) {
        Ok(cli) => cli,
        Err(e) => {
            eprintln!("distill-agent: {e}");
            return ExitCode::FAILURE;
        }
    };
    let settings = config::resolve(cli.url.clone(), cli.key.clone());
    let client = api::Client::new(&settings);
    let st = console::Style::detect();
    let result: Result<(), String> = match cli.cmd.unwrap_or(Cmd::Console) {
        Cmd::Console => return ExitCode::from(console::run(&client, &settings.url) as u8),
        Cmd::Inbox => console::print_inbox(&client, &st),
        Cmd::Review => console::print_pending(&client, &st),
        Cmd::Show { change } => console::print_change(&client, &st, &change).map(|_| ()),
        Cmd::Approve { change, note } => console::decide(&client, &st, true, &change, note.as_deref()),
        Cmd::Reject { change, note } => console::decide(&client, &st, false, &change, note.as_deref()),
        Cmd::Mcp => return ExitCode::from(mcp::serve(&client) as u8),
        Cmd::Hook(HookCmd::SessionEnd) => return ExitCode::from(hook::session_end(&client) as u8),
        Cmd::Login { no_browser, .. } => (|| {
            let path = if let Some(key) = cli.key.as_deref() {
                client.get_json("/api/me", &[])?;
                config::save_key(&settings.url, key)?
            } else {
                let s = signin::login(&settings.url, !no_browser)?;
                config::save_sign_in(&settings.url, &s)?
            };
            let fresh = config::resolve(Some(settings.url.clone()), cli.key.clone());
            let me = api::Client::new(&fresh).get_json("/api/me", &[])?;
            println!("Logged in to {} ({}) as {}, reading: {}", settings.url,
                     me["org"].as_str().unwrap_or("?"), me["name"].as_str().unwrap_or("?"),
                     me["groups"].as_array().map(|g| g.iter().filter_map(Value::as_str)
                         .collect::<Vec<_>>().join(", ")).unwrap_or_default());
            println!("Saved to {}", path.display());
            Ok(())
        })(),
        Cmd::Logout => {
            println!("{}", if config::forget() { "Forgot the saved login." } else { "No saved login." });
            Ok(())
        }
        Cmd::Status => {
            println!("factory: {}\nkey:     {}", settings.url,
                     if settings.key.is_some() || settings.sign_in.is_some() {
                         format!("set (from {})", settings.key_from)
                     } else { "none -- run `distill-agent login`".into() });
            client.get_json("/api/me", &[]).map(|me| {
                println!("you are: {} in {}, reading {}", me["name"].as_str().unwrap_or("?"),
                         me["org"].as_str().unwrap_or("?"), me["groups"]);
            })
        }
        Cmd::Context => client.get_text("/api/context", &[]).map(|t| println!("{t}")),
        Cmd::Ask { question } => joined(&question, "question").and_then(|q| {
            client.post_json("/api/ask", &json!({ "question": q })).map(|a| print_answer(&a))
        }),
        Cmd::Search { query, k } => joined(&query, "query").and_then(|q| {
            let ks = k.to_string();
            client.get_json("/api/search", &[("q", &q), ("k", &ks)]).map(|hits| {
                for h in hits.as_array().into_iter().flatten() {
                    let body = h["body"].as_str().unwrap_or("");
                    let first: String = body.lines().next().unwrap_or("").chars().take(110).collect();
                    println!("{}  [{}] {}\n    {}", h["id"].as_str().unwrap_or(""),
                             h["kind"].as_str().unwrap_or(""), h["title"].as_str().unwrap_or(""), first);
                }
            })
        }),
        Cmd::Flag { what_is_wrong, fix, unit } => joined(&what_is_wrong, "problem").and_then(|w| {
            client
                .post_json("/api/flags", &json!({ "what_is_wrong": w, "suggested_update": fix,
                                                   "unit_id": unit, "source_ref": "distill-agent" }))
                .map(|r| println!("{}", r["status"].as_str().unwrap_or("recorded")))
        }),
        Cmd::Connect { platform, install, no_sessions, trace_dirs } => {
            if install {
                let done = match platform.as_deref() {
                    Some("claude-code") => connect::install_claude_code(&settings, cli.key.is_some() || settings.key.is_some(), !no_sessions, &trace_dirs),
                    Some("claude-desktop") => {
                        connect::install_claude_desktop(&settings, &connect::claude_desktop_config())
                    }
                    Some("codex") => connect::install_codex(&settings, &connect::codex_config()),
                    _ => Err("--install supports claude-code, codex and claude-desktop; for other \
                              platforms run without --install and paste the setup".to_string()),
                };
                done.map(|lines| lines.iter().for_each(|l| println!("✓ {l}")))
            } else {
                connect::show(&client, &settings, platform.as_deref())
            }
        }
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("distill-agent: {e}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(a: &[&str]) -> Vec<String> {
        a.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn login_takes_the_url_as_an_argument_or_a_flag() {
        let url = |a: &[&str]| parse(args(a)).unwrap().url;
        let factory = Some("http://127.0.0.1:8780".to_string());
        assert_eq!(url(&["distill-agent", "login", "http://127.0.0.1:8780"]), factory);
        assert_eq!(url(&["distill-agent", "login", "--url", "http://127.0.0.1:8780"]), factory);
        assert_eq!(url(&["distill-agent", "login"]), None);
        assert!(parse(args(&["distill-agent", "login", "http://a", "--url", "http://b"])).is_err());
    }
}
