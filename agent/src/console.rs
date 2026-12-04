//! The operator console: run the knowledge factory from a terminal.
//!
//! `distill-agent` with no command starts it. Slash commands act directly (no model
//! involved, instant); anything else goes to the factory's operator agent, which looks
//! things up and proposes changes -- every change is shown and needs a `y` before it runs.

use crate::api::Client;
use serde_json::{json, Value};
use std::io::{self, BufRead, IsTerminal, Write};

pub struct Style {
    on: bool,
}

impl Style {
    pub fn detect() -> Self {
        let tty = io::stdout().is_terminal();
        let no_color = std::env::var_os("NO_COLOR").is_some();
        // Classic Windows consoles show escape codes literally; Windows Terminal and VS Code
        // (and every Unix terminal) render them.
        let vt = !cfg!(windows)
            || std::env::var_os("WT_SESSION").is_some()
            || std::env::var_os("TERM_PROGRAM").is_some()
            || std::env::var("TERM").map(|t| t.contains("xterm")).unwrap_or(false);
        Style { on: tty && !no_color && vt }
    }
    fn w(&self, code: &str, s: &str) -> String {
        if self.on {
            format!("\x1b[{code}m{s}\x1b[0m")
        } else {
            s.to_string()
        }
    }
    pub fn bold(&self, s: &str) -> String {
        self.w("1", s)
    }
    pub fn dim(&self, s: &str) -> String {
        self.w("2", s)
    }
    pub fn green(&self, s: &str) -> String {
        self.w("32", s)
    }
    pub fn yellow(&self, s: &str) -> String {
        self.w("33", s)
    }
    pub fn red(&self, s: &str) -> String {
        self.w("31", s)
    }
    fn del(&self, s: &str) -> String {
        if self.on {
            self.w("31;9", s)
        } else {
            format!("[-{s}-]")
        }
    }
    fn ins(&self, s: &str) -> String {
        if self.on {
            self.w("32;1", s)
        } else {
            format!("{{+{s}+}}")
        }
    }
}

fn s<'a>(v: &'a Value, k: &str) -> &'a str {
    v.get(k).and_then(Value::as_str).unwrap_or("")
}

const OPS: [(&str, &str); 7] = [
    ("SUPERSEDE", "replacement"),
    ("CONTRADICT", "contradiction"),
    ("UPDATE", "correction"),
    ("ARCHIVE", "retirement"),
    ("ADD", "addition"),
    ("MERGE", "merge"),
    ("NOOP", "no change"),
];

fn op_word(op: &str) -> &str {
    OPS.iter().find(|(k, _)| *k == op).map(|(_, v)| *v).unwrap_or(op)
}

/// Word-level diff of two texts, marked up for the terminal.
pub fn word_diff(a: &str, b: &str, st: &Style) -> String {
    let split = |t: &str| -> Vec<String> {
        let mut out = Vec::new();
        let mut cur = String::new();
        for ch in t.chars() {
            if ch.is_whitespace() {
                if !cur.is_empty() {
                    out.push(std::mem::take(&mut cur));
                }
                out.push(ch.to_string());
            } else {
                cur.push(ch);
            }
        }
        if !cur.is_empty() {
            out.push(cur);
        }
        out
    };
    let (x, y) = (split(a), split(b));
    let (n, m) = (x.len(), y.len());
    if n * m > 250_000 {
        return format!("{}\n{}", st.del(a), st.ins(b));
    }
    let mut dp = vec![vec![0u32; m + 1]; n + 1];
    for i in (0..n).rev() {
        for j in (0..m).rev() {
            dp[i][j] =
                if x[i] == y[j] { dp[i + 1][j + 1] + 1 } else { dp[i + 1][j].max(dp[i][j + 1]) };
        }
    }
    let (mut i, mut j, mut out) = (0, 0, String::new());
    while i < n && j < m {
        if x[i] == y[j] {
            out.push_str(&x[i]);
            i += 1;
            j += 1;
        } else if dp[i + 1][j] >= dp[i][j + 1] {
            if !x[i].trim().is_empty() {
                out.push_str(&st.del(&x[i]));
            } else {
                out.push_str(&x[i]);
            }
            i += 1;
        } else {
            if !y[j].trim().is_empty() {
                out.push_str(&st.ins(&y[j]));
            } else {
                out.push_str(&y[j]);
            }
            j += 1;
        }
    }
    x[i..]
        .iter()
        .for_each(|t| out.push_str(&if t.trim().is_empty() { t.clone() } else { st.del(t) }));
    y[j..]
        .iter()
        .for_each(|t| out.push_str(&if t.trim().is_empty() { t.clone() } else { st.ins(t) }));
    out
}

