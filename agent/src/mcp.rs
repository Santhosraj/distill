//! A local MCP server (stdio) that forwards to the factory.
//!
//! For MCP clients that only launch local commands (Claude Desktop, some IDEs and agent
//! frameworks). Newline-delimited JSON-RPC 2.0 on stdin/stdout; nothing else is ever written
//! to stdout. The tools and their schemas come from the factory (`GET /api/tools`), calls go
//! to `POST /api/tools/call`, and the session-start instructions are the factory's injected
//! context for this key -- so the bridge never needs updating when the factory gains tools.

use crate::api::Client;
use serde_json::{json, Value};
use std::io::{self, BufRead, Write};

const VERSIONS: [&str; 4] = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"];
const DEFAULT_VERSION: &str = "2025-06-18";

pub fn handle(client: &Client, msg: &Value) -> Option<Value> {
    let id = msg.get("id")?.clone(); // notifications and responses get no reply
    let method = msg.get("method").and_then(Value::as_str).unwrap_or("");
    let params = msg.get("params").cloned().unwrap_or(Value::Null);
    let result: Result<Value, (i64, String)> = match method {
        "initialize" => Ok(initialize(client, &params)),
        "ping" => Ok(json!({})),
        "tools/list" => client
            .get_json("/api/tools", &[("format", "mcp")])
            .map(|tools| json!({ "tools": tools }))
            .map_err(|e| (-32603, e)),
        "tools/call" => Ok(call_tool(client, &params)),
        "resources/list" => Ok(json!({ "resources": [] })),
        "resources/templates/list" => Ok(json!({ "resourceTemplates": [] })),
        "prompts/list" => Ok(json!({ "prompts": [] })),
        other => Err((-32601, format!("method not found: {other}"))),
    };
    Some(match result {
        Ok(r) => json!({ "jsonrpc": "2.0", "id": id, "result": r }),
        Err((code, message)) => {
            json!({ "jsonrpc": "2.0", "id": id, "error": { "code": code, "message": message } })
        }
    })
}

fn initialize(client: &Client, params: &Value) -> Value {
    let asked = params.get("protocolVersion").and_then(Value::as_str).unwrap_or("");
    let version = if VERSIONS.contains(&asked) { asked } else { DEFAULT_VERSION };
    let instructions = client.get_text("/api/context", &[]).unwrap_or_else(|e| {
        format!(
            "This server holds the organization's curated knowledge. Check it before answering \
             anything organization-specific; report wrong or missing knowledge with \
             flag_knowledge. (The knowledge summary could not be loaded: {e})"
        )
    });
    json!({
        "protocolVersion": version,
        "capabilities": { "tools": { "listChanged": false } },
        "serverInfo": { "name": "distill", "version": env!("CARGO_PKG_VERSION") },
        "instructions": instructions,
    })
}

fn call_tool(client: &Client, params: &Value) -> Value {
    let name = params.get("name").and_then(Value::as_str).unwrap_or("");
    let args = params.get("arguments").cloned().unwrap_or_else(|| json!({}));
    match client.post_json("/api/tools/call", &json!({ "name": name, "arguments": args })) {
        Ok(v) => {
            let is_error = v.get("is_error").and_then(Value::as_bool).unwrap_or(false);
            let result = v.get("result").cloned().unwrap_or(Value::Null);
            let text = match &result {
                Value::String(s) => s.clone(),
                other => serde_json::to_string_pretty(other).unwrap_or_default(),
            };
            let mut out =
                json!({ "content": [{ "type": "text", "text": text }], "isError": is_error });
            if !is_error && result.is_object() {
                out["structuredContent"] = result;
            }
            out
        }
        Err(e) => json!({ "content": [{ "type": "text", "text": e }], "isError": true }),
    }
}

pub fn serve(client: &Client) -> i32 {
    let stdin = io::stdin();
    let mut out = io::stdout().lock();
    for line in stdin.lock().lines() {
        let Ok(line) = line else { break };
        if line.trim().is_empty() {
            continue;
        }
        let reply = match serde_json::from_str::<Value>(&line) {
            Ok(msg) if msg.is_object() => handle(client, &msg),
            Ok(_) | Err(_) => Some(json!({ "jsonrpc": "2.0", "id": null,
                "error": { "code": -32700, "message": "parse error" } })),
        };
        if let Some(r) = reply {
            if writeln!(out, "{r}").and_then(|_| out.flush()).is_err() {
                break;
            }
        }
    }
    0
}