// -- views, shared by the console and the one-shot commands ---------------------------------

pub fn print_inbox(c: &Client, st: &Style) -> Result<(), String> {
    let b = c.get_json("/api/inbox", &[])?;
    let a = &b["auto"];
    let state = if a["enabled"].as_bool().unwrap_or(false) {
        format!(
            "factory {} · last sleep {} · next {}",
            a["running"].as_str().unwrap_or("idle"),
            a["last_sleep_at"].as_str().map(|t| &t[..16.min(t.len())]).unwrap_or("never"),
            a["sleep_due"].as_str().map(|r| format!("now ({r})")).unwrap_or_else(|| a
                ["next_nightly_sleep"]
                .as_str()
                .map(|t| t[..16.min(t.len())].to_string())
                .unwrap_or_else(|| "on triggers".into()))
        )
    } else {
        "automation off".into()
    };
    println!("{}", st.dim(&state.replace('T', " ")));
    if let Some(e) = a["last_error"].as_str() {
        println!("{} {e}", st.red("problem:"));
    }
    let n = b["review"].as_u64().unwrap_or(0);
    println!(
        "\n{} {}",
        st.bold("Decisions waiting"),
        if n > 0 { st.yellow(&n.to_string()) } else { st.dim("0") }
    );
    if n > 0 {
        print_pending(c, st)?;
    }
    let reports = b["reports"].as_array().cloned().unwrap_or_default();
    if !reports.is_empty() {
        println!("\n{} {}", st.bold("Reports"), reports.len());
        for r in &reports {
            println!(
                "  {}  {}{}  {}",
                st.dim(s(r, "id")),
                s(r, "text"),
                r["suggested_update"].as_str().map(|f| format!(" → {f}")).unwrap_or_default(),
                st.dim(&format!("({})", s(r, "reporter")))
            );
        }
    }
    let gaps = b["gaps"].as_array().cloned().unwrap_or_default();
    if !gaps.is_empty() {
        println!("\n{} {}", st.bold("Asked, nothing written down"), gaps.len());
        for g in &gaps {
            println!(
                "  {}  {}  {}",
                st.dim(s(g, "id")),
                s(g, "text"),
                st.dim(&format!("({})", s(g, "reporter")))
            );
        }
    }
    let stale = b["stale"].as_u64().unwrap_or(0);
    if stale > 0 {
        println!("\n{} {stale}", st.bold("Needs re-confirming"));
    }
    let auto = b["automatic"].as_array().cloned().unwrap_or_default();
    if !auto.is_empty() {
        println!("\n{} {}", st.bold("Applied on its own this week"), auto.len());
        for x in auto.iter().take(8) {
            println!(
                "  {}  {} {}",
                st.dim(s(&x["unit"], "id")),
                st.green(s(x, "op")),
                s(&x["unit"], "title")
            );
        }
    }
    Ok(())
}

pub fn print_pending(c: &Client, st: &Style) -> Result<(), String> {
    let items = c.get_json("/api/pending", &[])?;
    let items = items.as_array().cloned().unwrap_or_default();
    if items.is_empty() {
        println!("  {}", st.dim("nothing waiting"));
    }
    for p in items {
        println!(
            "  {} {} {}  {}",
            st.bold(&format!("#{}", p["n"])),
            st.yellow(op_word(s(&p, "op"))),
            s(&p, "title"),
            st.dim(&format!("{} · {}", s(&p, "source"), s(&p, "id")))
        );
    }
    Ok(())
}

pub fn print_change(c: &Client, st: &Style, refn: &str) -> Result<Value, String> {
    let d = c.get_json(&format!("/api/pending/{refn}"), &[])?;
    let p = &d["proposed"];
    println!(
        "{} {}  {}",
        st.yellow(op_word(s(&d, "op"))),
        st.bold(s(p, "title")),
        st.dim(&format!("{} · confidence {}", s(&d, "id"), d["confidence"]))
    );
    if !s(&d, "why").is_empty() {
        println!("{}", st.dim(&format!("why held back / rationale: {}", s(&d, "why"))));
    }
    let current = d["current"].as_array().cloned().unwrap_or_default();
    println!();
    if let Some(cur) = current.first() {
        println!("{}", word_diff(s(cur, "body"), s(p, "body"), st));
    } else {
        println!("{}", s(p, "body"));
    }
    for src in p["sources"].as_array().into_iter().flatten() {
        println!(
            "\n{} {}{}",
            st.dim("evidence:"),
            s(src, "title"),
            src["author"].as_str().map(|a| format!(" — {a}")).unwrap_or_default()
        );
        if !s(src, "quote").is_empty() {
            println!("  “{}”", s(src, "quote"));
        }
    }
    Ok(d)
}

fn change_id(c: &Client, refn: &str) -> Result<(String, String), String> {
    let d = c.get_json(&format!("/api/pending/{}", refn.trim_start_matches('#')), &[])?;
    Ok((s(&d, "id").to_string(), s(&d["proposed"], "title").to_string()))
}

pub fn decide(
    c: &Client,
    st: &Style,
    approve: bool,
    refn: &str,
    note: Option<&str>,
) -> Result<(), String> {
    let (id, title) = change_id(c, refn)?;
    let verb = if approve { "approve" } else { "reject" };
    let r = c.post_json(&format!("/api/changes/{id}/{verb}"), &json!({ "note": note }))?;
    println!(
        "{} {} '{}' ({})",
        st.green("✓"),
        if approve { "approved" } else { "rejected" },
        title,
        s(&r, "status")
    );
    Ok(())
}

fn print_status(c: &Client, st: &Style) -> Result<(), String> {
    let m = c.get_json("/api/status", &[])?;
    let a = &m["auto"];
    println!("{} {}", st.bold("units"), m["units_by_status"]);
    println!("{} {}", st.bold("buffer"), m["buffer_chunks"]);
    println!("{} {}", st.bold("review queue"), m["review_queue"]);
    if a["enabled"].as_bool().unwrap_or(false) {
        println!(
            "{} {} · reads every {} min · last ingest {} · last sleep {} · next nightly {}",
            st.bold("automation"),
            a["running"].as_str().unwrap_or("idle"),
            a["ingest_every_minutes"],
            s(a, "last_ingest_at"),
            s(a, "last_sleep_at"),
            s(a, "next_nightly_sleep")
        );
        if let Some(e) = a["last_error"].as_str() {
            println!("{} {e}", st.red("last problem:"));
        }
    } else {
        println!("{} off", st.bold("automation"));
    }
    Ok(())
}

fn print_agents(c: &Client, st: &Style) -> Result<(), String> {
    let d = c.get_json("/api/agents", &[])?;
    for r in d["callers"].as_array().into_iter().flatten() {
        println!(
            "  {:<20} calls {:>4}  questions {:>3} (answered {:>3})  reports {:>2}  last {}",
            s(r, "name"),
            r["calls"],
            r["questions"],
            r["answered"],
            r["flags"],
            st.dim(s(r, "last_seen"))
        );
    }
    let keys = d["keys"].as_array().cloned().unwrap_or_default();
    if !keys.is_empty() {
        println!("\n{}", st.bold("keys"));
        for k in keys {
            println!(
                "  {:<20} reads {}  {}",
                s(&k, "name"),
                k["groups"]
                    .as_array()
                    .map(|g| g.iter().filter_map(Value::as_str).collect::<Vec<_>>().join(", "))
                    .unwrap_or_default(),
                st.dim(s(&k, "source"))
            );
        }
    }
    Ok(())
}

const HELP: &str = "\
Talk to the factory in plain words (\"what needs my attention?\", \"approve the churn change\",
\"give cursor-priya a key that reads engineering\"), or use commands:

  /inbox                     what needs a person
  /review                    changes waiting, numbered       /show <n>        one change, as a diff
  /approve <n> [note]        approve                         /reject <n> [note]  reject
  /retire <unit> [note]      take a unit out                 /confirm <unit>  still true
  /dismiss <report-id>       dismiss a report or question
  /ask <question>            ask the knowledge               /search <words>  search it
  /status                    the factory                     /agents          who reads, keys
  /issue <name> [groups]     issue a key (groups: a,b)       /revoke <name>   revoke one
  /sleep  /ingest            run now                         /web             open the web app
  /clear                     forget this conversation        /quit";

fn open_web(url: &str) {
    let _ = if cfg!(windows) {
        std::process::Command::new("cmd").args(["/C", "start", "", url]).spawn()
    } else if cfg!(target_os = "macos") {
        std::process::Command::new("open").arg(url).spawn()
    } else {
        std::process::Command::new("xdg-open").arg(url).spawn()
    };
}

fn slash(c: &Client, st: &Style, base: &str, line: &str) -> Result<bool, String> {
    let mut parts = line.splitn(2, ' ');
    let cmd = parts.next().unwrap_or("");
    let rest = parts.next().unwrap_or("").trim();
    let (first, tail) = rest.split_once(' ').map(|(a, b)| (a, b.trim())).unwrap_or((rest, ""));
    let note = if tail.is_empty() { None } else { Some(tail) };
    let need =
        |what: &str| if first.is_empty() { Err(format!("{cmd} needs {what}")) } else { Ok(()) };
    match cmd {
        "/quit" | "/exit" | "/q" => return Ok(false),
        "/help" | "/?" => println!("{HELP}"),
        "/inbox" => print_inbox(c, st)?,
        "/review" | "/pending" => print_pending(c, st)?,
        "/show" => {
            need("a change number or id")?;
            print_change(c, st, first)?;
        }
        "/approve" => {
            need("a change number or id")?;
            decide(c, st, true, first, note)?;
        }
        "/reject" => {
            need("a change number or id")?;
            decide(c, st, false, first, note)?;
        }
        "/retire" => {
            need("a unit id")?;
            let r = c.post_json(&format!("/api/units/{first}/retire"), &json!({ "note": note }))?;
            println!(
                "{} {}",
                st.green("✓"),
                if s(&r, "status") == "applied" { "retired" } else { "sent for review" }
            );
        }
        "/confirm" | "/verify" => {
            need("a unit id")?;
            let r = c.post_json(&format!("/api/units/{first}/verify"), &json!({ "note": note }))?;
            println!("{} confirmed '{}'", st.green("✓"), s(&r, "title"));
        }
        "/dismiss" => {
            need("a report id")?;
            c.post_json(&format!("/api/signals/{first}/dismiss"), &json!({}))?;
            println!("{} dismissed", st.green("✓"));
        }
        "/ask" => {
            need("a question")?;
            let a = c.post_json("/api/ask", &json!({ "question": rest }))?;
            println!("{}", s(&a, "answer"));
            for ct in a["citations"].as_array().into_iter().flatten() {
                println!("{}", st.dim(&format!("[{}] {}", ct["n"], s(ct, "title"))));
            }
        }
        "/search" => {
            need("words to search for")?;
            for h in c
                .get_json("/api/search", &[("q", rest), ("k", "8")])?
                .as_array()
                .into_iter()
                .flatten()
            {
                println!(
                    "  {}  {}  {}",
                    st.dim(s(h, "id")),
                    s(h, "title"),
                    st.dim(&s(h, "body").chars().take(80).collect::<String>())
                );
            }
        }
        "/status" => print_status(c, st)?,
        "/agents" | "/keys" => print_agents(c, st)?,
        "/issue" => {
            need("a key name")?;
            let groups: Vec<&str> = if tail.is_empty() {
                vec!["everyone"]
            } else {
                tail.split(',').map(str::trim).collect()
            };
            let r = c.post_json("/api/keys", &json!({ "name": first, "groups": groups }))?;
            println!(
                "{} key for {} (reads {}):\n\n  {}\n\n{}",
                st.green("✓"),
                s(&r, "name"),
                r["groups"],
                st.bold(s(&r, "key")),
                st.dim("shown once — next: distill-agent connect <platform> --key <key>")
            );
        }
        "/revoke" => {
            need("a key name")?;
            c.delete_json(&format!("/api/keys/{first}"))?;
            println!("{} revoked {first}", st.green("✓"));
        }
        "/sleep" | "/ingest" => {
            let r = c.post_json(&format!("/api{cmd}"), &json!({}))?;
            println!("{} {}", st.green("✓"), s(&r, "status"));
        }
        "/web" => {
            open_web(base);
            println!("opening {base}");
        }
        other => return Err(format!("unknown command {other}; /help lists them")),
    }
    Ok(true)
}

fn ask_yes(prompt: &str) -> bool {
    print!("{prompt}");
    let _ = io::stdout().flush();
    let mut line = String::new();
    io::stdin().lock().read_line(&mut line).is_ok()
        && matches!(line.trim().to_lowercase().as_str(), "y" | "yes")
}

fn agent_turn(c: &Client, st: &Style, history: &mut Vec<Value>, text: &str) -> Result<(), String> {
    history.push(json!({ "role": "user", "content": text }));
    print!("{}", st.dim("thinking…"));
    let _ = io::stdout().flush();
    let r = c.post_json("/api/assistant", &json!({ "messages": history }));
    print!("\r            \r");
    let r = r?;
    let reply = s(&r, "reply").to_string();
    for step in r["steps"].as_array().into_iter().flatten() {
        println!(
            "{}",
            st.dim(&format!(
                "· {} {}",
                s(step, "tool"),
                if step["ok"].as_bool().unwrap_or(false) { "" } else { "(failed)" }
            ))
        );
    }
    println!("{reply}");
    history.push(json!({ "role": "assistant", "content": reply }));
    if let Some(p) = r.get("proposal").filter(|p| !p.is_null()) {
        let summary = s(p, "summary");
        if ask_yes(&format!("{} {}. Do it? [y/N] ", st.yellow("→"), summary)) {
            let done = c.post_json(
                "/api/assistant/execute",
                &json!({ "tool": p["tool"], "args": p["args"] }),
            )?;
            println!("{} done", st.green("✓"));
            history.push(json!({ "role": "user", "content": format!("(confirmed and done: {summary}; result: {})", done["result"]) }));
        } else {
            println!("{}", st.dim("not done"));
            history.push(json!({ "role": "user", "content": format!("(declined: {summary})") }));
        }
    }
    if history.len() > 24 {
        history.drain(..history.len() - 24);
    }
    Ok(())
}

pub fn run(c: &Client, base: &str) -> i32 {
    let st = Style::detect();
    let me = match c.get_json("/api/me", &[]) {
        Ok(me) => me,
        Err(e) => {
            eprintln!("distill-agent: {e}\n(is the factory running at {base}? `distill-agent login --url … --key …`)");
            return 1;
        }
    };
    println!(
        "{} {} {}",
        st.bold("distill"),
        s(&me, "org"),
        st.dim(&format!(
            "· {} as {}{} · /help",
            base,
            s(&me, "name"),
            if me["reviewer"].as_bool().unwrap_or(false) { " (reviewer)" } else { "" }
        ))
    );
    if let Err(e) = print_inbox(c, &st) {
        println!("{} {e}", st.red("!"));
    }
    let mut history: Vec<Value> = Vec::new();
    let stdin = io::stdin();
    loop {
        print!("\n{} ", st.bold("distill›"));
        let _ = io::stdout().flush();
        let mut line = String::new();
        if stdin.lock().read_line(&mut line).unwrap_or(0) == 0 {
            println!();
            return 0;
        }
        let line = line.trim();
        if line.is_empty() {
            continue;
        }
        let result = if line.starts_with('/') {
            if line == "/clear" {
                history.clear();
                println!("{}", st.dim("conversation cleared"));
                Ok(true)
            } else {
                slash(c, &st, base, line)
            }
        } else {
            agent_turn(c, &st, &mut history, line).map(|_| true)
        };
        match result {
            Ok(true) => {}
            Ok(false) => return 0,
            Err(e) => println!("{} {e}", st.red("!")),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn diff_marks_changed_words_only() {
        let st = Style { on: false };
        let d = word_diff("Meals up to $75 per day.", "Meals up to $90 per day.", &st);
        assert_eq!(d, "Meals up to [-$75-]{+$90+} per day.");
        assert_eq!(word_diff("same text", "same text", &st), "same text");
    }

    #[test]
    fn op_words() {
        assert_eq!(op_word("SUPERSEDE"), "replacement");
        assert_eq!(op_word("WEIRD"), "WEIRD");
    }
}
